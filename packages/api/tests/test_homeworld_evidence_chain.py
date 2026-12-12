"""Topology of the homeworld evidence chain."""

from __future__ import annotations

from dataclasses import replace

import pytest
from api.analytics.export_dependency_walk import walk_dependency_tree
from api.analytics.export_types import ExportScope
from api.analytics.exports.catalog import AnalyticExportCatalog
from api.analytics.homeworld_locator.constants import ANALYTIC_ID
from api.analytics.homeworld_locator.evidence_chain import HomeworldEvidenceChain
from api.analytics.homeworld_locator.exports import ENSURE_DEPENDENCIES
from api.errors import NotFoundError
from api.models.game import TurnInfo
from api_test_support.export_chain_test_fixtures import turn_settings_from

from tests.fixtures.export_framework.harness import first_player_id, make_fixture_query_context
from tests.test_homeworld_evidence_refine import _load_turn


def _turn(base: TurnInfo, turn_number: int, *, accelerated: int) -> TurnInfo:
    return replace(
        base,
        settings=replace(base.settings, turn=turn_number, acceleratedturns=accelerated),
        game=replace(base.game, turn=turn_number),
    )


def _chain(*, accelerated: int, baseline: int) -> HomeworldEvidenceChain:
    base = _load_turn()
    return HomeworldEvidenceChain(
        settings=_turn(base, baseline, accelerated=accelerated).settings,
        baseline_turn=baseline,
    )


# acceleratedturns, baseline turn, turn, expected prior, expected turns read
CHAIN_CASES = (
    (0, 1, 1, None, (1,)),
    (0, 1, 2, 1, (2, 1)),
    (0, 1, 5, 4, (5, 4, 3, 2, 1)),
    (1, 1, 1, None, (1,)),
    (1, 1, 3, 2, (3, 2, 1)),
    (2, 1, 2, 1, (2, 1)),
    (2, 1, 3, 2, (3, 2, 1)),
    (3, 1, 2, 1, (2, 1)),
    (3, 1, 3, 1, (3, 1)),
    (3, 1, 4, 3, (4, 3, 1)),
    (3, 1, 6, 5, (6, 5, 4, 3, 1)),
    (5, 1, 4, 3, (4, 3, 2, 1)),
    (5, 1, 5, 1, (5, 1)),
    (5, 1, 7, 6, (7, 6, 5, 1)),
    # Degraded baseline inside the accelerated window.
    (5, 3, 2, None, (3,)),
    (5, 3, 3, None, (3,)),
    (5, 3, 4, 3, (4, 3)),
    (5, 3, 5, 3, (5, 3)),
    (5, 3, 6, 5, (6, 5, 3)),
    # Degraded baseline at or past the first reliable turn.
    (3, 3, 4, 3, (4, 3)),
    (3, 5, 4, None, (5,)),
    (3, 5, 5, None, (5,)),
    (3, 5, 7, 6, (7, 6, 5)),
    (0, 5, 6, 5, (6, 5)),
    (8, 5, 8, 5, (8, 5)),
)


@pytest.mark.parametrize(
    ("accelerated", "baseline", "turn", "expected_prior", "expected_turns_read"),
    CHAIN_CASES,
)
def test_chain_prior_and_turns_read(
    accelerated: int,
    baseline: int,
    turn: int,
    expected_prior: int | None,
    expected_turns_read: tuple[int, ...],
) -> None:
    chain = _chain(accelerated=accelerated, baseline=baseline)

    assert chain.prior(turn) == expected_prior
    assert chain.turns_read(turn) == expected_turns_read


def test_chain_from_baseline_reads_the_baseline_turn_settings() -> None:
    base = _load_turn()
    stored = {3: _turn(base, 3, accelerated=5)}

    chain = HomeworldEvidenceChain.from_baseline(
        turn_settings_from(stored.get),
        game_id=base.game.id,
        perspective=base.player.id,
        baseline_turn=3,
    )

    assert chain == HomeworldEvidenceChain(settings=stored[3].settings, baseline_turn=3)


def test_chain_from_baseline_raises_when_the_baseline_turn_is_not_stored() -> None:
    base = _load_turn()

    with pytest.raises(NotFoundError):
        HomeworldEvidenceChain.from_baseline(
            turn_settings_from({}.get),
            game_id=base.game.id,
            perspective=base.player.id,
            baseline_turn=1,
        )


def _walk_dependency_turns(stored: dict[int, TurnInfo], turn: int) -> set[int]:
    """Turns the shared walk probes as dependencies of an unsatisfied homeworld scope."""
    probed: list[int] = []

    def is_ensure_satisfied(_ctx, scope: ExportScope) -> bool:
        probed.append(scope.turn)
        return scope.turn != turn

    catalog = AnalyticExportCatalog(
        analytic_id=ANALYTIC_ID,
        ensure_dependencies=ENSURE_DEPENDENCIES,
        ensure_export=lambda _ctx, _scope: False,
        materialize_export_tree=lambda _ctx, _scope: {},
        is_ensure_satisfied=is_ensure_satisfied,
    )
    ctx = make_fixture_query_context(
        stored[turn],
        stored_turns=stored,
        registry={ANALYTIC_ID: catalog},
    )
    scope = ExportScope(
        game_id=ctx.game_id,
        perspective=ctx.perspective,
        turn=turn,
        player_id=first_player_id(stored[turn]),
    )
    walk_dependency_tree(
        ctx,
        ANALYTIC_ID,
        scope,
        visiting=set(),
        backfill_earlier_turns=False,
    )
    return {probed_turn for probed_turn in probed if probed_turn != turn}


@pytest.mark.parametrize("accelerated", [0, 3, 5])
def test_shared_walk_dependency_turn_matches_chain_prior(accelerated: int) -> None:
    """Above the baseline the walk's dependency is ``chain.prior``.

    Where the walk drops the edge (the first reliable turn N), ``chain.prior`` is
    the baseline floor, which the floor rewrite owns.
    """
    base = _load_turn()
    baseline = 1
    stored = {n: _turn(base, n, accelerated=accelerated) for n in range(1, 11)}
    chain = _chain(accelerated=accelerated, baseline=baseline)

    for turn in range(baseline + 1, 11):
        walk_turns = _walk_dependency_turns(stored, turn)
        if walk_turns:
            assert walk_turns == {chain.prior(turn)}, turn
        else:
            assert chain.prior(turn) == baseline, turn
