"""What an edit to a rubric does to the score of every outcome.

Both rubrics are encoded over the same variables, so one query can compare the two
scores of one outcome. Outcomes are compared only where both rubrics admit them.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from ptisprover.errors import InternalError, RubricError
from ptisprover.exact import format_number
from ptisprover.model import Rubric, Variable
from ptisprover.report import Example, SolverStats, example_dict
from ptisprover.search import ScoreGap, Why, replay, widest_gap
from ptisprover.smt import DEFAULT_BUDGET, Encoding, Query, Session, Unknown, Unsat, solver_name


class Change(StrEnum):
    SAME = "same"
    DIFFERENT = "different"
    INCONCLUSIVE = "inconclusive"


@dataclass(frozen=True, slots=True)
class ScoredTwice:
    """One outcome, as the old and the new rubric score it."""

    old: Example
    new: Example


@dataclass(frozen=True, slots=True)
class ScoreDiff:
    """How the scores of ``old`` and ``new`` differ.

    ``rise`` and ``fall``: the largest change in each direction, None if there is none.
    ``kept``: an outcome that keeps every invariant of the new rubric and still scores
    differently, None if there is none or the new rubric has no invariants.
    ``scope``: declarations that differ, and so change which outcomes are compared.
    """

    old: Rubric
    new: Rubric
    rise: ScoreGap | Why | None
    fall: ScoreGap | Why | None
    kept: ScoredTwice | Why | None
    scope: tuple[str, ...]
    solver: SolverStats
    queries: tuple[Query, ...]

    @property
    def change(self) -> Change:
        if isinstance(self.rise, ScoreGap) or isinstance(self.fall, ScoreGap):
            return Change.DIFFERENT
        if self.rise is None and self.fall is None:
            return Change.SAME
        return Change.INCONCLUSIVE

    def to_json(self) -> str:
        document = {
            "old": self.old.id,
            "new": self.new.id,
            "change": str(self.change),
            "rise": _gap_dict(self.rise, old_is_low=True),
            "fall": _gap_dict(self.fall, old_is_low=False),
            "invariants_kept": _kept_dict(self.kept) if self.new.invariants else None,
            "scope": list(self.scope),
            "solver": self.solver.to_dict(),
        }
        return json.dumps(document, indent=2, ensure_ascii=False) + "\n"


def diff_scores(
    old: Rubric, new: Rubric, *, budget: int = DEFAULT_BUDGET, keep_smt2: bool = False
) -> ScoreDiff:
    """Compare the scores ``old`` and ``new`` give to every outcome both of them admit.

    Raises ``RubricError`` if a shared variable changed type or no outcome suits both rubrics.
    """
    _check_shared_types(old, new)
    before = Encoding(old)
    after = Encoding(new, ctx=before.ctx)
    session = Session(before, budget, keep_smt2=keep_smt2)
    rise: ScoreGap | Why | None = Why.BUDGET
    fall: ScoreGap | Why | None = Why.BUDGET
    kept: ScoredTwice | Why | None = Why.BUDGET
    if _comparable(session, before, after):
        rise = widest_gap(session, before, after, [], "can a score rise")
        fall = widest_gap(session, after, before, [], "can a score fall")
        changes = rise is not None or fall is not None
        kept = _changed_kept(session, before, after) if changes and new.invariants else None
    return ScoreDiff(
        old=old,
        new=new,
        rise=rise,
        fall=fall,
        kept=kept,
        scope=tuple(_scope_changes(old, new)),
        solver=SolverStats(solver_name(), budget, len(session.queries), session.work),
        queries=tuple(session.queries),
    )


def _check_shared_types(old: Rubric, new: Rubric) -> None:
    sorts = {v.name: v.sort for v in old.variables}
    for variable in new.variables:
        before = sorts.get(variable.name, variable.sort)
        if before != variable.sort:
            raise RubricError.single(
                f"variable '{variable.name}' is {before} in '{old.id}' and {variable.sort} "
                f"in '{new.id}'; scores can only be compared if it keeps its type"
            )


# False when the solver cannot tell. "No score changes" would be true for the wrong reason
# if no outcome suited both rubrics.
def _comparable(session: Session, before: Encoding, after: Encoding) -> bool:
    domain = [r.formula for r in [*before.domain, *after.domain]]
    reply = session.ask_pair("does any outcome suit both rubrics", before, after, domain)
    if isinstance(reply, Unsat):
        raise RubricError.single(
            f"no outcome satisfies the bounds and assumptions of both '{before.rubric.id}' "
            f"and '{after.rubric.id}', so there is nothing to compare"
        )
    return not isinstance(reply, Unknown)


def _changed_kept(session: Session, before: Encoding, after: Encoding) -> ScoredTwice | Why | None:
    question = "can a score change with every invariant kept"
    reply = session.ask_pair(
        question,
        before,
        after,
        [
            *(r.formula for r in [*before.domain, *after.domain]),
            *after.invariants.values(),
            before.score != after.score,
        ],
    )
    if isinstance(reply, Unsat):
        return None
    if isinstance(reply, Unknown):
        return Why.BUDGET
    old = replay(before.rubric, reply[0], question)
    new = replay(after.rubric, reply[1], question)
    if old is None or new is None:
        return Why.IRRATIONAL
    if new.broken or old.score == new.score:
        raise InternalError(
            f"{question}: the solver's outcome {new.assignment} scores {format_number(old.score)} "
            f"and {format_number(new.score)} and breaks {list(new.broken)}"
        )
    return ScoredTwice(old, new)


def _scope_changes(old: Rubric, new: Rubric) -> Iterator[str]:
    old_variables = {v.name: v for v in old.variables}
    new_variables = {v.name: v for v in new.variables}
    for name in [*old_variables, *(n for n in new_variables if n not in old_variables)]:
        if name not in new_variables:
            yield f"variable '{name}' removed"
        elif name not in old_variables:
            yield f"variable '{name}' added"
        elif _bounds(old_variables[name]) != _bounds(new_variables[name]):
            yield (
                f"bounds of '{name}' changed from {_bounds(old_variables[name])} "
                f"to {_bounds(new_variables[name])}"
            )
    old_assumed = [a.source for a in old.assumptions]
    new_assumed = [a.source for a in new.assumptions]
    yield from (f"assumption removed: {a}" for a in old_assumed if a not in new_assumed)
    yield from (f"assumption added: {a}" for a in new_assumed if a not in old_assumed)


def _bounds(variable: Variable) -> str:
    lower = "none" if variable.lower is None else format_number(variable.lower)
    upper = "none" if variable.upper is None else format_number(variable.upper)
    return f"{lower}..{upper}"


def _gap_dict(gap: ScoreGap | Why | None, *, old_is_low: bool) -> dict[str, Any]:
    if gap is None:
        return {"possible": False}
    if isinstance(gap, Why):
        return {"possible": None, "undecided": gap.value}
    old, new = (gap.low, gap.high) if old_is_low else (gap.high, gap.low)
    return {
        "possible": True,
        "largest": format_number(gap.width),
        "largest_proven": gap.stopped is None,
        "old": example_dict(old),
        "new": example_dict(new),
    }


def _kept_dict(kept: ScoredTwice | Why | None) -> dict[str, Any]:
    if kept is None:
        return {"can_change": False}
    if isinstance(kept, Why):
        return {"can_change": None, "undecided": kept.value}
    return {"can_change": True, "old": example_dict(kept.old), "new": example_dict(kept.new)}
