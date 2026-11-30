"""An export's mask and its content come from one hull mask revision.

``_scores_resolved`` re-checks the resolved snapshot's mask revision against
the published one, whether it gathered or read the memo, and resolves again on
a move. Past the retry cap, request entry points raise a retryable 409 and
orchestration-plane callers take the last result.
"""

from __future__ import annotations

import pytest
from api.analytics.export_types import ExportScope
from api.analytics.scores import exports as exports_module
from api.analytics.scores.export_services import resolve_scores_services
from api.analytics.scores.exports import (
    EXPORT_CATALOG,
    RevisionUnsettled,
    _materialize_scores_export_tree,
    held_scores_for_scope,
)
from api.errors import ConflictError

from tests.scores_exports_helpers import (
    GAME_ID,
    cached_inference_row,
    hull_catalog_mask_branch,
    inference_target_player_id,
    override_unlike_the_default_mask,
    perspective,
    put_persisted_row,
    scores_query_context,
)


@pytest.fixture
def export_scope(sample_turn) -> ExportScope:
    return ExportScope(
        game_id=GAME_ID,
        perspective=perspective(sample_turn),
        turn=sample_turn.settings.turn,
        player_id=inference_target_player_id(sample_turn),
    )


class ScopeGathers:
    """Counts the scope's gathers and runs ``on_row_read(gather)`` at each gather's first row read.

    The first read of the scope's own row comes right after the gather's mask
    snapshot, so a mask change there lands between the snapshot and the rows.
    """

    def __init__(self, monkeypatch, persistence, scope: ExportScope, on_row_read) -> None:
        self.count = 0
        self._hooked_gather = 0
        self._scope = scope
        self._on_row_read = on_row_read
        self._get_row = persistence.get_row
        self._gather = exports_module.gather_scores_inference_snapshot
        monkeypatch.setattr(persistence, "get_row", self._row_read)
        monkeypatch.setattr(exports_module, "gather_scores_inference_snapshot", self._gathered)

    def _gathered(self, *args, **kwargs):
        self.count += 1
        return self._gather(*args, **kwargs)

    def _row_read(self, game_id, perspective_id, host_turn, player_id):
        is_scope_row = (game_id, perspective_id, host_turn, player_id) == (
            self._scope.game_id,
            self._scope.perspective,
            self._scope.turn,
            self._scope.player_id,
        )
        if is_scope_row and self._hooked_gather != self.count:
            self._hooked_gather = self.count
            self._on_row_read(self.count)
        return self._get_row(game_id, perspective_id, host_turn, player_id)


def _flip_mask(ctx, sample_turn, scope: ExportScope) -> None:
    """Change the scope player's mask, alternating between an override and none."""
    overrides = resolve_scores_services(ctx).mask_overrides
    current = overrides.snapshot(scope.game_id, scope.player_id).user_override
    override = override_unlike_the_default_mask(sample_turn, scope.player_id)
    overrides.change(scope.game_id, scope.player_id, None if current else override)


def _published_revision(ctx, scope: ExportScope) -> int:
    return resolve_scores_services(ctx).mask_overrides.revision(scope.game_id, scope.player_id)


def test_a_mask_change_between_the_snapshot_and_the_row_read_resolves_again(
    monkeypatch, sample_turn, persistence, export_scope
):
    put_persisted_row(persistence, sample_turn, export_scope.player_id, cached_inference_row("old"))
    ctx = scores_query_context(sample_turn, persistence=persistence)
    gathers = ScopeGathers(
        monkeypatch,
        persistence,
        export_scope,
        lambda gather: _flip_mask(ctx, sample_turn, export_scope) if gather == 1 else None,
    )

    resolved = held_scores_for_scope(ctx, export_scope)

    assert gathers.count == 2
    assert resolved.snapshot.mask_snapshot.revision == _published_revision(ctx, export_scope) == 1
    assert resolved.snapshot.persisted_row is None


def test_a_new_row_read_under_an_old_snapshot_resolves_again(
    monkeypatch, sample_turn, persistence, export_scope
):
    ctx = scores_query_context(sample_turn, persistence=persistence)

    def change_then_store_a_new_mask_row(gather: int) -> None:
        if gather != 1:
            return
        _flip_mask(ctx, sample_turn, export_scope)
        put_persisted_row(
            persistence, sample_turn, export_scope.player_id, cached_inference_row("new")
        )

    gathers = ScopeGathers(monkeypatch, persistence, export_scope, change_then_store_a_new_mask_row)

    resolved = held_scores_for_scope(ctx, export_scope)

    assert gathers.count == 2
    assert resolved.snapshot.mask_snapshot.revision == 1
    assert resolved.snapshot.persisted_row is not None
    assert resolved.snapshot.persisted_row.summary == "new"


def test_a_memo_an_earlier_caller_filled_is_rechecked(sample_turn, persistence, export_scope):
    ctx = scores_query_context(sample_turn, persistence=persistence)
    earlier = held_scores_for_scope(ctx, export_scope)
    assert earlier.snapshot.mask_snapshot.revision == 0

    _flip_mask(ctx, sample_turn, export_scope)
    tree = EXPORT_CATALOG.materialize_export_tree(ctx, export_scope)

    override = override_unlike_the_default_mask(sample_turn, export_scope.player_id)
    assert tree["hullCatalogMask"] == hull_catalog_mask_branch(
        sample_turn, export_scope.player_id, override
    )
    assert held_scores_for_scope(ctx, export_scope).snapshot.mask_snapshot.revision == 1


def _mask_moves_on_every_row_read(monkeypatch, sample_turn, persistence, scope):
    ctx = scores_query_context(sample_turn, persistence=persistence)
    gathers = ScopeGathers(
        monkeypatch, persistence, scope, lambda _gather: _flip_mask(ctx, sample_turn, scope)
    )
    return ctx, gathers


def test_the_catalog_materialize_raises_a_retryable_conflict_past_the_retry_cap(
    monkeypatch, sample_turn, persistence, export_scope
):
    ctx, gathers = _mask_moves_on_every_row_read(
        monkeypatch, sample_turn, persistence, export_scope
    )

    with pytest.raises(ConflictError, match="hull mask") as raised:
        EXPORT_CATALOG.materialize_export_tree(ctx, export_scope)

    assert raised.value.http_error == 409
    assert gathers.count == 4


def test_orchestration_plane_callers_take_the_last_result_past_the_retry_cap(
    monkeypatch, sample_turn, persistence, export_scope
):
    ctx, gathers = _mask_moves_on_every_row_read(
        monkeypatch, sample_turn, persistence, export_scope
    )

    resolved = held_scores_for_scope(ctx, export_scope)
    tree = _materialize_scores_export_tree(
        ctx, export_scope, over_cap=RevisionUnsettled.RETURN_LAST
    )

    assert gathers.count == 8
    assert resolved.snapshot.mask_snapshot.revision == 3
    assert "hullCatalogMask" in tree
    assert _published_revision(ctx, export_scope) == 8
