"""Per-row stream orchestration for policy-ladder and accelerated inference paths."""

from __future__ import annotations

from dataclasses import dataclass, field, replace

from api.analytics.fleet.types import CounterpartyFleetLoader
from api.analytics.military_score_inference.accelerated_segment_result import (
    AcceleratedSegmentResult,
)
from api.analytics.military_score_inference.actions import ActionCatalog
from api.analytics.military_score_inference.hopeless_classifier import (
    HopelessRowFacts,
    hopeless_row_facts_from_session,
)
from api.analytics.military_score_inference.hull_catalog_mask import ResolvedHullCatalogMask
from api.analytics.military_score_inference.inference_accelerated import (
    accelerated_row,
    row_segment_solve,
)
from api.analytics.military_score_inference.inference_path import AcceleratedPath
from api.analytics.military_score_inference.inference_stream_domain_events import RowComplete
from api.analytics.military_score_inference.inference_stream_session import (
    InferenceRowStreamSession,
)
from api.analytics.military_score_inference.inference_target import (
    observation_from_accelerated_segment,
)
from api.analytics.military_score_inference.models import (
    InferenceObservation,
    InferenceProblem,
    InferenceResult,
)
from api.analytics.military_score_inference.policy_ladder import finalize_policy_ladder_result
from api.analytics.military_score_inference.policy_ladder_state import PolicyLadderState
from api.analytics.military_score_inference.prior_turn_fleet_resolution import (
    PriorTurnFleetTorpResolution,
)
from api.analytics.military_score_inference.row_complete_factory import (
    row_complete_wire_payload_from_api_payload,
    stopped_row_complete_from_base,
    stopped_row_complete_from_ladder,
)
from api.analytics.military_score_inference.search_effort import SearchEffortLimits
from api.analytics.military_score_inference.ship_first_overshoot import (
    resolve_ship_first_overshoot_plan,
)
from api.analytics.military_score_inference.tier_policy import (
    InferenceTierPolicyStep,
    resolve_tier_policies,
    search_effort_limits_with_scaled_steps,
)
from api.concepts.accelerated_scoreboard_split import AcceleratedInferenceSegment
from api.models.game import TurnInfo
from api.models.player import Score


def new_ladder_state(
    session: InferenceRowStreamSession,
    *,
    load_counterparty_fleet: CounterpartyFleetLoader | None = None,
) -> PolicyLadderState:
    """Build a fresh ladder, seeded with the session's mask, row facts and search effort level.

    ``load_counterparty_fleet`` is the donor-ledger loader for warship arrivals
    and the incoming warship floor. The scores tier registry supplies it when the session has a
    query context and the row does not solve in accelerated segments.
    """
    search_effort, policy_steps = search_effort_limits_with_scaled_steps(
        session.search_effort_level, resolve_tier_policies()
    )
    return _assemble_ladder_state(
        session,
        policy_steps=policy_steps,
        search_effort=search_effort,
        resolved_mask=session.resolved_mask,
        hopeless_context=hopeless_row_facts_from_session(session),
        load_counterparty_fleet=load_counterparty_fleet,
    )


def continue_ladder_state(
    previous: PolicyLadderState,
    session: InferenceRowStreamSession,
) -> PolicyLadderState:
    """Build the next accelerated segment's ladder from the previous segment's.

    Every carried input comes from ``previous``, where ``None`` is a real value,
    so the ladder does not depend on the session it started with: a session with
    another search effort level does not change the row's limits. The row stays
    cut off once any segment's search was. The prior fleet is not carried: each
    tier step takes it as an argument. No accelerated segment has a counterparty
    fleet loader. The session's observation and turn feed only the overshoot
    plan; every RowRun for one scores scope shares the same stored scoreboard
    turns, so they cannot differ between runs.
    """
    return _assemble_ladder_state(
        session,
        policy_steps=previous.policy_steps,
        search_effort=previous.search_effort,
        resolved_mask=previous.resolved_mask,
        hopeless_context=previous.hopeless_context,
        search_cut_off=previous.search_cut_off,
    )


def _assemble_ladder_state(
    session: InferenceRowStreamSession,
    *,
    policy_steps: tuple[InferenceTierPolicyStep, ...],
    search_effort: SearchEffortLimits | None,
    resolved_mask: ResolvedHullCatalogMask | None,
    hopeless_context: HopelessRowFacts | None,
    load_counterparty_fleet: CounterpartyFleetLoader | None = None,
    search_cut_off: bool = False,
) -> PolicyLadderState:
    return PolicyLadderState(
        policy_steps=policy_steps,
        search_effort=search_effort,
        resolved_mask=resolved_mask,
        hopeless_context=hopeless_context,
        load_counterparty_fleet=load_counterparty_fleet,
        search_cut_off=search_cut_off,
        ship_first_overshoot=resolve_ship_first_overshoot_plan(
            session.observation,
            session.turn,
            hopeless_context=hopeless_context,
        ),
    )


@dataclass
class InferenceStreamOrchestration:
    """Mutable accelerated-segment state for one scheduled inference row.

    A split row solves its own segments; a backfill row solves its source's.
    Every method that builds a terminal takes the row's own ``prior_fleet``, whose
    input status the terminal reports; the session holds it, as a tier wire can
    replace it.
    """

    path: AcceleratedPath
    row_score: Score
    row_turn: TurnInfo
    current_segment_index: int = 0
    segment_solves: list[AcceleratedSegmentResult] = field(default_factory=list)
    resolved_mask: ResolvedHullCatalogMask | None = None

    @property
    def segments(self) -> tuple[AcceleratedInferenceSegment, ...]:
        return self.path.segments

    @property
    def solve_score(self) -> Score:
        score, _ = self.path.solve_row(self.row_score, self.row_turn)
        return score

    @property
    def solve_turn(self) -> TurnInfo:
        _, turn = self.path.solve_row(self.row_score, self.row_turn)
        return turn

    def restarted(self) -> InferenceStreamOrchestration:
        """A copy with no segment solved yet: same path, row score and row turn."""
        return replace(
            self,
            current_segment_index=0,
            segment_solves=[],
            resolved_mask=None,
        )

    def current_segment(self) -> AcceleratedInferenceSegment | None:
        if self.current_segment_index >= len(self.segments):
            return None
        return self.segments[self.current_segment_index]

    def current_observation(self) -> InferenceObservation:
        segment = self.current_segment()
        if segment is None:
            raise RuntimeError("accelerated stream orchestration has no active segment")
        return observation_from_accelerated_segment(self.solve_score, self.solve_turn, segment)

    def exhausted_segments_row_complete(
        self, prior_fleet: PriorTurnFleetTorpResolution | None
    ) -> RowComplete | None:
        """Return a terminal row when segments are already consumed; else None.

        Used when a late or duplicate tier job finds no active segment (e.g. after
        a serialized peer finished the accelerated path).
        """
        if self.current_segment() is not None:
            return None
        if self.segment_solves:
            return self._accelerated_stream_row_complete(prior_fleet)
        return None

    def current_solve_turn(self) -> TurnInfo:
        return self.solve_turn

    def row_segment_solve(self) -> AcceleratedSegmentResult | None:
        """The finished solve of the segment the row shows, or None before it finishes."""
        return row_segment_solve(self.path, self.segment_solves)

    def row_segment_observation(self) -> InferenceObservation:
        """What the segment the row shows is solved on, named for the row's own turn."""
        observation = observation_from_accelerated_segment(
            self.solve_score, self.solve_turn, self.path.row_segment
        )
        return replace(observation, turn=self.row_turn.settings.turn)

    def record_segment_ladder_complete(
        self,
        *,
        observation: InferenceObservation,
        result: InferenceResult,
        catalog: ActionCatalog | None,
        problem: InferenceProblem | None,
        policy_steps_attempted: list[str],
        step_diagnostics: list[dict[str, object]],
    ) -> None:
        segment = self.current_segment()
        if segment is None:
            return
        self.segment_solves.append(
            AcceleratedSegmentResult(
                segment=segment,
                observation=observation,
                result=result,
                catalog=catalog,
                problem=problem,
                policy_steps_attempted=policy_steps_attempted,
                step_diagnostics=step_diagnostics,
            )
        )
        self.current_segment_index += 1

    def has_more_segments(self) -> bool:
        return self.current_segment_index < len(self.segments)

    def _accelerated_stream_row_complete(
        self, prior_fleet: PriorTurnFleetTorpResolution | None
    ) -> RowComplete:
        row = accelerated_row(
            self.path,
            self.row_score,
            self.row_turn,
            self.segment_solves,
            prior_fleet=prior_fleet,
            resolved_mask=self.resolved_mask,
        )
        return RowComplete(
            result=row.result,
            wire_payload=row_complete_wire_payload_from_api_payload(row.payload),
        )

    def record_ladder_segment_complete(
        self,
        ladder_state: PolicyLadderState,
        observation: InferenceObservation,
        turn: TurnInfo,
    ) -> None:
        result, catalog, problem, policy_steps_attempted, step_diagnostics = (
            finalize_policy_ladder_result(ladder_state, observation, turn)
        )
        self.resolved_mask = ladder_state.resolved_mask
        self.record_segment_ladder_complete(
            observation=observation,
            result=result,
            catalog=catalog,
            problem=problem,
            policy_steps_attempted=policy_steps_attempted,
            step_diagnostics=step_diagnostics,
        )

    def finish_ladder_segment(
        self,
        ladder_state: PolicyLadderState,
        observation: InferenceObservation,
        turn: TurnInfo,
        prior_fleet: PriorTurnFleetTorpResolution | None,
    ) -> RowComplete | None:
        """Record one segment's finished ladder; return the row's terminal on the last one.

        None means more segments remain, and the caller starts the next
        segment's ladder.
        """
        self.record_ladder_segment_complete(ladder_state, observation, turn)
        if self.has_more_segments():
            return None
        return self._accelerated_stream_row_complete(prior_fleet)

    def build_stopped_row_complete(
        self,
        ladder_state: PolicyLadderState,
        observation: InferenceObservation,
        turn: TurnInfo,
        prior_fleet: PriorTurnFleetTorpResolution | None,
    ) -> RowComplete:
        """The stopped row, keeping the current segment once admission has judged it.

        So a stopped row shows its own segment's product, never another one's.
        """
        if ladder_state.scoreboard_pairing is not None:
            self.record_ladder_segment_complete(ladder_state, observation, turn)
        if self.segment_solves:
            return stopped_row_complete_from_base(
                self._accelerated_stream_row_complete(prior_fleet)
            )
        return stopped_row_complete_from_ladder(
            ladder_state, observation, turn, prior_fleet=prior_fleet
        )
