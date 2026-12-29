"""Whether a scores row save's ladder claim is still its scope's current one."""

from __future__ import annotations

from collections.abc import Callable

import pytest
from api.analytics.military_score_inference.row_run import RowRun
from api.analytics.scores.compute_orchestration import (
    LADDER_STAMP_WIRE_FIELD,
    SCORES_PERSISTENCE_POLICY,
)
from api.analytics.scores.row_lifecycle import apply_scores_row_lifecycle
from api.analytics.scores.tier_row_run_registry import (
    ClaimPrecedence,
    StampedLadderRun,
    get_row_run,
    is_current_ladder_claim,
    new_tier_row_run,
    register_row_run,
    release_tier_ladder_for_scope,
)
from api.compute import ComputeScope
from api.streaming.table_stream.row_run_lifecycle import RowLifecycleOp

from tests.scores_exports_helpers import inference_target_player_id
from tests.scores_ladder_helpers import (
    CLAIM_EXECUTION_GENERATION,
    claim_ladder,
    durable_row_complete,
    ladder_scope,
    ladder_session,
    may_still_save,
    stamp_run_ladder,
)

pytestmark = pytest.mark.usefixtures("no_scores_row_runs")

CLAIMED_EXECUTION = CLAIM_EXECUTION_GENERATION


def _register_stream_run(sample_turn, player_id: int) -> RowRun:
    run = new_tier_row_run(ladder_session(sample_turn, player_id))
    register_row_run(run, precedence=ClaimPrecedence.STREAM)
    return run


@pytest.fixture
def registry_run(sample_turn) -> tuple[RowRun, ComputeScope]:
    player_id = inference_target_player_id(sample_turn)
    return _register_stream_run(sample_turn, player_id), ladder_scope(sample_turn, player_id)


def _continue_its_own_ladder(_sample_turn, _run: RowRun, scope: ComputeScope) -> None:
    claim_ladder(scope)


def _detach(_sample_turn, run: RowRun, _scope: ComputeScope) -> None:
    apply_scores_row_lifecycle(RowLifecycleOp.DETACH, run.run_id)


def _cancel(_sample_turn, run: RowRun, _scope: ComputeScope) -> None:
    apply_scores_row_lifecycle(RowLifecycleOp.CANCEL, run.run_id)


def _retire(_sample_turn, run: RowRun, _scope: ComputeScope) -> None:
    apply_scores_row_lifecycle(RowLifecycleOp.RETIRE, run.run_id)


def _cancel_only_the_session_token(_sample_turn, run: RowRun, _scope: ComputeScope) -> None:
    run.session.cancel_token.cancel()


def _cancel_an_unclaimed_run_of_the_scope(sample_turn, run: RowRun, _scope: ComputeScope) -> None:
    other = _register_stream_run(sample_turn, run.session.player_id)
    apply_scores_row_lifecycle(RowLifecycleOp.CANCEL, other.run_id)


def _claim_again_for_the_next_execution(_sample_turn, run: RowRun, scope: ComputeScope) -> None:
    claim = claim_ladder(scope, execution_generation=CLAIMED_EXECUTION + 1)
    assert claim is not None and claim.run is run


def _claim_for_another_run(sample_turn, run: RowRun, scope: ComputeScope) -> None:
    other = _register_stream_run(sample_turn, run.session.player_id)
    claim = claim_ladder(scope)
    assert claim is not None and claim.run is other


def _end_the_node(_sample_turn, _run: RowRun, scope: ComputeScope) -> None:
    release_tier_ladder_for_scope(
        StampedLadderRun(scope=scope, execution_generation=CLAIMED_EXECUTION)
    )


@pytest.mark.parametrize(
    ("change", "is_still_current"),
    [
        (_continue_its_own_ladder, True),
        (_detach, True),
        (_cancel_only_the_session_token, True),
        (_cancel_an_unclaimed_run_of_the_scope, True),
        (_cancel, False),
        (_retire, False),
        (_claim_again_for_the_next_execution, False),
        (_claim_for_another_run, False),
        (_end_the_node, False),
    ],
)
def test_a_claim_is_current_until_its_stamp_goes_or_is_replaced(
    sample_turn,
    registry_run,
    change: Callable[[object, RowRun, ComputeScope], None],
    is_still_current: bool,
) -> None:
    run, scope = registry_run
    claim = claim_ladder(scope)
    assert claim is not None
    assert is_current_ladder_claim(scope, claim.stamp)

    change(sample_turn, run, scope)

    assert is_current_ladder_claim(scope, claim.stamp) is is_still_current


def test_a_cancel_ends_only_its_own_scopes_claim(sample_turn) -> None:
    cancelled, detached = (
        _register_stream_run(sample_turn, score.ownerid) for score in sample_turn.scores[:2]
    )
    cancelled_stamp = stamp_run_ladder(cancelled)
    detached_stamp = stamp_run_ladder(detached)

    apply_scores_row_lifecycle(RowLifecycleOp.CANCEL, cancelled.run_id)
    apply_scores_row_lifecycle(RowLifecycleOp.DETACH, detached.run_id)

    assert not may_still_save(cancelled.session, cancelled_stamp)
    assert may_still_save(detached.session, detached_stamp)


def test_an_older_executions_save_is_refused_after_a_newer_one_claims_the_same_run(ladder) -> None:
    """The run id alone would admit it: the run stays registered throughout."""
    ladder.submit()
    payload = ladder.execute_tier(durable_row_complete("from the older execution")).payload
    run_id = payload["runId"]
    next_execution = payload[LADDER_STAMP_WIRE_FIELD].execution_generation + 1
    claim = claim_ladder(ladder.scope, execution_generation=next_execution)
    assert claim is not None and claim.run.run_id == run_id

    SCORES_PERSISTENCE_POLICY.persist(ladder.ctx, ladder.scope, payload)
    assert ladder.persisted_summary() is None

    release_tier_ladder_for_scope(
        StampedLadderRun(scope=ladder.scope, execution_generation=next_execution)
    )
    assert get_row_run(run_id) is claim.run
    SCORES_PERSISTENCE_POLICY.persist(ladder.ctx, ladder.scope, payload)
    assert ladder.persisted_summary() is None
