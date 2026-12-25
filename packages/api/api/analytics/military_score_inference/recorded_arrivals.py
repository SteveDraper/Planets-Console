"""Military values of the donor ships that can have arrived.

The ships are the donor's priced fleet records. Several arrivals from one donor are
several distinct records.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import reduce
from itertools import accumulate, pairwise, repeat

from api.analytics.military_score_inference.military_totals import MilitaryTotals


@dataclass(frozen=True, slots=True)
class DonorRecordValues:
    """The military 2x values one record's ship can have: ascending, distinct, positive."""

    record_id: str
    values_2x: tuple[int, ...]

    def __post_init__(self) -> None:
        if not self.values_2x or self.values_2x[0] <= 0:
            raise ValueError(f"record {self.record_id} needs positive military values")
        if self.values_2x != tuple(sorted(set(self.values_2x))):
            raise ValueError(f"record {self.record_id} needs ascending, distinct values")


@dataclass(frozen=True, slots=True)
class RecordedArrivals:
    """The priced records one donor's arrivals can be."""

    records: tuple[DonorRecordValues, ...]

    def __post_init__(self) -> None:
        if not self.records:
            raise ValueError("recorded arrivals need at least one record")
        if len({record.record_id for record in self.records}) != len(self.records):
            raise ValueError("recorded arrivals need distinct records")

    def totals(self, count: int) -> MilitaryTotals:
        """Totals ``count`` arrivals can have: one value from each of that many records.

        Empty when there are fewer records than arrivals.
        """
        return reduce(_with_record, self.records, _no_records(count))[count]

    def totals_with_each_record(self, count: int) -> tuple[MilitaryTotals, ...]:
        """The part of ``totals(count)`` that each record can take part in, by record.

        ``count`` is at least 1.
        """
        others = count - 1
        before = tuple(accumulate(self.records, _with_record, initial=_no_records(others)))
        after = tuple(
            accumulate(reversed(self.records), _with_record, initial=_no_records(others))
        )[::-1]
        return tuple(
            reduce(
                MilitaryTotals.union,
                (
                    before[index][earlier].plus(after[index + 1][others - earlier])
                    for earlier in range(count)
                ),
            ).plus(MilitaryTotals.of(record.values_2x))
            for index, record in enumerate(self.records)
        )


# Totals of 0, 1, 2, ... distinct records, indexed by how many.
_TotalsByCount = tuple[MilitaryTotals, ...]


def _no_records(max_count: int) -> _TotalsByCount:
    return (MilitaryTotals.of((0,)), *repeat(MilitaryTotals.of(()), max_count))


def _with_record(totals: _TotalsByCount, record: DonorRecordValues) -> _TotalsByCount:
    """``totals`` when ``record`` can be one more of the records summed."""
    if len(totals) == 1:
        return totals
    values = MilitaryTotals.of(record.values_2x)
    return (
        totals[0],
        *(without.union(fewer.plus(values)) for fewer, without in pairwise(totals)),
    )
