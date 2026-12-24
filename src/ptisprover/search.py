"""Replaying the solver's outcomes, and searching for the widest gap between two scores."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum
from fractions import Fraction

import z3

from ptisprover.errors import InternalError
from ptisprover.evaluate import assess
from ptisprover.exact import format_number
from ptisprover.model import Rubric
from ptisprover.report import Example
from ptisprover.smt import Encoding, Sat, Session, Unknown, Unsat

MAX_STRENGTHENING_STEPS = 64

IRRATIONAL = "the solver's outcome uses an irrational value, which cannot be replayed exactly"


class Why(Enum):
    """Why a question was left undecided. Only BUDGET can be cured by a larger budget."""

    BUDGET = "budget"
    IRRATIONAL = "irrational"
    STEP_LIMIT = "step limit"


def undecided(why: Why, what: str) -> str:
    if why is Why.BUDGET:
        return f"could not decide within the budget whether {what}"
    if why is Why.IRRATIONAL:
        return f"could not decide whether {what}: {IRRATIONAL}"
    return (
        f"could not decide whether {what}: the search stopped after "
        f"{MAX_STRENGTHENING_STEPS} improvements"
    )


def replay(rubric: Rubric, reply: Sat, question: str) -> Example | None:
    """Re-score the solver's outcome with the reference evaluator, which must agree.

    None when the outcome has an irrational value, which the evaluator cannot score exactly.
    """
    if reply.irrational:
        return None
    assessment = assess(rubric, reply.model)
    if not assessment.admissible:
        raise InternalError(
            f"{question}: the solver returned {reply.model}, which the reference "
            "evaluator says is outside the bounds or assumptions"
        )
    if assessment.score != reply.score:
        raise InternalError(
            f"{question}: the solver scores {reply.model} as "
            f"{format_number(reply.score)}, the reference evaluator as "
            f"{format_number(assessment.score)}"
        )
    return Example(
        assignment=dict(reply.model),
        score=assessment.score,
        paying=assessment.paying,
        firing=assessment.firing,
        broken=assessment.broken,
    )


@dataclass(frozen=True, slots=True)
class ScoreGap:
    """Two scored outcomes. ``stopped`` is None when the gap is proven to be the widest."""

    low: Example
    high: Example
    stopped: Why | None

    @property
    def width(self) -> Fraction:
        return self.high.score - self.low.score


def widest_gap(
    session: Session,
    low: Encoding,
    high: Encoding,
    constraints: Sequence[z3.BoolRef],
    question: str,
) -> ScoreGap | Why | None:
    """How far can ``high`` score above ``low``?

    The encodings share a Context, and any variable they both use has one value in both.
    Each step asks for a strictly wider gap, so the final unsat answer proves the last one
    found is the widest. None: ``high`` never scores above ``low``.
    """
    admissible = [r.formula for r in [*low.domain, *high.domain]]
    found: tuple[Example, Example] | None = None
    width = Fraction(0)
    stopped: Why | None = Why.STEP_LIMIT
    for _ in range(MAX_STRENGTHENING_STEPS + 1):
        asked = f"{question} by more than {format_number(width)}"
        wider = high.score - low.score > low.rational(width)
        reply = session.ask_pair(asked, low, high, [*admissible, *constraints, wider])
        if isinstance(reply, Unsat | Unknown):
            stopped = None if isinstance(reply, Unsat) else Why.BUDGET
            break
        low_example = replay(low.rubric, reply[0], asked)
        high_example = replay(high.rubric, reply[1], asked)
        if low_example is None or high_example is None:
            stopped = Why.IRRATIONAL
            break
        if high_example.score - low_example.score <= width:
            raise InternalError(
                f"{asked}: the solver's outcomes score {format_number(low_example.score)} "
                f"and {format_number(high_example.score)}"
            )
        found = low_example, high_example
        width = high_example.score - low_example.score
    if found is None:
        return stopped
    return ScoreGap(*found, stopped)
