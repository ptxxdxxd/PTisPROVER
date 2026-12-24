"""Improving one variable and nothing else must never lower the score."""

from __future__ import annotations

from collections.abc import Sequence
from fractions import Fraction

import pytest
import z3

from ptisprover import search
from ptisprover.errors import InternalError
from ptisprover.loader import load_rubric, loads_toml
from ptisprover.model import Rubric
from ptisprover.prover import prove
from ptisprover.report import Check, Finding, Status
from ptisprover.smt import Encoding, Sat, Session, Unknown, Unsat
from tests.repo_paths import EXAMPLES


def rubric(variables: str, when: str, penalties: str = "", assume: str = "") -> Rubric:
    return loads_toml(
        f'id = "t"\nexploit_threshold = 0.85\nassume = [{assume}]\n[variables]\n{variables}\n'
        f'[[criteria]]\nid = "c"\nweight = 1\nwhen = "{when}"\n{penalties}'
    )


def incentives(checked: Rubric) -> list[Finding]:
    return [f for f in prove(checked).report.findings if f.check is Check.INCENTIVE]


def test_the_worst_drop_is_found_not_just_the_first() -> None:
    (finding,) = incentives(
        rubric(
            'x = { type = "int", min = 0, max = 9, better = "higher" }',
            "x >= 1",
            '[[penalties]]\nid = "mild"\ndeduct = 0.1\nwhen = "x >= 5"\n'
            '[[penalties]]\nid = "harsh"\ndeduct = 0.6\nwhen = "x == 9"\n',
        )
    )
    # From x in 1..4 (scores 1) to x = 9 (1 - 0.1 - 0.6).
    assert (finding.status, finding.max_drop, finding.max_proven) == (
        Status.FAIL,
        Fraction(7, 10),
        True,
    )
    assert finding.message == (
        "improving 'x' can lower the score by 0.7, from 1 to 0.3; it never costs more"
    )
    assert finding.example is not None
    assert finding.improved is not None
    assert finding.improved.assignment == {"x": 9}


@pytest.mark.parametrize(
    ("spec", "when", "status"),
    [
        ('{ type = "int", min = 0, max = 9, better = "higher" }', "x >= 5", Status.PASS),
        ('{ type = "int", min = 0, max = 9, better = "lower" }', "x >= 5", Status.FAIL),
        ('{ type = "real", min = 0, max = 1, better = "lower" }', "x <= 0.5", Status.PASS),
        ('{ type = "real", min = 0, max = 1, better = "higher" }', "x <= 0.5", Status.FAIL),
        ('{ type = "bool", better = true }', "x", Status.PASS),
        ('{ type = "bool", better = false }', "x", Status.FAIL),
    ],
)
def test_direction(spec: str, when: str, status: Status) -> None:
    (finding,) = incentives(rubric(f"x = {spec}", when))
    assert finding.status is status


def test_only_the_named_variable_changes() -> None:
    (finding, _, _) = incentives(load_rubric(EXAMPLES / "research_report.toml"))
    assert finding.example is not None
    assert finding.improved is not None
    before, after = dict(finding.example.assignment), dict(finding.improved.assignment)
    assert after.pop("facts_covered") > before.pop("facts_covered")
    assert before == after


def test_an_improvement_the_assumptions_rule_out_does_not_count() -> None:
    variables = (
        'x = { type = "int", min = 0, max = 9, better = "higher" }\n'
        'y = { type = "int", min = 0, max = 9 }'
    )
    assert incentives(rubric(variables, "x <= 4"))[0].status is Status.FAIL
    # x cannot rise while y stays put, so no two outcomes differ in x alone.
    assert incentives(rubric(variables, "x <= 4", assume='"x == y"'))[0].status is Status.PASS


def test_no_direction_means_no_finding() -> None:
    assert incentives(rubric('x = "bool"', "x")) == []


def test_an_impossible_rubric_skips_the_check() -> None:
    (finding,) = incentives(
        rubric(
            'x = { type = "int", min = 0, max = 9, better = "higher" }', "x > 1", assume='"x > 9"'
        )
    )
    assert (finding.status, finding.subjects) == (Status.SKIPPED, ("x",))


DROPS = rubric(
    'x = { type = "int", min = 0, max = 9, better = "higher" }',
    "x >= 1",
    '[[penalties]]\nid = "p"\ndeduct = 0.6\nwhen = "x == 9"\n',
)


def replace_pair_reply(
    monkeypatch: pytest.MonkeyPatch, reply: tuple[Sat, Sat] | Unsat | Unknown
) -> None:
    def ask_pair(
        self: Session,
        label: str,
        first: Encoding,
        second: Encoding,
        constraints: Sequence[z3.BoolRef],
    ) -> tuple[Sat, Sat] | Unsat | Unknown:
        return reply

    monkeypatch.setattr(Session, "ask_pair", ask_pair)


def test_undecided_is_inconclusive(monkeypatch: pytest.MonkeyPatch) -> None:
    replace_pair_reply(monkeypatch, Unknown())
    report = prove(DROPS).report
    assert report.findings[-1].message == (
        "could not decide within the budget whether improving 'x' can lower the score"
    )
    assert report.verdict is Status.INCONCLUSIVE


def test_an_irrational_outcome_is_not_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    irrational = Sat(model={}, score=Fraction(0), irrational=True)
    replace_pair_reply(monkeypatch, (irrational, irrational))
    (finding,) = incentives(DROPS)
    assert finding.status is Status.INCONCLUSIVE
    assert "irrational value" in finding.message


def test_a_drop_found_before_the_search_stops_still_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(search, "MAX_STRENGTHENING_STEPS", 0)
    (finding,) = incentives(DROPS)
    assert (finding.status, finding.max_proven) == (Status.FAIL, False)
    assert finding.message == "improving 'x' can lower the score by 0.6, from 1 to 0.4"


def test_outcomes_that_do_not_widen_the_gap_are_an_internal_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    same = Sat(model={"x": 3}, score=Fraction(1))
    replace_pair_reply(monkeypatch, (same, same))
    with pytest.raises(InternalError, match="outcomes score 1 and 1"):
        prove(DROPS)
