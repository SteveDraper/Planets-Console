"""Exact sets of military 2x totals.

A point, an interval and the sums of recorded ship values are one representation,
so the totals several catalog elements can reach together are computed the same way
for all of them.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class MilitaryTotals:
    """A finite set of integers: bit ``n`` of ``bits`` stands for ``offset + n``.

    Construction moves ``offset`` to the lowest member (0 for the empty set), so
    equal sets compare equal.
    """

    offset: int
    bits: int

    def __post_init__(self) -> None:
        if self.bits < 0:
            raise ValueError("military totals need a non-negative bitset")
        unused = _trailing_zeros(self.bits) if self.bits else 0
        object.__setattr__(self, "offset", self.offset + unused if self.bits else 0)
        object.__setattr__(self, "bits", self.bits >> unused)

    @classmethod
    def of(cls, values: Iterable[int]) -> MilitaryTotals:
        members = tuple(values)
        if not members:
            return cls(offset=0, bits=0)
        lowest = min(members)
        packed = bytearray((max(members) - lowest) // 8 + 1)
        for value in members:
            place = value - lowest
            packed[place >> 3] |= 1 << (place & 7)
        return cls(offset=lowest, bits=int.from_bytes(packed, "little"))

    @classmethod
    def interval(cls, lowest: int, highest: int) -> MilitaryTotals:
        """Every integer from ``lowest`` to ``highest``; empty when they are inverted."""
        return cls(offset=lowest, bits=(1 << max(0, highest - lowest + 1)) - 1)

    @property
    def is_empty(self) -> bool:
        return self.bits == 0

    @property
    def lowest(self) -> int:
        self._require_members()
        return self.offset

    @property
    def highest(self) -> int:
        self._require_members()
        return self.offset + self.bits.bit_length() - 1

    def __contains__(self, total: int) -> bool:
        return total >= self.offset and bool(self.bits >> (total - self.offset) & 1)

    def flags(self, lowest: int, highest: int) -> str:
        """``1`` or ``0`` for each integer from ``lowest`` to ``highest``: whether it is a member.

        Reading one flag costs less than ``in``, which shifts the whole set.
        """
        length = max(0, highest - lowest + 1)
        shift = lowest - self.offset
        placed = self.bits >> shift if shift >= 0 else self.bits << -shift
        return f"{placed & ((1 << length) - 1):0{length}b}"[::-1][:length]

    def intervals(self) -> tuple[tuple[int, int], ...]:
        """Lowest and highest member of each run of consecutive members, ascending."""
        return tuple(
            (self.offset + start, self.offset + start + length - 1)
            for start, length in self._runs()
        )

    def plus(self, other: MilitaryTotals) -> MilitaryTotals:
        """Every sum of one member of each set; empty when either set is."""
        by_runs, shifted = sorted((self, other), key=_run_count)
        # Runs of one length are spread together, once their starts are combined.
        shifted_by_length: dict[int, int] = {}
        for start, length in by_runs._runs():
            shifted_by_length[length] = shifted_by_length.get(length, 0) | shifted.bits << start
        bits = 0
        for length, combined in shifted_by_length.items():
            bits |= _spread(combined, length)
        return MilitaryTotals(offset=self.offset + other.offset, bits=bits)

    def plus_multiples(self, step: int, fewest: int, most: int) -> MilitaryTotals:
        """Every sum of one member and ``step`` times a count from ``fewest`` to ``most``."""
        if self.is_empty or fewest > most:
            return MilitaryTotals.of(())
        return MilitaryTotals(
            offset=self.offset + min(step * fewest, step * most),
            bits=_spread(self.bits, most - fewest + 1, stride=abs(step)),
        )

    def union(self, other: MilitaryTotals) -> MilitaryTotals:
        if self.is_empty:
            return other
        if other.is_empty:
            return self
        low, high = sorted((self, other), key=lambda totals: totals.offset)
        return MilitaryTotals(
            offset=low.offset, bits=low.bits | high.bits << (high.offset - low.offset)
        )

    def intersection(self, other: MilitaryTotals) -> MilitaryTotals:
        low, high = sorted((self, other), key=lambda totals: totals.offset)
        return MilitaryTotals(
            offset=high.offset, bits=low.bits >> (high.offset - low.offset) & high.bits
        )

    def within(self, lower: int | None, upper: int | None) -> MilitaryTotals:
        """The members from ``lower`` to ``upper``; None leaves that end open."""
        if self.is_empty:
            return self
        return self.intersection(
            MilitaryTotals.interval(
                self.lowest if lower is None else lower,
                self.highest if upper is None else upper,
            )
        )

    def subtracted_from(self, total: int) -> MilitaryTotals:
        """What is left of ``total`` after each member."""
        if self.is_empty:
            return self
        return MilitaryTotals(offset=total - self.highest, bits=int(f"{self.bits:b}"[::-1], 2))

    def closest_to(self, target: int) -> int:
        """The member nearest to ``target``, the lower one on a tie."""
        self._require_members()
        below = self.within(None, target)
        above = self.within(target, None)
        if below.is_empty:
            return above.lowest
        if above.is_empty or target - below.highest <= above.lowest - target:
            return below.highest
        return above.lowest

    def _require_members(self) -> None:
        if self.is_empty:
            raise ValueError("an empty set of military totals has no members")

    def _runs(self) -> Iterator[tuple[int, int]]:
        """Start (from ``offset``) and length of each run of consecutive members."""
        start = 0
        remaining = self.bits
        while remaining:
            gap = _trailing_zeros(remaining)
            remaining >>= gap
            length = _trailing_zeros(remaining + 1)
            remaining >>= length
            yield start + gap, length
            start += gap + length


def _trailing_zeros(bits: int) -> int:
    return (bits & -bits).bit_length() - 1


def _run_count(totals: MilitaryTotals) -> int:
    return (totals.bits & ~(totals.bits << 1)).bit_count()


def _spread(bits: int, length: int, stride: int = 1) -> int:
    """Union of ``bits`` shifted by ``stride`` times every amount from 0 to ``length - 1``."""
    covered = 1
    while covered * 2 <= length:
        bits |= bits << covered * stride
        covered *= 2
    return bits | bits << (length - covered) * stride
