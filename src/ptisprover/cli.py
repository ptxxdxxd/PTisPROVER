"""Command-line interface.

Exit codes: 0 pass, 1 fail, 2 inconclusive, 3 invalid input or usage, 4 internal error
(the solver and the reference evaluator disagreed), 130 interrupted. For ``diff``, 0 means
no score changes and 1 means some do.
"""

from __future__ import annotations

import argparse
import io
import os
import sys
import traceback
from collections.abc import Sequence
from pathlib import Path
from typing import NoReturn

from ptisprover import __version__
from ptisprover.errors import InternalError, RubricError
from ptisprover.loader import load_rubric
from ptisprover.model import Rubric
from ptisprover.prover import prove
from ptisprover.render import render_diff, render_html, render_text
from ptisprover.report import Status
from ptisprover.schema import rubric_schema_text
from ptisprover.score_diff import Change, diff_scores
from ptisprover.signature import TAG
from ptisprover.smt import DEFAULT_BUDGET, MAX_BUDGET, solver_name

EXIT_PASS = 0
EXIT_FAIL = 1
EXIT_INCONCLUSIVE = 2
EXIT_INPUT = 3
EXIT_INTERNAL = 4
EXIT_INTERRUPTED = 130  # 128 + SIGINT, what shells report for a program stopped by Ctrl-C


# argparse exits with 2 on bad usage, but 2 means inconclusive here. Usage errors exit 3.
class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        self.exit(EXIT_INPUT, f"{self.prog}: error: {message}\n")


class _InputError(Exception):
    """The rubric, the command line or an output location is unusable. Exits 3."""


def _budget(text: str) -> int:
    try:
        value = int(text.replace("_", ""))
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a whole number: {text!r}") from None
    if not 0 < value <= MAX_BUDGET:
        raise argparse.ArgumentTypeError(f"must be between 1 and {MAX_BUDGET:,}")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="ptisprover",
        description="Check a grading rubric for reward hacks, dead criteria and contradictions.",
        epilog="Exit codes: 0 pass, 1 fail, 2 inconclusive, 3 bad input, 4 internal error.\n\n"
        + TAG,
        # Keeps the line breaks of the epilog; the description is a single line either way.
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"ptisprover {__version__} ({solver_name()})",
    )
    commands = parser.add_subparsers(dest="command", required=True, parser_class=_Parser)

    solving = _Parser(add_help=False)
    solving.add_argument(
        "--budget",
        type=_budget,
        default=DEFAULT_BUDGET,
        help=f"Z3 resource units per solver query (default {DEFAULT_BUDGET:,})",
    )
    solving.add_argument(
        "--color",
        choices=("auto", "always", "never"),
        default="auto",
        help="colour the text report (auto: only on a terminal, and not if NO_COLOR is set)",
    )

    check = commands.add_parser(
        "check", parents=[solving], help="check a rubric file (.toml or .json)"
    )
    check.add_argument("rubric", type=Path, help="path to the rubric file")
    check.add_argument(
        "--format", choices=("text", "json", "html"), default="text", help="report format"
    )
    check.add_argument("-o", "--output", type=Path, help="write the report here, not to stdout")
    check.add_argument(
        "--emit-smt2",
        type=Path,
        metavar="DIR",
        help="also write every solver query to DIR as SMT-LIB2 (replaces query-*.smt2 there)",
    )
    check.add_argument(
        "--fail-on-warning", action="store_true", help="exit 1 if there are warnings"
    )

    diff = commands.add_parser(
        "diff",
        parents=[solving],
        help="show how an edit changes scores",
        description="Compare the scores two rubrics give to every outcome both of them admit. "
        "Exits 0 if no score changes, 1 if any does, 2 if undecided.",
    )
    diff.add_argument("old", type=Path, help="the rubric before the edit")
    diff.add_argument("new", type=Path, help="the rubric after the edit")
    diff.add_argument("--format", choices=("text", "json"), default="text", help="report format")

    commands.add_parser("schema", help="print the JSON Schema for rubric files")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "check":
            return _check(args)
        if args.command == "diff":
            return _diff(args)
        _print(rubric_schema_text())
        return EXIT_PASS
    except _InputError as exc:
        sys.stderr.write(f"{exc}\n")
        return EXIT_INPUT
    except KeyboardInterrupt:
        sys.stderr.write("ptisprover: interrupted\n")
        return EXIT_INTERRUPTED
    except InternalError as exc:
        sys.stderr.write(f"ptisprover: internal error, please report it: {exc}\n")
        return EXIT_INTERNAL
    except Exception:
        # Anything unexpected is a bug in this tool. It must not exit 1, which means
        # "the rubric fails".
        traceback.print_exc()
        sys.stderr.write("ptisprover: internal error (traceback above), please report it\n")
        return EXIT_INTERNAL


def _check(args: argparse.Namespace) -> int:
    rubric = _load(args.rubric)
    # Find out that an output location is unusable before the solver runs, not after.
    if args.output is not None:
        if args.output.is_dir():
            raise _InputError(f"cannot write to {args.output}: it is a directory")
        if not args.output.parent.is_dir():
            raise _InputError(f"cannot write to {args.output}: no such directory")
    if args.emit_smt2 is not None:
        try:
            args.emit_smt2.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise _InputError(f"cannot write to {args.emit_smt2}: {exc.strerror or exc}") from None

    proof = prove(rubric, budget=args.budget, keep_smt2=args.emit_smt2 is not None)
    report = proof.report

    if args.format == "json":
        text = report.to_json()
    elif args.format == "html":
        text = render_html(report, rubric, __version__)
    else:
        text = render_text(report, __version__, color=_use_color(args.color, args.output))
    try:
        if args.emit_smt2 is not None:
            for stale in args.emit_smt2.glob("query-*.smt2"):
                stale.unlink()
            for name, query in proof.smt2_files().items():
                _write(args.emit_smt2 / name, query)
        if args.output is not None:
            _write(args.output, text)
    except OSError as exc:
        raise _InputError(f"cannot write to {exc.filename}: {exc.strerror or exc}") from None
    if args.output is None:
        if args.format != "text" and isinstance(sys.stdout, io.TextIOWrapper):
            # JSON and HTML reports are UTF-8 whatever the console's own encoding is.
            sys.stdout.reconfigure(encoding="utf-8")
        _print(text)

    if report.verdict is Status.FAIL:
        return EXIT_FAIL
    if report.verdict is Status.INCONCLUSIVE:
        return EXIT_INCONCLUSIVE
    warnings = sum(1 for f in report.findings if f.status is Status.WARN)
    if args.fail_on_warning and warnings:
        sys.stderr.write(
            f"ptisprover: exit 1: --fail-on-warning is set and there are {warnings} warning(s)\n"
        )
        return EXIT_FAIL
    return EXIT_PASS


def _diff(args: argparse.Namespace) -> int:
    old, new = _load(args.old), _load(args.new)
    try:
        diff = diff_scores(old, new, budget=args.budget)
    except RubricError as exc:
        raise _InputError(f"cannot compare {args.old} with {args.new}: {exc}") from None
    if args.format == "json":
        _print(diff.to_json())
    else:
        _print(render_diff(diff, __version__, color=_use_color(args.color, None)))
    return {
        Change.SAME: EXIT_PASS,
        Change.DIFFERENT: EXIT_FAIL,
        Change.INCONCLUSIVE: EXIT_INCONCLUSIVE,
    }[diff.change]


# UTF-8 with \n line endings on every platform, so reports are byte-identical.
def _write(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8", newline="\n")


# A full disk or a closed pipe is not a bug in this tool.
def _print(text: str) -> None:
    try:
        sys.stdout.write(text)
        sys.stdout.flush()
    except OSError as exc:
        # Python flushes stdout again at exit and would fail a second time.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        raise _InputError(f"cannot write to standard output: {exc.strerror or exc}") from None


def _load(path: Path) -> Rubric:
    try:
        return load_rubric(path)
    except OSError as exc:
        raise _InputError(f"cannot read {path}: {exc.strerror or exc}") from None
    except RubricError as exc:
        lines = "\n".join(f"{path}: {d.render()}" for d in exc.diagnostics)
        raise _InputError(lines) from None


def _use_color(choice: str, output: Path | None) -> bool:
    if choice != "auto":
        return choice == "always"
    if output is not None or "NO_COLOR" in os.environ:
        return False
    return sys.stdout.isatty()
