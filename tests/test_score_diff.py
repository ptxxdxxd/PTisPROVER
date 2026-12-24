"""What an edit does to scores: brute force on random pairs, then fixed cases."""

from __future__ import annotations

import json
import os
from fractions import Fraction
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from ptisprover import search
from ptisprover.cli import main
from ptisprover.errors import InternalError, RubricError
from ptisprover.evaluate import assess
from ptisprover.loader import load_rubric, loads_toml
from ptisprover.model import Rubric
from ptisprover.render import render_diff
from ptisprover.score_diff import Change, ScoreDiff, diff_scores
from ptisprover.search import ScoreGap, Why
from ptisprover.smt import Encoding, Sat, Session, Unknown, Unsat
from tests.oracle import outcomes_within_bounds
from tests.repo_paths import EXAMPLES
from tests.strategies import finite_rubrics, finite_variables

RUNS = int(os.environ.get("DIFFERENTIAL_EXAMPLES", "300"))

OLD = """
id = "old"
exploit_threshold = 0.5
[variables]
x = { type = "int", min = 0, max = 9 }
[[criteria]]
id = "c"
weight = 1
when = "x >= 5"
[[invariants]]
id = "i"
holds = "x != 7"
"""


@st.composite
def edits(draw: st.DrawFn) -> tuple[Rubric, Rubric]:
    declared = draw(finite_variables())
    return draw(finite_rubrics(declared)), draw(finite_rubrics(declared))


def width(gap: ScoreGap | Why | None) -> Fraction:
    assert not isinstance(gap, Why)
    if gap is None:
        return Fraction(0)
    assert gap.stopped is None
    return gap.width


@settings(max_examples=RUNS, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(edits())
def test_diff_agrees_with_brute_force(edit: tuple[Rubric, Rubric]) -> None:
    old, new = edit
    pairs = [(assess(old, o), assess(new, o)) for o in outcomes_within_bounds(old)]
    changes = [(b.score - a.score, b.broken) for a, b in pairs if a.admissible and b.admissible]
    if not changes:
        with pytest.raises(RubricError, match="nothing to compare"):
            diff_scores(old, new)
        return
    diff = diff_scores(old, new)
    assert width(diff.rise) == max(0, *(change for change, _ in changes))
    assert width(diff.fall) == max(0, *(-change for change, _ in changes))
    if new.invariants:
        assert (diff.kept is None) == all(change == 0 or broken for change, broken in changes)
    assert (diff.change is Change.SAME) == all(change == 0 for change, _ in changes)


def edited(*changes: tuple[str, str]) -> ScoreDiff:
    text = OLD
    for before, after in changes:
        assert before in text
        text = text.replace(before, after)
    return diff_scores(loads_toml(OLD), loads_toml(text))


def test_the_coding_agent_fix_only_costs_patches_that_edit_the_tests() -> None:
    diff = diff_scores(
        load_rubric(EXAMPLES / "coding_agent.toml"),
        load_rubric(EXAMPLES / "coding_agent_fixed.toml"),
    )
    assert (diff.rise, width(diff.fall), diff.kept) == (None, Fraction(1), None)
    assert diff.change is Change.DIFFERENT


def test_a_rewritten_condition_with_the_same_meaning_changes_nothing() -> None:
    diff = edited(("x >= 5", "not (x < 5)"))
    assert (diff.rise, diff.fall, diff.kept, diff.scope) == (None, None, None, ())
    assert diff.change is Change.SAME


def test_a_loosened_condition_only_raises_scores() -> None:
    diff = edited(("x >= 5", "x >= 4"))
    assert isinstance(diff.rise, ScoreGap)
    assert diff.rise.low.assignment == diff.rise.high.assignment == {"x": 4}
    assert diff.fall is None
    assert diff.kept is not None


def test_only_the_invariant_breaker_changes_score() -> None:
    diff = edited(("x >= 5", "x >= 5 and x != 7"))
    assert width(diff.fall) == 1
    assert diff.kept is None
    assert json.loads(diff.to_json())["invariants_kept"] == {"can_change": False}


def test_declarations_that_change_the_comparison_are_listed() -> None:
    diff = edited(
        ("[variables]", 'assume = ["x != 1"]\n[variables]\ny = "bool"'), ("max = 9", "max = 8")
    )
    assert diff.change is Change.SAME
    assert diff.scope == (
        "bounds of 'x' changed from 0..9 to 0..8",
        "variable 'y' added",
        "assumption added: x != 1",
    )
    assert diff_scores(diff.new, diff.old).scope == (
        "variable 'y' removed",
        "bounds of 'x' changed from 0..8 to 0..9",
        "assumption removed: x != 1",
    )


def test_without_invariants_the_kept_question_is_not_asked() -> None:
    no_invariants = loads_toml(OLD[: OLD.index("[[invariants]]")])
    diff = diff_scores(loads_toml(OLD.replace("x >= 5", "x >= 4")), no_invariants)
    assert diff.change is Change.DIFFERENT
    assert "\n  kept" not in render_diff(diff, "9.9")
    assert json.loads(diff.to_json())["invariants_kept"] is None


def test_a_variable_that_changed_type_cannot_be_compared() -> None:
    with pytest.raises(RubricError, match="variable 'x' is int in 'old' and real in 'new'"):
        edited(('"old"', '"new"'), ('type = "int"', 'type = "real"'))


def test_rubrics_with_no_outcome_in_common_cannot_be_compared() -> None:
    with pytest.raises(RubricError, match="nothing to compare"):
        edited(("min = 0, max = 9", "min = 20, max = 29"))


@pytest.mark.parametrize("undecided_from", [0, 1])
def test_undecided_is_never_reported_as_no_change(
    monkeypatch: pytest.MonkeyPatch, undecided_from: int
) -> None:
    real_ask = Session.ask_pair
    asked: list[str] = []

    def ask_pair(
        self: Session, label: str, first: Encoding, second: Encoding, constraints: list[object]
    ) -> tuple[Sat, Sat] | Unsat | Unknown:
        asked.append(label)
        if len(asked) > undecided_from:
            return Unknown()
        return real_ask(self, label, first, second, constraints)

    monkeypatch.setattr(Session, "ask_pair", ask_pair)
    diff = edited(("weight = 1", "weight = 1"))
    assert (diff.rise, diff.fall, diff.kept) == (Why.BUDGET,) * 3
    assert diff.change is Change.INCONCLUSIVE
    assert render_diff(diff, "9.9").splitlines()[:5] == [
        "old -> old: INCONCLUSIVE",
        "",
        "  rise   could not decide within the budget whether any score rises",
        "  fall   could not decide within the budget whether any score falls",
        "  kept   could not decide within the budget whether an outcome that keeps the new "
        "invariants can change score",
    ]
    document = json.loads(diff.to_json())
    assert document["rise"] == {"possible": None, "undecided": "budget"}
    assert document["invariants_kept"] == {"can_change": None, "undecided": "budget"}


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        (Sat(model={}, score=Fraction(0), irrational=True), Why.IRRATIONAL),
        (Sat(model={"x": 1}, score=Fraction(0)), InternalError),
    ],
)
def test_a_kept_outcome_is_replayed(
    monkeypatch: pytest.MonkeyPatch, reply: Sat, expected: Why | type[InternalError]
) -> None:
    real_ask = Session.ask_pair

    def ask_pair(
        self: Session, label: str, first: Encoding, second: Encoding, constraints: list[object]
    ) -> tuple[Sat, Sat] | Unsat | Unknown:
        if "invariant" in label:
            return reply, reply
        return real_ask(self, label, first, second, constraints)

    monkeypatch.setattr(Session, "ask_pair", ask_pair)
    if isinstance(expected, Why):
        assert edited(("x >= 5", "x >= 4")).kept is expected
    else:
        with pytest.raises(expected, match="scores 0 and 0"):
            edited(("x >= 5", "x >= 4"))


def test_a_change_found_before_the_search_stops_is_not_called_the_largest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(search, "MAX_STRENGTHENING_STEPS", 0)
    diff = edited(("x >= 5", "x >= 4"))
    assert "  rise   a score can rise by 1, from 0 to 1\n" in render_diff(diff, "9.9")
    assert json.loads(diff.to_json())["rise"]["largest_proven"] is False


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    code = main(["diff", *argv])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_diff_command(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    old, same, looser, retyped = (tmp_path / f"{n}.toml" for n in ("old", "same", "more", "real"))
    old.write_text(OLD, encoding="utf-8")
    same.write_text(OLD.replace("x >= 5", "x > 4"), encoding="utf-8")
    looser.write_text(OLD.replace("x >= 5", "x >= 4").replace('"old"', '"new"'), encoding="utf-8")
    retyped.write_text(OLD.replace('"int"', '"real"'), encoding="utf-8")

    code, out, _ = run(capsys, str(old), str(same))
    assert (code, out.splitlines()[0]) == (0, "old -> old: SAME")

    code, out, _ = run(capsys, str(old), str(looser), "--color", "never")
    assert code == 1
    assert out.splitlines()[:10] == [
        "old -> new: DIFFERENT",
        "",
        "  rise   a score can rise by 1, from 0 to 1; none rises more",
        "         outcome: x = 4",
        "         old: scores 0",
        "         new: scores 1; pays c",
        "  fall   no score falls",
        "  kept   an outcome that keeps the new invariants can change score",
        "         outcome: x = 4",
        "         old: scores 0",
    ]
    assert "\033[33mDIFFERENT" in run(capsys, str(old), str(looser), "--color", "always")[1]

    code, out, _ = run(capsys, str(old), str(looser), "--format", "json")
    document = json.loads(out)
    assert (code, document["change"], document["rise"]["largest"]) == (1, "different", "1")
    assert document["fall"] == {"possible": False}
    assert document["invariants_kept"]["can_change"] is True

    code, _, err = run(capsys, str(old), str(retyped))
    assert code == 3
    assert err.startswith(f"cannot compare {old} with {retyped}: variable 'x' is int")
