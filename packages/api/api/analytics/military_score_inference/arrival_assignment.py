"""Which military total each warship arrival of one solution has, and which ships have it.

An arrival's total is worked out once, when the solution is created, and stored on
its ``InferenceSolutionAction``. Later steps read the stored total and never price
the arrival again.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from itertools import accumulate
from typing import TYPE_CHECKING

from api.analytics.military_score_inference.military_totals import MilitaryTotals

if TYPE_CHECKING:
    from api.analytics.military_score_inference.models import CandidateAction


@dataclass(frozen=True, slots=True)
class ArrivalRecord:
    """A donor record that can be one of an arrival's ships.

    ``total_2x`` is the whole arrival's total when this record takes part.
    """

    record_id: str
    total_2x: int


@dataclass(frozen=True, slots=True)
class ArrivalAssignment:
    """One arrival's military total and the donor records that can explain it.

    ``total_2x`` is the total the solution's arithmetic uses. ``records`` is empty for
    an arrival with no recorded values. Entries at ``total_2x`` are the ships behind
    that total; the others are equally good alternatives. Two entries need not fit
    together in one arrival.
    """

    total_2x: int
    records: tuple[ArrivalRecord, ...]

    def __post_init__(self) -> None:
        if len({record.record_id for record in self.records}) != len(self.records):
            raise ValueError("an arrival lists each donor record once")
        if self.records and all(record.total_2x != self.total_2x for record in self.records):
            raise ValueError("a recorded arrival needs a donor record at its own total")


@dataclass(frozen=True, slots=True)
class CountedArrival:
    """One arrival action taken a fixed number of times, with the totals that can give.

    A donor with many ships of unknown fit makes these sets costly, and they depend on
    nothing else in a solution, so solutions with the same arrival share one instance.
    ``totals_with_each_record`` is empty for an arrival with no recorded values.
    """

    action: CandidateAction
    totals: MilitaryTotals
    totals_with_each_record: tuple[MilitaryTotals, ...]

    @classmethod
    def of(cls, action: CandidateAction, count: int) -> CountedArrival:
        recorded = action.recorded_arrivals
        return cls(
            action=action,
            totals=action.totals_2x(count),
            totals_with_each_record=(
                () if recorded is None else recorded.totals_with_each_record(count)
            ),
        )


def assign_arrivals(
    arrivals: Sequence[CountedArrival],
    *,
    other_totals: MilitaryTotals,
    window_lower: int | None,
    window_upper: int | None,
    observed_2x: int,
) -> dict[str, ArrivalAssignment] | None:
    """The assignment of each arrival, by action id, or None when no total fits.

    ``other_totals`` is what the solution's other elements can add up to. The explained
    total, over all of them, lies in the window and as close to ``observed_2x`` as
    possible, the lower one on a tie. Of the ways to reach it, the stored totals are the
    lowest in donor order: the first donor's as low as possible, then the next one's.

    Every record that can take part in reaching that explained total is listed, at the
    stored total when it can, otherwise at the lowest total at which it does.
    """
    in_donor_order = sorted(
        arrivals,
        key=lambda arrival: (arrival.action.counterparty_player_id or 0, arrival.action.id),
    )
    reachable = [arrival.totals for arrival in in_donor_order]
    # Sums over the arrivals before each position, and over it and all later ones
    # with the other elements.
    before = tuple(accumulate(reachable, MilitaryTotals.plus, initial=MilitaryTotals.of((0,))))
    from_here = tuple(accumulate(reversed(reachable), MilitaryTotals.plus, initial=other_totals))[
        ::-1
    ]
    explained = from_here[0].within(window_lower, window_upper)
    if explained.is_empty:
        return None
    best = explained.closest_to(observed_2x)

    assignments: dict[str, ArrivalAssignment] = {}
    left = best
    for index, arrival in enumerate(in_donor_order):
        later = from_here[index + 1]
        total_2x = reachable[index].intersection(later.subtracted_from(left)).lowest
        left -= total_2x
        assignments[arrival.action.id] = ArrivalAssignment(
            total_2x=total_2x,
            records=_records_taking_part(
                arrival,
                total_2x=total_2x,
                best_fit_totals=before[index].plus(later).subtracted_from(best),
            ),
        )
    return assignments


def _records_taking_part(
    arrival: CountedArrival,
    *,
    total_2x: int,
    best_fit_totals: MilitaryTotals,
) -> tuple[ArrivalRecord, ...]:
    """Records with a total among ``best_fit_totals``, the totals the best fit leaves open."""
    recorded = arrival.action.recorded_arrivals
    if recorded is None:
        return ()
    listed: list[ArrivalRecord] = []
    for record, totals in zip(recorded.records, arrival.totals_with_each_record, strict=True):
        fitting = totals.intersection(best_fit_totals)
        if fitting.is_empty:
            continue
        listed.append(
            ArrivalRecord(
                record_id=record.record_id,
                total_2x=total_2x if total_2x in fitting else fitting.lowest,
            )
        )
    return tuple(listed)
