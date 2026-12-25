"""Drop ship fittings that cannot land in the military window.

The catalog already stores each fitting's military score. This pass keeps a
warship fitting only when some positive count of it meets the window together
with an exact military total of the row's other elements: its free aggregates,
its other warship builds and its arrivals. The row's build slots and arrival cap
limit which totals those have. Other solver limits, such as the diversity caps,
are not applied, so a fitting that is kept may still be infeasible. A fitting
that is dropped cannot be selected.

Non-warship fittings, fittings with a forced lower bound, and fittings whose
count is already fixed at zero stay in the model. The ranking scale is not
decided here; the model build reads the max combo weight before this filter.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from functools import reduce

from api.analytics.military_score_inference.military_score_window import military_window_bounds
from api.analytics.military_score_inference.military_totals import MilitaryTotals
from api.analytics.military_score_inference.models import (
    CandidateAction,
    InferenceProblem,
    ShipBuildCombo,
    candidate_action_has_military_interval,
)
from api.analytics.military_score_inference.ship_transfer_families import is_warship_arrival

_NO_TOTAL = MilitaryTotals.of(())
_ZERO = MilitaryTotals.of((0,))

# About how many partner scores the first pass over a row's fittings uses.
_SAMPLE_SIZE = 64

# Military totals of 0, 1, 2, ... warships, indexed by how many.
_TotalsByWarships = tuple[MilitaryTotals, ...]


def reachable_ship_fittings(
    problem: InferenceProblem,
    combos: Sequence[ShipBuildCombo],
) -> tuple[ShipBuildCombo, ...]:
    """Return the fittings the CP-SAT model should still offer."""
    if not _counts_are_single_ships(problem, combos):
        return tuple(combos)

    lower, upper = military_window_bounds(
        problem.military_score_window,
        rhs=problem.observation.military_delta_2x,
        slack=problem.observation.military_partition_slack_2x,
    ).ends
    if lower is None or upper is None:
        return tuple(combos)

    warship_builds = [
        combo for combo in combos if combo.warship_delta == 1 and combo.upper_bound > 0
    ]
    unreached = [combo for combo in warship_builds if combo.lower_bound == 0]
    if not unreached:
        return tuple(combos)

    others = _OtherElements.of_problem(problem, combos, warship_builds, window_width=upper - lower)
    partner_scores = [combo.score_delta_2x for combo in warship_builds]
    for sample in _partner_samples(partner_scores, others):
        unreached = _unreached_fittings(unreached, others, partner_scores=sample, lower=lower)
        if not unreached:
            return tuple(combos)
    unreached_ids = {combo.combo_id for combo in unreached}
    return tuple(combo for combo in combos if combo.combo_id not in unreached_ids)


def _partner_samples(scores: Sequence[int], others: _OtherElements) -> Iterator[Sequence[int]]:
    """Scores the other warship builds may have: a sample of them, then every one.

    A fitting that the sample reaches is reachable, and on most rows it reaches
    nearly all of them. Only the last pass decides that a fitting is unreachable.
    """
    if others.most_builds > 0 and len(scores) > 2 * _SAMPLE_SIZE:
        yield scores[:: len(scores) // _SAMPLE_SIZE]
    yield scores


def _unreached_fittings(
    fittings: Sequence[ShipBuildCombo],
    others: _OtherElements,
    *,
    partner_scores: Sequence[int],
    lower: int,
) -> list[ShipBuildCombo]:
    """Fittings that no count, with partners of these scores, puts in the window.

    A shortfall is the window's lower end minus the fitting's own score. A fitting is
    reached when some total of the other elements lifts it into the window.
    """
    scores = [combo.score_delta_2x for combo in fittings]
    lowest_score, highest_score = min(scores), max(scores)
    unreached = list(fittings)
    for count, closable in enumerate(
        others.closable_shortfalls(partner_scores, highest_shortfall=lower - lowest_score),
        start=1,
    ):
        first = lower - highest_score * count
        is_closable = closable.flags(first, lower - lowest_score * count)
        unreached = [
            combo
            for combo in unreached
            if combo.upper_bound < count
            or is_closable[lower - combo.score_delta_2x * count - first] == "0"
        ]
        if not unreached:
            break
    return unreached


@dataclass(frozen=True, slots=True)
class _OtherElements:
    """What a row offers besides one fitting's own ships.

    ``without_warships`` are the shortfalls that the elements which are not warships
    close, in any of their counts. ``arrivals`` are the totals of 0 to one fewer than
    the row's warships gained from other players.
    """

    warships: int
    fewest_arrivals: int
    without_warships: MilitaryTotals
    arrivals: _TotalsByWarships

    @classmethod
    def of_problem(
        cls,
        problem: InferenceProblem,
        combos: Sequence[ShipBuildCombo],
        warship_builds: Sequence[ShipBuildCombo],
        *,
        window_width: int,
    ) -> _OtherElements:
        warships = max(0, problem.observation.warship_delta)
        slots_per_ship = min(combo.build_slot_usage for combo in warship_builds)
        most_builds = (
            problem.observation.starbases_owned // slots_per_ship
            if slots_per_ship > 0
            else warships
        )
        return cls(
            warships=warships,
            fewest_arrivals=max(0, warships - most_builds),
            without_warships=_shortfalls_without_warships(problem, combos, window_width),
            arrivals=_arrival_totals(problem, highest=max(0, warships - 1)),
        )

    @property
    def most_builds(self) -> int:
        """The most other ships the row can build beside one of the fitting."""
        return self.warships - 1 - self.fewest_arrivals

    def closable_shortfalls(
        self, partner_scores: Sequence[int], *, highest_shortfall: int
    ) -> Iterator[MilitaryTotals]:
        """Shortfalls these elements close when a fitting is used 1, 2, ... times.

        The other warship builds have scores among ``partner_scores``. Each set is
        exact up to ``highest_shortfall``, the largest one any fitting has.
        """
        without_builds = self.without_warships
        # Without a negative value, a sum that passes the highest shortfall stays past it.
        ceiling = None
        if min(partner_scores) >= 0 and all(
            totals.is_empty or totals.lowest >= 0 for totals in self.arrivals
        ):
            ceiling = highest_shortfall
            without_builds = without_builds.within(None, ceiling)
            if without_builds.is_empty:
                return
            room = ceiling - without_builds.lowest
            partner_scores = [score for score in partner_scores if score <= room]
        with_builds = [without_builds]
        if self.most_builds > 0:
            partners = MilitaryTotals.of(partner_scores)
            for _ in range(self.most_builds):
                with_builds.append(with_builds[-1].plus(partners).within(None, ceiling))

        for others in range(self.warships - 1, -1, -1):
            yield reduce(
                MilitaryTotals.union,
                (
                    with_builds[others - arrived].plus(self.arrivals[arrived])
                    for arrived in range(self.fewest_arrivals, others + 1)
                ),
                _NO_TOTAL,
            )


def _counts_are_single_ships(
    problem: InferenceProblem,
    combos: Sequence[ShipBuildCombo],
) -> bool:
    """The per-warship totals assume each warship count step is one ship.

    Freighter gains and losses contribute no military score, so their deltas
    do not decide whether a warship fitting can meet the window.
    """
    for combo in combos:
        if combo.warship_delta not in (0, 1):
            return False
    for action in problem.aggregate_actions:
        if action.warship_delta not in (0, 1):
            return False
    return True


def _shortfalls_without_warships(
    problem: InferenceProblem,
    combos: Sequence[ShipBuildCombo],
    window_width: int,
) -> MilitaryTotals:
    shortfalls = MilitaryTotals.interval(-window_width, 0)
    for action in problem.aggregate_actions:
        if action.warship_delta == 0:
            shortfalls = _plus_free_action(shortfalls, action)
    for combo in combos:
        if combo.warship_delta == 0 and combo.score_delta_2x != 0:
            shortfalls = shortfalls.plus_multiples(
                combo.score_delta_2x, combo.lower_bound, combo.upper_bound
            )
    return shortfalls


def _plus_free_action(totals: MilitaryTotals, action: CandidateAction) -> MilitaryTotals:
    if action.recorded_arrivals is None and not candidate_action_has_military_interval(action):
        return totals.plus_multiples(action.score_delta_2x, action.lower_bound, action.upper_bound)
    return totals.plus(
        reduce(
            MilitaryTotals.union,
            (
                action.totals_2x(count)
                for count in range(action.lower_bound, action.upper_bound + 1)
            ),
            _NO_TOTAL,
        )
    )


def _arrival_totals(problem: InferenceProblem, *, highest: int) -> _TotalsByWarships:
    """Totals of 0 to ``highest`` warships gained from other players, within the arrival cap."""
    nothing: _TotalsByWarships = (_ZERO, *(_NO_TOTAL for _ in range(highest)))
    acquired = nothing
    traded = nothing
    for action in problem.aggregate_actions:
        if action.warship_delta == 0 or action.upper_bound <= 0:
            continue
        if is_warship_arrival(action):
            acquired = _with_warship_action(acquired, action)
        else:
            traded = _with_warship_action(traded, action)
    cap = problem.acquired_warship_cap
    if cap is not None:
        acquired = tuple(
            totals if count <= cap else _NO_TOTAL for count, totals in enumerate(acquired)
        )
    return _combined(acquired, traded)


def _with_warship_action(totals: _TotalsByWarships, action: CandidateAction) -> _TotalsByWarships:
    return _combined(
        totals,
        tuple(
            action.totals_2x(count)
            if action.lower_bound <= count <= action.upper_bound
            else _NO_TOTAL
            for count in range(len(totals))
        ),
    )


def _combined(first: _TotalsByWarships, second: _TotalsByWarships) -> _TotalsByWarships:
    """Totals of each number of warships, split in any way between two sources."""
    return tuple(
        reduce(
            MilitaryTotals.union,
            (first[count - taken].plus(second[taken]) for taken in range(count + 1)),
        )
        for count in range(len(first))
    )
