"""Unit tests for the shared contiguous-turn fill helper used by ensure chains."""

from __future__ import annotations

from dataclasses import replace

import pytest
from api.analytics.export_context import TurnFetchOutcome
from api.analytics.export_dependency_walk import DependencyWalkResult
from api.analytics.export_turn_fill import (
    fill_missing_dependency_chain_turns,
    missing_dependency_chain_turns,
)
from api.analytics.export_types import ExportScope
from api.exceptions import RESULT_FAILURE_CLIENT_DETAIL, client_error_detail
from api.models.game import TurnInfo
from api_test_support.export_chain_test_fixtures import (
    PROCESS_SCOPE_NODE_VIEWS,
    enable_backfill_earlier_turns,
    memory_fleet_persistence,
)
from api_test_support.fleet_compute_services_helpers import build_ephemeral_fleet_compute_services

from tests.compute_dag_test_helpers import walk_and_plan
from tests.fixtures.export_framework.harness import (
    build_stored_turn_chain,
    clone_turn_at,
    first_player_id,
    make_fixture_query_context,
)


def _fetch_permitted() -> None:
    """A ``before_fetch`` that lets the fill fetch."""


def _scope(ctx, turn: int) -> ExportScope:
    return ExportScope(game_id=ctx.game_id, perspective=ctx.perspective, turn=turn)


def test_fill_reports_contiguous_chain_without_fetching(sample_turn):
    turns = build_stored_turn_chain(sample_turn, through_turn=3)
    ctx = make_fixture_query_context(turns[3], stored_turns=turns)
    fetched: list[int] = []

    fill = fill_missing_dependency_chain_turns(
        ctx,
        _scope(ctx, 3),
        ensure_turn=lambda turn_number: fetched.append(turn_number) or TurnFetchOutcome.STORED,
        before_fetch=_fetch_permitted,
    )

    assert fill.still_missing is None
    assert fill.fetched_turns == ()
    assert fill.auto_fetch_unavailable is False
    assert fetched == []


def test_fill_reports_first_hole_without_ensure_turn_hook(sample_turn):
    turns = {1: clone_turn_at(sample_turn, 1), 3: clone_turn_at(sample_turn, 3)}
    ctx = make_fixture_query_context(turns[3], stored_turns=turns)

    fill = fill_missing_dependency_chain_turns(
        ctx, _scope(ctx, 3), ensure_turn=None, before_fetch=_fetch_permitted
    )

    assert fill.still_missing == 2
    assert fill.auto_fetch_unavailable is True
    assert fill.fetched_turns == ()


def test_fill_fetches_every_hole_below_the_scope_turn(sample_turn):
    turns = {1: clone_turn_at(sample_turn, 1), 4: clone_turn_at(sample_turn, 4)}
    ctx = make_fixture_query_context(turns[4], stored_turns=turns)
    requested: list[int] = []

    def ensure_turn(turn_number: int) -> TurnFetchOutcome:
        requested.append(turn_number)
        turns[turn_number] = clone_turn_at(sample_turn, turn_number)
        return TurnFetchOutcome.STORED

    fill = fill_missing_dependency_chain_turns(
        ctx, _scope(ctx, 4), ensure_turn=ensure_turn, before_fetch=_fetch_permitted
    )

    assert requested == [2, 3]
    assert fill.fetched_turns == (2, 3)
    assert fill.still_missing is None
    assert fill.auto_fetch_unavailable is False


@pytest.mark.parametrize(
    "outcome",
    [TurnFetchOutcome.FAILED, TurnFetchOutcome.MISSING_LOGIN, TurnFetchOutcome.STORED],
    ids=["failed", "missing_login", "stored_but_unreadable"],
)
def test_fill_stops_at_the_first_turn_not_stored(sample_turn, outcome):
    """A hook that does not store the turn, or stores one the read-back cannot see, stops it."""
    turns = {1: clone_turn_at(sample_turn, 1), 5: clone_turn_at(sample_turn, 5)}
    ctx = make_fixture_query_context(turns[5], stored_turns=turns)
    requested: list[int] = []

    def ensure_turn(turn_number: int) -> TurnFetchOutcome:
        requested.append(turn_number)
        if turn_number != 2:
            return outcome
        turns[turn_number] = clone_turn_at(sample_turn, turn_number)
        return TurnFetchOutcome.STORED

    fill = fill_missing_dependency_chain_turns(
        ctx, _scope(ctx, 5), ensure_turn=ensure_turn, before_fetch=_fetch_permitted
    )

    assert requested == [2, 3]
    assert fill.fetched_turns == (2,)
    assert fill.still_missing == 3
    assert fill.auto_fetch_unavailable is False


class _FetchRefused(RuntimeError):
    pass


def _refuse_fetch() -> None:
    raise _FetchRefused("may not fetch here")


def test_before_fetch_runs_once_after_the_holes_are_found_and_before_the_first_fetch(sample_turn):
    turns = {1: clone_turn_at(sample_turn, 1), 4: clone_turn_at(sample_turn, 4)}
    ctx = make_fixture_query_context(turns[4], stored_turns=turns)
    events: list[object] = []

    def ensure_turn(turn_number: int) -> TurnFetchOutcome:
        events.append(turn_number)
        turns[turn_number] = clone_turn_at(sample_turn, turn_number)
        return TurnFetchOutcome.STORED

    fill_missing_dependency_chain_turns(
        ctx,
        _scope(ctx, 4),
        ensure_turn=ensure_turn,
        before_fetch=lambda: events.append("before_fetch"),
    )

    assert events == ["before_fetch", 2, 3]


@pytest.mark.parametrize(
    ("stored", "has_hook"),
    [
        pytest.param((1, 2, 3), True, id="no_holes"),
        pytest.param((1, 3), False, id="no_hook"),
    ],
)
def test_before_fetch_is_not_called_when_nothing_would_be_fetched(sample_turn, stored, has_hook):
    turns = {turn_number: clone_turn_at(sample_turn, turn_number) for turn_number in stored}
    ctx = make_fixture_query_context(turns[3], stored_turns=turns)

    fill_missing_dependency_chain_turns(
        ctx,
        _scope(ctx, 3),
        ensure_turn=(lambda turn_number: TurnFetchOutcome.STORED) if has_hook else None,
        before_fetch=_refuse_fetch,
    )


def test_a_raising_before_fetch_propagates_with_nothing_fetched(sample_turn):
    turns = {1: clone_turn_at(sample_turn, 1), 3: clone_turn_at(sample_turn, 3)}
    ctx = make_fixture_query_context(turns[3], stored_turns=turns)
    requested: list[int] = []

    def ensure_turn(turn_number: int) -> TurnFetchOutcome:
        requested.append(turn_number)
        return TurnFetchOutcome.STORED

    with pytest.raises(_FetchRefused):
        fill_missing_dependency_chain_turns(
            ctx,
            _scope(ctx, 3),
            ensure_turn=ensure_turn,
            before_fetch=_refuse_fetch,
        )

    assert requested == []
    assert 2 not in turns


def _fleet_prepare_context(turns: dict[int, TurnInfo]):
    from api.analytics.export_context import make_analytic_query_context
    from api.analytics.options import TurnAnalyticsOptions

    shell = turns[max(turns)]
    services = build_ephemeral_fleet_compute_services(
        shell,
        persistence=memory_fleet_persistence(),
        stored_turns=turns,
        game_id=shell.game.id,
        perspective=shell.player.id,
        scope_views=PROCESS_SCOPE_NODE_VIEWS,
    )
    ctx = make_analytic_query_context(
        shell,
        TurnAnalyticsOptions(),
        game_id=shell.game.id,
        perspective=shell.player.id,
        load_turn=turns.get,
        export_services={"fleet": services},
        read_backfill_earlier_turns=services.persistence.backfill_earlier_turns_enabled,
    )
    enable_backfill_earlier_turns(ctx)
    return ctx


def _fleet_scope(ctx, turn: int, player_id: int) -> ExportScope:
    return ExportScope(
        game_id=ctx.game_id,
        perspective=ctx.perspective,
        turn=turn,
        player_id=player_id,
    )


@pytest.mark.parametrize(
    ("force_root", "expected_fetched"),
    [
        pytest.param(True, [2], id="entry_step_fills_prior_hole"),
        pytest.param(False, [], id="ensure_walk_skips_satisfied_root"),
    ],
)
def test_prepare_force_root_controls_fill_on_satisfied_root(
    sample_turn,
    force_root: bool,
    expected_fetched: list[int],
):
    """Entry-step plan must fill -1 holes; ensure walks must not demand-load them.

    Scores RowRun uses force_root (an already-ensured root still walks fleet@T-1).
    Satisfied ensure/query must not fetch sparse history the DAG will not visit.
    """
    from api.analytics.export_turn_fill import prepare_dependency_chain_turns

    turns = {1: clone_turn_at(sample_turn, 1), 3: clone_turn_at(sample_turn, 3)}
    player_id = first_player_id(sample_turn)
    requested: list[int] = []

    def ensure_turn(turn_number: int) -> TurnFetchOutcome:
        requested.append(turn_number)
        turns[turn_number] = clone_turn_at(sample_turn, turn_number)
        return TurnFetchOutcome.STORED

    ctx = _fleet_prepare_context(turns)
    ctx.ensure_turn = ensure_turn
    scope = _fleet_scope(ctx, 3, player_id)
    ctx.mark_scope_ensured("fleet", scope)

    walk = prepare_dependency_chain_turns(
        ctx,
        "fleet",
        scope,
        force_root=force_root,
        backfill_earlier_turns=ctx.backfill_earlier_turns_enabled(),
        before_fetch=_fetch_permitted,
    )

    assert requested == expected_fetched
    assert bool(walk.pending_ensure) is force_root


def test_prepare_fetches_holes_and_returns_the_walk_over_the_filled_chain(sample_turn):
    from api.analytics.export_turn_fill import prepare_dependency_chain_turns
    from api.compute.dag import plan_compute_dag
    from api.compute.registry import COMPUTE_REGISTRY

    turns = {1: clone_turn_at(sample_turn, 1), 3: clone_turn_at(sample_turn, 3)}
    player_id = first_player_id(sample_turn)
    requested: list[int] = []

    def ensure_turn(turn_number: int) -> TurnFetchOutcome:
        requested.append(turn_number)
        turns[turn_number] = clone_turn_at(sample_turn, turn_number)
        return TurnFetchOutcome.STORED

    ctx = _fleet_prepare_context(turns)
    ctx.ensure_turn = ensure_turn
    walk = prepare_dependency_chain_turns(
        ctx,
        "fleet",
        _fleet_scope(ctx, 3, player_id),
        backfill_earlier_turns=ctx.backfill_earlier_turns_enabled(),
        before_fetch=_fetch_permitted,
    )

    assert requested == [2]
    assert walk.turn_unavailable is None
    planned = plan_compute_dag(walk, compute_registry=COMPUTE_REGISTRY)
    assert {node.scope.turn for node in planned if node.scope.analytic_id == "fleet"} == {1, 2, 3}


def test_prepare_raises_when_login_hook_is_missing(sample_turn):
    from api.analytics.export_turn_fill import (
        DependencyChainFillError,
        prepare_dependency_chain_turns,
    )

    turns = {1: clone_turn_at(sample_turn, 1), 3: clone_turn_at(sample_turn, 3)}
    ctx = _fleet_prepare_context(turns)

    with pytest.raises(DependencyChainFillError, match="sign in to auto-fetch"):
        prepare_dependency_chain_turns(
            ctx,
            "fleet",
            _fleet_scope(ctx, 3, first_player_id(sample_turn)),
            backfill_earlier_turns=ctx.backfill_earlier_turns_enabled(),
            before_fetch=_fetch_permitted,
        )


def test_prepare_uses_ctx_ensure_turn_when_argument_omitted(sample_turn):
    from api.analytics.export_turn_fill import prepare_dependency_chain_turns

    turns = {1: clone_turn_at(sample_turn, 1), 3: clone_turn_at(sample_turn, 3)}
    requested: list[int] = []

    def ensure_turn(turn_number: int) -> TurnFetchOutcome:
        requested.append(turn_number)
        turns[turn_number] = clone_turn_at(sample_turn, turn_number)
        return TurnFetchOutcome.STORED

    ctx = _fleet_prepare_context(turns)
    ctx.ensure_turn = ensure_turn
    prepare_dependency_chain_turns(
        ctx,
        "fleet",
        _fleet_scope(ctx, 3, first_player_id(sample_turn)),
        backfill_earlier_turns=ctx.backfill_earlier_turns_enabled(),
        before_fetch=_fetch_permitted,
    )
    assert requested == [2]


def test_plan_compute_dag_raises_validation_error_when_hole_remains(sample_turn):
    from api.compute.registry import COMPUTE_REGISTRY
    from api.errors import ValidationError

    turns = {1: clone_turn_at(sample_turn, 1), 3: clone_turn_at(sample_turn, 3)}
    ctx = _fleet_prepare_context(turns)

    with pytest.raises(ValidationError, match="missing turn 2"):
        walk_and_plan(
            ctx,
            "fleet",
            _fleet_scope(ctx, 3, first_player_id(sample_turn)),
            compute_registry=COMPUTE_REGISTRY,
            force_root=True,
        )


def test_missing_turns_start_at_the_accelerated_ensure_floor(sample_turn):
    accelerated = replace(
        clone_turn_at(sample_turn, 5),
        settings=replace(sample_turn.settings, turn=5, acceleratedturns=4),
    )
    turns = {
        4: replace(accelerated, settings=replace(accelerated.settings, turn=4)),
        5: accelerated,
    }
    ctx = make_fixture_query_context(accelerated, stored_turns=turns)

    assert missing_dependency_chain_turns(ctx, _scope(ctx, 5)) == ()


def _walk_reporting(*reasons, unavailable_turn: int | None):
    """Return a ``walk_dependency_tree`` stand-in whose walks stop for ``reasons`` in order."""
    remaining = list(reasons)

    def walk_dependency_tree(_ctx, _analytic_id, _scope, **_kwargs) -> DependencyWalkResult:
        return DependencyWalkResult(
            turn_unavailable=remaining.pop(0), unavailable_turn=unavailable_turn
        )

    return walk_dependency_tree


def _fetch_until(turns: dict[int, TurnInfo], sample_turn, failing_turn: int):
    def ensure_turn(turn_number: int) -> TurnFetchOutcome:
        if turn_number == failing_turn:
            return TurnFetchOutcome.FAILED
        turns[turn_number] = clone_turn_at(sample_turn, turn_number)
        return TurnFetchOutcome.STORED

    return ensure_turn


@pytest.mark.parametrize(
    (
        "stored",
        "ensure_turn_through",
        "walk_reasons",
        "reason",
        "missing_turn",
        "detail",
        "client_detail",
    ),
    [
        (
            (1, 3),
            None,
            ("turn_not_stored",),
            "turn_not_stored",
            2,
            "turn 2 is not stored (sign in to auto-fetch missing turns for the evidence chain)",
            "Turn 2 is not stored. Log in to Planets.nu to load it.",
        ),
        (
            (1, 4),
            2,
            ("turn_not_stored",),
            "turn_fetch_failed",
            2,
            "could not load turn 2 from Planets.nu (required for the evidence chain)",
            (
                "Turn 2 could not be loaded from Planets.nu. "
                "Try again, or log in again if it keeps failing."
            ),
        ),
        (
            (1, 5),
            4,
            ("turn_not_stored",),
            "turn_fetch_failed",
            4,
            (
                "could not load turn 4 from Planets.nu (required for the evidence chain; "
                "auto-fetched turns 2,3 before failure)"
            ),
            (
                "Turn 4 could not be loaded from Planets.nu. "
                "Try again, or log in again if it keeps failing."
            ),
        ),
        (
            (1, 2, 3),
            None,
            ("turn_not_stored", "turn_not_stored"),
            "turn_not_stored",
            None,
            "an intermediate turn in the evidence chain is not stored",
            "An earlier turn is not stored. Load all turns, then try again.",
        ),
        (
            (1, 2, 3),
            None,
            ("turn_not_stored", "turn_not_stored"),
            "turn_not_stored",
            5,
            "turn 5 is not stored (evidence chain requires contiguous turns)",
            "Turn 5 is not stored. Load that turn, then try again.",
        ),
        (
            (1, 2, 3),
            None,
            ("ensure_cycle",),
            "ensure_cycle",
            None,
            "turn unavailable (ensure_cycle)",
            RESULT_FAILURE_CLIENT_DETAIL,
        ),
    ],
    ids=[
        "no_login_hook",
        "first_fetch_fails",
        "fetch_fails_after_partial_fill",
        "walk_hole_of_unknown_turn",
        "walk_hole_outside_the_chain",
        "walk_reason_other_than_a_hole",
    ],
)
def test_prepare_error_carries_one_detail_per_reason(
    sample_turn,
    monkeypatch,
    stored,
    ensure_turn_through,
    walk_reasons,
    reason,
    missing_turn,
    detail,
    client_detail,
):
    from api.analytics.export_turn_fill import (
        DependencyChainFillError,
        prepare_dependency_chain_turns,
    )

    turns = {turn_number: clone_turn_at(sample_turn, turn_number) for turn_number in stored}
    shell_turn = max(stored)
    ctx = make_fixture_query_context(turns[shell_turn], stored_turns=turns)
    monkeypatch.setattr(
        "api.analytics.export_turn_fill.walk_dependency_tree",
        _walk_reporting(*walk_reasons, unavailable_turn=missing_turn),
    )
    if ensure_turn_through is not None:
        ctx.ensure_turn = _fetch_until(turns, sample_turn, ensure_turn_through)

    with pytest.raises(DependencyChainFillError) as raised:
        prepare_dependency_chain_turns(
            ctx,
            "fleet",
            _scope(ctx, shell_turn),
            backfill_earlier_turns=False,
            before_fetch=_fetch_permitted,
        )

    error = raised.value
    assert error.reason == reason
    assert error.missing_turn == missing_turn
    assert error.detail == detail
    assert str(error) == f"cannot plan compute DAG: {detail}"
    assert client_error_detail(error, "") == client_detail
