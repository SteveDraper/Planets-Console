"""Tests for TurnAnalyticService."""

import json
from dataclasses import replace
from pathlib import Path

import pytest
from api.analytics.export_context import TurnFetchOutcome
from api.analytics.military_score_inference.search_effort import DEFAULT_SEARCH_EFFORT_LEVEL
from api.compute.orchestrator import ComputeOrchestrator
from api.compute.runtime import peek_compute_orchestrator
from api.compute.scope import ComputeScope
from api.compute.scope_node_view import ScopeNodeView
from api.compute.submission_open import SubmissionOpen
from api.concepts.ship_id_holds import opening_starter_evidence_lookup, ship_id_census_lookup
from api.errors import (
    LoginCredentialsRequiredError,
    NotFoundError,
    UpstreamPlanetsError,
)
from api.services.opening_turn_attempts import OpeningTurnAttempts
from api.services.stack import build_analytic_state_services, build_service_stack
from api.services.turn_analytic_service import TurnAnalyticService
from api.storage.memory_asset import MemoryAssetBackend
from api_test_support.export_chain_test_fixtures import (
    NO_STORED_TURNS,
    SettingsOnlyTurnFacts,
    turn_settings_from,
)

ASSETS_DIR = Path(__file__).resolve().parent.parent / "api" / "storage" / "assets"


class _StoredTurns:
    """Turn loader over an in-memory map of stored turns."""

    def __init__(self, turns):
        self._turns = turns
        self._attempts = OpeningTurnAttempts()

    def get_turn_info(self, game_id, perspective, turn_number):
        del game_id, perspective
        found = self._turns.get(turn_number)
        if found is None:
            raise NotFoundError(f"turn {turn_number} is not stored")
        return found

    def list_stored_turn_numbers(self, game_id, perspective):
        del game_id, perspective
        return sorted(self._turns)

    def ship_id_census(self, game_id, perspective, turn_number):
        del game_id, perspective
        return ship_id_census_lookup(self._turns.get)(turn_number)

    def opening_starter_evidence(self, game_id, perspective):
        del game_id, perspective
        return opening_starter_evidence_lookup(self._turns.get)()

    @property
    def opening_turn_attempts(self) -> OpeningTurnAttempts:
        return self._attempts


@pytest.fixture
def analytics_service():
    backend = MemoryAssetBackend(initial={})
    with open(ASSETS_DIR / "game_info_sample.json") as f:
        backend.put("games/628580/info", json.load(f))
    with open(ASSETS_DIR / "turn_sample.json") as f:
        backend.put("games/628580/1/turns/111", json.load(f))
    _, _, _, _, analytics, _, _ = build_service_stack(backend)
    return analytics


class TestTurnAnalytics:
    def test_base_map_returns_planet_nodes(self, analytics_service):
        data = analytics_service.get_turn_analytics(628580, 1, 111, "base-map")
        assert data["analyticId"] == "base-map"
        assert isinstance(data["nodes"], list)
        assert len(data["nodes"]) > 0
        first = data["nodes"][0]
        assert first["id"].startswith("p")
        assert "x" in first and "y" in first
        assert "planet" in first
        assert isinstance(first["planet"], dict)
        assert first["planet"]["id"] == 1
        assert "ownerName" not in first
        assert "normalWellCells" in first
        assert isinstance(first["normalWellCells"], list)
        assert len(first["normalWellCells"]) == 29
        assert data["edges"] == []

    def test_base_map_not_found_turn_raises(self, analytics_service):
        with pytest.raises(NotFoundError):
            analytics_service.get_turn_analytics(628580, 1, 999, "base-map")

    def test_scores_returns_score_rows_with_current_values_and_changes(self, analytics_service):
        data = analytics_service.get_turn_analytics(628580, 1, 111, "scores")
        assert data["analyticId"] == "scores"
        assert len(data["rows"]) == 3
        first = data["rows"][0]
        assert first["playerId"] == 8
        assert first["planets"] == {"value": 171, "change": -4}
        assert first["starbases"] == {"value": 121, "change": -2}
        assert first["warShips"] == {"value": 130, "change": 1}
        assert first["freighters"] == {"value": 26, "change": 0}
        assert first["military"] == {"value": 2509092, "change": -53869}
        assert first["priorityPoints"] == {"value": 217, "change": 54}

    def test_scores_table_does_not_submit_orchestrator(self, analytics_service, monkeypatch):
        def fail_orchestrator(**_kwargs):
            raise AssertionError("scores REST must not submit table/map compute")

        monkeypatch.setattr(
            "api.compute.runtime.get_compute_orchestrator",
            fail_orchestrator,
        )
        data = analytics_service.get_turn_analytics(628580, 1, 111, "scores")
        assert data["analyticId"] == "scores"
        assert len(data["rows"]) == 3

    def test_base_map_does_not_submit_orchestrator(self, analytics_service, monkeypatch):
        def fail_orchestrator(**_kwargs):
            raise AssertionError("base-map REST must not submit table/map compute")

        monkeypatch.setattr(
            "api.compute.runtime.get_compute_orchestrator",
            fail_orchestrator,
        )
        data = analytics_service.get_turn_analytics(628580, 1, 111, "base-map")
        assert data["analyticId"] == "base-map"

    def test_scores_inference_stream_wrapper_forwards_export_services(
        self,
        sample_turn,
        monkeypatch,
    ):
        from api.analytics import scores
        from api.analytics.military_score_inference import inference_stream_rows

        forwarded: dict[str, object] = {}
        export_services = {"fleet": object(), "scores": object()}

        def fake_iter_scores_table_inference_events(*_args, **kwargs):
            forwarded.update(kwargs)
            yield {"type": "globalPause", "paused": False}

        # Patch the owning module: scores.__init__ lazy-imports the events
        # helper (no package re-export) to keep the military import cycle broken.
        monkeypatch.setattr(
            inference_stream_rows,
            "iter_scores_table_inference_events",
            fake_iter_scores_table_inference_events,
        )

        stream = scores.iter_scores_table_inference_stream(
            sample_turn,
            (8,),
            reload_host_turn=lambda: sample_turn,
            game_id=628580,
            perspective=1,
            export_services=export_services,
            search_effort_level=DEFAULT_SEARCH_EFFORT_LEVEL,
        )

        assert next(stream) == {"type": "globalPause", "paused": False}
        assert forwarded["export_services"] is export_services
        assert forwarded.get("query_context") is None

    def test_iter_fleet_table_stream_keeps_factory_ctx_ensure_turn(
        self,
        analytics_service,
        monkeypatch,
    ):
        from api.analytics.fleet import fleet_table_stream_rows

        captured: dict[str, object] = {}

        def fake_iter(*_args, **kwargs):
            captured.update(kwargs)
            yield from ()

        monkeypatch.setattr(
            fleet_table_stream_rows,
            "iter_fleet_table_stream_events",
            fake_iter,
        )
        list(analytics_service.iter_fleet_table_stream(628580, 1, 111, (1,), username="captain"))
        query_ctx = captured["query_context"]
        assert query_ctx is not None
        assert query_ctx.ensure_turn is not None
        assert not hasattr(captured["fleet_services"], "ensure_turn")

        list(analytics_service.iter_fleet_table_stream(628580, 1, 111, (1,), username=""))
        assert captured["query_context"].ensure_turn is None

    def test_iter_fleet_table_stream_reloads_the_stored_host_turn(
        self,
        analytics_service,
        sample_turn,
        monkeypatch,
    ):
        from api.analytics.fleet import fleet_table_stream_rows

        captured: dict[str, object] = {}

        def fake_iter(*_args, **kwargs):
            captured.update(kwargs)
            yield from ()

        monkeypatch.setattr(fleet_table_stream_rows, "iter_fleet_table_stream_events", fake_iter)
        stored_turns = {111: sample_turn}
        monkeypatch.setattr(
            analytics_service._turns, "get_turn_info", _StoredTurns(stored_turns).get_turn_info
        )
        list(analytics_service.iter_fleet_table_stream(628580, 1, 111, (1,)))
        restored_turn = replace(sample_turn, ships=[])
        stored_turns[111] = restored_turn

        assert captured["reload_host_turn"]() is restored_turn

    def test_iter_scores_table_inference_stream_keeps_factory_ctx_ensure_turn(
        self,
        analytics_service,
        monkeypatch,
    ):
        from api.analytics.military_score_inference import inference_stream_rows

        captured: dict[str, object] = {}

        def fake_iter(*_args, **kwargs):
            captured.update(kwargs)
            yield {"type": "globalPause", "paused": False}

        monkeypatch.setattr(
            inference_stream_rows,
            "iter_scores_table_inference_events",
            fake_iter,
        )
        stream = analytics_service.iter_scores_table_inference_stream(
            628580, 1, 111, (8,), username="captain"
        )
        assert next(stream) == {"type": "globalPause", "paused": False}
        assert captured["search_effort_level"] is DEFAULT_SEARCH_EFFORT_LEVEL
        query_ctx = captured["query_context"]
        assert query_ctx is not None
        assert query_ctx.ensure_turn is not None

        list(
            analytics_service.iter_scores_table_inference_stream(628580, 1, 111, (8,), username="")
        )
        assert captured["query_context"].ensure_turn is None

    def test_factory_ctx_fills_a_fleet_chain_hole_when_username_is_set(self, sample_turn):
        """Login-backed ctx.ensure_turn auto-fetches a missing prior turn on DAG prepare."""
        from api.analytics.export_turn_fill import prepare_dependency_chain_turns
        from api.analytics.export_types import ExportScope
        from api.analytics.turn_roster import iter_turn_players
        from api.serialization.backfill_earlier_turns import (
            backfill_earlier_turns_document,
            backfill_earlier_turns_store_key,
        )
        from api.storage.memory_asset import MemoryAssetBackend

        from tests.fixtures.export_framework.harness import clone_turn_at

        turns = {
            1: clone_turn_at(sample_turn, 1),
            3: clone_turn_at(sample_turn, 3),
        }
        fetched: list[int] = []
        storage = MemoryAssetBackend(initial={})
        storage.put(backfill_earlier_turns_store_key(628580), backfill_earlier_turns_document(True))

        class _FetchingTurns(_StoredTurns):
            def ensure_turn_stored(self, game_id, perspective, turn_number, params, planets):
                del game_id, perspective, params, planets
                fetched.append(turn_number)
                turns[turn_number] = clone_turn_at(sample_turn, turn_number)
                return True

        class _FakePlanets:
            @staticmethod
            def from_config():
                return object()

        svc = TurnAnalyticService(
            _FetchingTurns(turns),  # type: ignore[arg-type]
            build_analytic_state_services(
                storage, stored_turn_facts=SettingsOnlyTurnFacts(turn_settings_from(turns.get))
            ),
            orchestrator=peek_compute_orchestrator,
            planets_client_factory=_FakePlanets.from_config,
        )
        _turn, ctx = svc._build_analytic_query_context(628580, 1, 3, username="captain")
        player_id = next(iter_turn_players(sample_turn)).id
        prepare_dependency_chain_turns(
            ctx,
            "fleet",
            ExportScope(
                game_id=628580,
                perspective=1,
                turn=3,
                player_id=player_id,
            ),
            backfill_earlier_turns=ctx.backfill_earlier_turns_enabled(),
            before_fetch=lambda: None,
        )
        assert fetched == [2]

    @pytest.mark.parametrize(
        ("raised", "outcome"),
        [
            (None, TurnFetchOutcome.STORED),
            (LoginCredentialsRequiredError("no stored key"), TurnFetchOutcome.MISSING_LOGIN),
            (UpstreamPlanetsError("loadturn failed"), TurnFetchOutcome.FAILED),
            (NotFoundError("no stored game info"), TurnFetchOutcome.FAILED),
            (OSError("disk"), TurnFetchOutcome.FAILED),
        ],
        ids=["stored", "missing_login", "upstream", "not_found", "os_error"],
    )
    def test_the_turn_fetch_hook_reports_its_outcome(self, sample_turn, raised, outcome):
        class _StoringTurns(_StoredTurns):
            def ensure_turn_stored(self, game_id, perspective, turn_number, params, planets):
                del game_id, perspective, turn_number, params, planets
                if raised is not None:
                    raise raised
                return True

        svc = TurnAnalyticService(
            _StoringTurns({111: sample_turn}),  # type: ignore[arg-type]
            build_analytic_state_services(
                MemoryAssetBackend(initial={}),
                stored_turn_facts=SettingsOnlyTurnFacts(NO_STORED_TURNS),
            ),
            orchestrator=peek_compute_orchestrator,
            planets_client_factory=object,
        )
        _turn, ctx = svc._build_analytic_query_context(628580, 1, 111, username="captain")

        assert ctx.ensure_turn is not None
        assert ctx.ensure_turn(110) is outcome

    def test_the_turn_fetch_hook_stores_without_reading_the_turn_back(self, sample_turn):
        stored: list[int] = []
        decoded: list[int] = []

        class _CountingTurns(_StoredTurns):
            def get_turn_info(self, game_id, perspective, turn_number):
                decoded.append(turn_number)
                return super().get_turn_info(game_id, perspective, turn_number)

            def ensure_turn_stored(self, game_id, perspective, turn_number, params, planets):
                del game_id, perspective, params, planets
                stored.append(turn_number)
                return True

        svc = TurnAnalyticService(
            _CountingTurns({111: sample_turn}),  # type: ignore[arg-type]
            build_analytic_state_services(
                MemoryAssetBackend(initial={}),
                stored_turn_facts=SettingsOnlyTurnFacts(NO_STORED_TURNS),
            ),
            orchestrator=peek_compute_orchestrator,
            planets_client_factory=object,
        )
        _turn, ctx = svc._build_analytic_query_context(628580, 1, 111, username="captain")
        assert ctx.ensure_turn is not None
        decoded.clear()

        assert ctx.ensure_turn(110) is TurnFetchOutcome.STORED
        assert stored == [110]
        assert decoded == []

    def test_scores_row_inference_blocks_on_prior_turn_fleet_ensure(self, sample_turn, monkeypatch):
        """The row endpoint runs the fleet ensure when the prior-turn ledger is not final."""
        from api.analytics import scores
        from api.analytics.export_types import ExportScope
        from api.analytics.fleet import exports as fleet_exports
        from api.analytics.turn_roster import iter_turn_players

        from tests.fixtures.export_framework.harness import clone_turn_at

        turns = {
            110: clone_turn_at(sample_turn, 110),
            111: clone_turn_at(sample_turn, 111),
        }

        ensured_scopes: list[ExportScope] = []

        def record_fleet_ensure(_ctx, scope):
            ensured_scopes.append(scope)
            return False

        captured: dict[str, object] = {}

        def capture_row_inference(*_args, **kwargs):
            captured.update(kwargs)
            return {}

        monkeypatch.setattr(fleet_exports, "ensure_fleet_export", record_fleet_ensure)
        monkeypatch.setattr(scores, "get_scores_row_inference", capture_row_inference)
        svc = TurnAnalyticService(
            _StoredTurns(turns),  # type: ignore[arg-type]
            build_analytic_state_services(
                MemoryAssetBackend(initial={}),
                stored_turn_facts=SettingsOnlyTurnFacts(turn_settings_from(turns.get)),
            ),
            orchestrator=peek_compute_orchestrator,
        )
        player_id = next(iter_turn_players(sample_turn)).id

        svc.get_scores_row_inference(628580, 1, 111, player_id)

        assert ensured_scopes == [
            ExportScope(game_id=628580, perspective=1, turn=110, player_id=player_id)
        ]
        assert captured["prior_fleet"].input_status == "pending"

    def test_scores_row_inference_names_the_ship_in_the_donors_stored_ledger(
        self, sample_turn, monkeypatch
    ):
        """The row endpoint reads another player's final prior-turn ledger and reports it."""
        from api.analytics.fleet import exports as fleet_exports

        from tests.fixtures.export_framework.harness import clone_turn_at
        from tests.fixtures.military_sat_admission import donor_score, peer_score
        from tests.fixtures.military_score_inference import without_player_minefields
        from tests.fixtures.ship_transfer_families import (
            known_spec_warship_military_2x,
            known_spec_warship_record,
        )
        from tests.fleet_fixtures import final_fleet_ledger

        player_id, donor_id = 8, 3
        ship_2x = known_spec_warship_military_2x(sample_turn, hull_id=24, beam_count=2)
        receiver_score = replace(
            peer_score(
                sample_turn,
                ownerid=player_id,
                shipchange=1,
                freighterchange=0,
                militarychange=ship_2x // 2,
            ),
            starbases=0,
            prioritypointchange=0,
        )
        turns = {turn: clone_turn_at(sample_turn, turn) for turn in (110, 111)}
        turns[111] = replace(
            without_player_minefields(turns[111], player_id),
            scores=(receiver_score, donor_score(sample_turn, donor_id, warship=-1)),
        )
        monkeypatch.setattr(fleet_exports, "ensure_fleet_export", lambda _ctx, _scope: False)
        state = build_analytic_state_services(
            MemoryAssetBackend(initial={}),
            stored_turn_facts=SettingsOnlyTurnFacts(turn_settings_from(turns.get)),
        )
        donor_ledger = final_fleet_ledger(donor_id)
        donor_ledger.ledger.records.append(
            known_spec_warship_record("donor-ship", hull_id=24, beam_count=2)
        )
        state.fleet_persistence.put_ledger(628580, 1, 110, donor_id, donor_ledger)
        svc = TurnAnalyticService(
            _StoredTurns(turns),  # type: ignore[arg-type]
            state,
            orchestrator=peek_compute_orchestrator,
        )

        row = svc.get_scores_row_inference(628580, 1, 111, player_id)

        assert row["donorLedgers"] == [
            {
                "playerId": donor_id,
                "status": "recorded",
                "unpricedWarships": 0,
                "inferredWarships": 0,
            }
        ]
        assert row["solutions"][0]["actions"][0]["donorRecords"] == [
            {"recordId": "donor-ship", "total2x": ship_2x}
        ]

    def test_fleet_services_resolve_the_orchestrator_at_query_time(self):
        """Fleet services see the orchestrator the resolver returns when queried, not when built."""
        scope = ComputeScope(
            analytic_id="fleet", game_id=628580, perspective=1, turn=3, player_id=2
        )
        view = ScopeNodeView(
            state="running",
            step_index=0,
            dependency_scopes=frozenset(),
            result_wire=None,
            submission_open=SubmissionOpen(on_walk=True),
        )

        class _OneNodeOrchestrator:
            def peek_scope_view(self, peeked: ComputeScope) -> ScopeNodeView | None:
                return view if peeked == scope else None

        process_orchestrator: list[ComputeOrchestrator] = []
        svc = TurnAnalyticService(
            _StoredTurns({}),  # type: ignore[arg-type]
            build_analytic_state_services(
                MemoryAssetBackend(initial={}),
                stored_turn_facts=SettingsOnlyTurnFacts(NO_STORED_TURNS),
            ),
            orchestrator=lambda: process_orchestrator[0] if process_orchestrator else None,
        )
        fleet_services = svc._fleet_compute_services(
            628580, 1, scores_services=svc._scores_export_context()
        )

        assert fleet_services.scope_views.peek_scope_view(scope) is None

        process_orchestrator.append(_OneNodeOrchestrator())  # type: ignore[arg-type]
        assert fleet_services.scope_views.peek_scope_view(scope) is view

    def test_export_query_context_wires_hatch_read_without_table_compute(self, analytics_service):
        ctx = analytics_service.export_query_context(628580, 1, 111)
        result = ctx.hatch_read("connections", ["$"])
        assert result.status == "unavailable"
        assert result.reason == "empty_catalog"
        assert "scores" in ctx.export_services
        assert "fleet" in ctx.export_services
