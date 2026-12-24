"""Plant known bugs in a copy of the source and check that the test suite notices each one.

    python scripts/mutation_check.py

The working tree is never modified: each bug is applied to a temporary copy,
and the tests run against that copy. Exits 1 if any planted bug survives.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Only tests with fixed inputs count here ("not hypothesis"): a bug that is caught
# only when a random generator happens to produce the right case is not reliably caught.
PYTEST = ["-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", "-m", "not hypothesis", "tests"]


@dataclass(frozen=True)
class Mutation:
    name: str
    file: str
    old: str
    new: str


MUTATIONS = [
    Mutation(
        "exploit search stops at the first counterexample",
        "prover.py",
        "for _ in range(search.MAX_STRENGTHENING_STEPS):",
        "for _ in range(0):",
    ),
    Mutation(
        "exploit at exactly the threshold is let through",
        "prover.py",
        "if best.score >= threshold:",
        "if best.score > threshold:",
    ),
    Mutation(
        "overlap reported in the wrong direction",
        "prover.py",
        "implies[a, b] = (",
        "implies[b, a] = (",
    ),
    Mutation(
        "solver score is not floored at 0",
        "smt.py",
        "floored = z3.If(net < zero, zero, net)",
        "floored = net",
    ),
    Mutation(
        "solver ignores zeroing penalties",
        "smt.py",
        "return z3.If(z3.Or(*zeroing, self.ctx), zero, floored)",
        "return floored",
    ),
    Mutation(
        "solver compares bit-vectors as signed",
        "smt.py",
        "return z3.ULT(left, right) if unsigned else left < right",
        "return left < right",
    ),
    Mutation(
        "solver reads a bit-vector 'max' as signed",
        "smt.py",
        'formula = z3.UGE(symbol, constant) if key == "min" else z3.ULE(symbol, constant)',
        'formula = z3.UGE(symbol, constant) if key == "min" else symbol <= constant',
    ),
    Mutation(
        "solver reads a bit-vector 'min' as signed",
        "smt.py",
        'formula = z3.UGE(symbol, constant) if key == "min" else z3.ULE(symbol, constant)',
        'formula = symbol >= constant if key == "min" else z3.ULE(symbol, constant)',
    ),
    Mutation(
        "incentive search stops at the first drop",
        "search.py",
        "for _ in range(MAX_STRENGTHENING_STEPS + 1):",
        "for _ in range(1):",
    ),
    Mutation(
        "incentive check reads 'better' backwards",
        "prover.py",
        'step = after > before if variable.better == "higher" else after < before',
        'step = after < before if variable.better == "higher" else after > before',
    ),
    Mutation(
        "improved copy skips its own bounds and assumptions",
        "search.py",
        "admissible = [r.formula for r in [*low.domain, *high.domain]]",
        "admissible = [r.formula for r in high.domain]",
    ),
    Mutation(
        "diff reports a fall as a rise",
        "score_diff.py",
        "rise = widest_gap(session, before, after,",
        "rise = widest_gap(session, after, before,",
    ),
    Mutation(
        "diff ignores the invariants when it asks what they protect",
        "score_diff.py",
        "            *after.invariants.values(),\n",
        "",
    ),
    Mutation(
        "replay stops checking the assumptions",
        "search.py",
        "if not assessment.admissible:",
        "if not assessment.in_bounds:",
    ),
    Mutation(
        "reference evaluator ignores lower bounds",
        "evaluate.py",
        "(v.lower is None or _number(checked[v.name]) >= v.lower)",
        "True",
    ),
    Mutation(
        "reference evaluator gets 'implies' wrong",
        "evaluate.py",
        "return (not left) or right",
        "return left or right",
    ),
    Mutation(
        "parser gives 'or' the precedence of 'and'",
        "parser.py",
        '"or": ("or", 3, 4),',
        '"or": ("or", 5, 6),',
    ),
]


def run_tests(copy: Path) -> int:
    env = {**os.environ, "PYTHONPATH": str(copy / "src")}
    return subprocess.run(
        [sys.executable, *PYTEST], cwd=copy, env=env, capture_output=True, check=False
    ).returncode


def make_copy(directory: Path) -> Path:
    copy = directory / "repo"
    for name in ("src", "tests", "examples", "scripts", "docs"):
        shutil.copytree(ROOT / name, copy / name, ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("pyproject.toml", "README.md"):
        shutil.copy(ROOT / name, copy / name)
    return copy


def main() -> int:
    survivors = 0
    with tempfile.TemporaryDirectory() as workdir:
        copy = make_copy(Path(workdir))
        if run_tests(copy) != 0:
            print("the unmodified copy does not pass its tests; nothing was checked")
            return 2
        print("baseline  the unmodified copy passes")
        for mutation in MUTATIONS:
            target = copy / "src" / "ptisprover" / mutation.file
            original = target.read_text(encoding="utf-8")
            if original.count(mutation.old) != 1:
                print(f"STALE     {mutation.name}: the line to change is not in {mutation.file}")
                survivors += 1
                continue
            target.write_text(original.replace(mutation.old, mutation.new), encoding="utf-8")
            code = run_tests(copy)
            target.write_text(original, encoding="utf-8")
            # pytest exits 1 when a test fails. Anything else means the bug went unnoticed.
            if code == 1:
                print(f"caught    {mutation.name}")
            else:
                print(f"SURVIVED  {mutation.name} (pytest exit {code})")
                survivors += 1
    print(f"{len(MUTATIONS) - survivors} of {len(MUTATIONS)} planted bugs caught")
    return 1 if survivors else 0


if __name__ == "__main__":
    sys.exit(main())
