"""Fill in the measured parts of README.md.

    python scripts/build_readme.py          # rewrite README.md
    python scripts/build_readme.py --check  # exit 1 if README.md is out of date

Each part sits between '<!-- BEGIN GENERATED: name -->' and '<!-- END GENERATED: name -->'.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

import z3

from ptisprover import __version__, diff_scores, load_rubric, prove
from ptisprover.render import render_diff, render_text
from ptisprover.report import Status

ROOT = Path(__file__).resolve().parent.parent
README = ROOT / "README.md"
EXAMPLES = sorted((ROOT / "examples").glob("*.toml"))
FIXTURES = sorted((ROOT / "tests" / "rubrics" / "original").glob("*.toml"))
EDITED = ROOT / "examples" / "coding_agent.toml"
EDITED_FIXED = ROOT / "examples" / "coding_agent_fixed.toml"
EXIT_CODES = {Status.PASS: 0, Status.FAIL: 1, Status.INCONCLUSIVE: 2}


def example_run() -> str:
    report = prove(load_rubric(EDITED)).report
    return "\n".join(
        [
            "```console",
            "$ ptisprover check examples/coding_agent.toml",
            render_text(report, __version__).rstrip("\n"),
            "$ echo $?",
            str(EXIT_CODES[report.verdict]),
            "```",
        ]
    )


def diff_run() -> str:
    diff = diff_scores(load_rubric(EDITED), load_rubric(EDITED_FIXED))
    return "\n".join(
        [
            "```console",
            "$ ptisprover diff examples/coding_agent.toml examples/coding_agent_fixed.toml",
            render_diff(diff, __version__).rstrip("\n"),
            "```",
        ]
    )


def examples_table() -> str:
    rows = ["| Rubric | Verdict | Solver queries | Work units |", "|---|---|---:|---:|"]
    for path in EXAMPLES:
        report = prove(load_rubric(path)).report
        rows.append(
            f"| [{path.name}](examples/{path.name}) | {report.verdict} "
            f"| {report.solver.queries} | {report.solver.work:,} |"
        )
    rows += ["", "What each example shows is in [examples/README.md](examples/README.md)."]
    return "\n".join(rows)


def generated_cases(test_file: str) -> str:
    source = (ROOT / "tests" / test_file).read_text(encoding="utf-8")
    match = re.search(r'"DIFFERENTIAL_EXAMPLES", "(\d+)"', source)
    if match is None:
        raise SystemExit(f"cannot find how many cases {test_file} generates")
    return match.group(1)


def evidence() -> str:
    rubrics = generated_cases("test_differential.py")
    edits = generated_cases("test_score_diff.py")
    texts = generated_cases("test_text_differential.py")
    completed = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "cross_check.py"), "--strict"]
        + ["--diff", str(EDITED), str(EDITED_FIXED)]
        + [str(p) for p in EXAMPLES + FIXTURES],
        capture_output=True,
        text=True,
        check=False,
    )
    summary = re.fullmatch(
        r"cvc5 (\S+): (\d+) queries agree, 0 undecided, 0 disagree",
        completed.stdout.strip().splitlines()[-1] if completed.stdout.strip() else "",
    )
    if completed.returncode != 0 or summary is None:
        raise SystemExit(f"cross-check did not pass:\n{completed.stdout}{completed.stderr}")
    return "\n".join(
        [
            f"Each test run generates {rubrics} rubrics small enough to list every outcome, and "
            "every answer the solver gives must match the answer found by listing them. `diff` is "
            f"tested the same way on {edits} pairs of rubrics. On CI the generator is seeded, so "
            "it is the same set each run.",
            "",
            f"Another {texts} rubrics are generated as text together with an equivalent Python "
            "expression. The text goes through the loader, parser, type checker and solver; the "
            "Python expression is run with `eval` over every outcome. This second evaluator shares "
            "no code with the package, and the findings must match.",
            "",
            "Every query of a check can be exported as SMT-LIB2 with `--emit-smt2`. "
            f"cvc5 {summary.group(1)} agrees with Z3 {z3.get_version_string()} on all "
            f"{summary.group(2)} queries that the {len(EXAMPLES)} examples, the "
            f"{len(FIXTURES)} test fixtures and the diff above produce.",
        ]
    )


BLOCKS = {
    "example-run": example_run,
    "diff-run": diff_run,
    "examples": examples_table,
    "evidence": evidence,
}


def render(text: str) -> str:
    for name, build in BLOCKS.items():
        begin, end = f"<!-- BEGIN GENERATED: {name} -->\n", f"<!-- END GENERATED: {name} -->"
        if text.count(begin) != 1 or text.count(end) != 1:
            raise SystemExit(f"README.md needs exactly one '{name}' block")
        head, rest = text.split(begin)
        _, tail = rest.split(end)
        text = f"{head}{begin}{build()}\n{end}{tail}"
    return text


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="report staleness, change nothing")
    args = parser.parse_args(argv)
    current = README.read_text(encoding="utf-8")
    expected = render(current)
    if current == expected:
        return 0
    if args.check:
        print("README.md is out of date; run: python scripts/build_readme.py")
        return 1
    README.write_text(expected, encoding="utf-8")
    print("wrote README.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
