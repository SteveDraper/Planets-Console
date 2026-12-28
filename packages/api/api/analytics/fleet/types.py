"""Domain types for the fleet turn analytic ledger."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import ClassVar, Final, Literal

from api.analytics.evidence_gap import EvidenceGapKind
from api.analytics.fleet.constants import ANALYTIC_ID

FleetShipDisposition = Literal["active", "lost", "traded", "unknown", "merged"]

FleetShipClass = Literal["warship", "freighter"]

# How a fleet ship record's builtTurn constraint compares with an observed built turn.
BuiltTurnAgreement = Literal["agrees", "unknown", "disagrees"]

# The built-turn agreements under which a known-id sighting may retire a row as
# traded: a disagreeing built turn or age means a recycled id, not a transfer.
TransferBuiltTurnAgreement = Literal["agrees", "unknown"]

FleetBoundedOperator = Literal["lte", "gte", "lt", "gt", "eq"]

FleetEvidenceEventKind = Literal[
    "scoreboard_delta",
    "inference_update",
    "sighting",
    "position_update",
    "id_bound_tightened",
    "option_set_match",
    "disposition_change",
    "alibi",
    "possibly_lost",
    "reconciliation_correction",
    "report",
    "count_collapse",
]

FLEET_SHIP_DISPOSITIONS = frozenset({"active", "lost", "traded", "unknown", "merged"})

FLEET_BOUNDED_OPERATORS = frozenset({"lte", "gte", "lt", "gt", "eq"})

FLEET_EVIDENCE_EVENT_KINDS = frozenset(
    {
        "scoreboard_delta",
        "inference_update",
        "sighting",
        "position_update",
        "id_bound_tightened",
        "option_set_match",
        "disposition_change",
        "alibi",
        "possibly_lost",
        "reconciliation_correction",
        "report",
        "count_collapse",
    }
)

SCORES_INFERENCE_EVENT_SOURCE: Final = "scores.inference"

DONOR_TRIM_EVENT_SOURCE: Final = "fleet.donor_trim"

# Which writer retired a fleet ship record. A distinct type from evidence-event
# sources; "scores.inference" (exact-set pins) shares its string with
# SCORES_INFERENCE_EVENT_SOURCE and "fleet.donor_trim" (a known-id sighting
# under another owner) with DONOR_TRIM_EVENT_SOURCE.
FleetRetirementSource = Literal["scores.inference", "fleet.donor_trim"]


class ChargeMode(Enum):
    """How a retirement source picks the scoreboard departure entry it is charged to.

    ``EXACT_TURN`` charges the entry at the retirement's own turn when that entry
    has room in the record's class, else charges nothing (unbacked).

    ``AFTER_LAST_SEEN`` charges the earliest entry with room whose scoreboard
    turn lies after the record's ``last_seen.turn`` and at or before the
    retirement turn, else charges nothing (unbacked): a drop before the player
    last saw the ship cannot be that ship leaving.
    """

    EXACT_TURN = "exact_turn"
    AFTER_LAST_SEEN = "after_last_seen"


@dataclass(frozen=True)
class FleetFieldKnown:
    value: int | str | float | bool


@dataclass(frozen=True)
class FleetFieldUnknown:
    pass


@dataclass(frozen=True)
class FleetFieldBounded:
    operator: FleetBoundedOperator
    value: int | float


@dataclass(frozen=True)
class FleetFieldOptions:
    values: tuple[int | str, ...]


@dataclass(frozen=True)
class FleetFieldRegionStarbaseCoord:
    x: int
    y: int


@dataclass(frozen=True)
class FleetFieldRegion:
    planet_ids: tuple[int, ...] = ()
    starbase_coords: tuple[FleetFieldRegionStarbaseCoord, ...] = ()
    overlay_id: str | None = None


FleetFieldConstraint = (
    FleetFieldKnown | FleetFieldUnknown | FleetFieldBounded | FleetFieldOptions | FleetFieldRegion
)


@dataclass(frozen=True)
class FleetBuildOptionSet:
    combo_id: str | None = None
    label: str = ""
    solution_rank_weight: int = 0
    hull_id: int | None = None
    engine_id: int | None = None
    beam_id: int | None = None
    torp_id: int | None = None
    # None = unknown slot fill (e.g. fog-of-war); 0 = confirmed empty; >0 = fitted count.
    beam_count: int | None = None
    launcher_count: int | None = None
    # Per-unit construction envelope on unknown-military hull-sentinel option sets.
    military_score_delta_2x_min: int | None = None
    military_score_delta_2x_max: int | None = None


@dataclass(frozen=True)
class FleetLastSeen:
    turn: int
    x: int
    y: int
    planet_id: int | None = None


@dataclass(frozen=True)
class FleetPossiblyLost:
    since_turn: int
    source: str = ""


@dataclass(frozen=True)
class FleetAlibi:
    after_turn: int
    sighting_turn: int
    source: str = ""


@dataclass
class FleetRowQualifiers:
    possibly_lost: FleetPossiblyLost | None = None
    alibi: FleetAlibi | None = None


@dataclass(frozen=True)
class FleetEvidenceEvent:
    event_id: str
    kind: FleetEvidenceEventKind
    turn: int
    source: str
    payload: dict[str, object] = field(default_factory=dict)


@dataclass
class FleetShipRecordFields:
    ship_id: FleetFieldConstraint = field(default_factory=FleetFieldUnknown)
    hull: FleetFieldConstraint = field(default_factory=FleetFieldUnknown)
    engine: FleetFieldConstraint = field(default_factory=FleetFieldUnknown)
    beams: FleetFieldConstraint = field(default_factory=FleetFieldUnknown)
    launchers: FleetFieldConstraint = field(default_factory=FleetFieldUnknown)
    built_turn: FleetFieldConstraint = field(default_factory=FleetFieldUnknown)
    location: FleetFieldConstraint = field(default_factory=FleetFieldUnknown)


@dataclass(frozen=True)
class FleetRetiredLost:
    """Retirement outcome: the ship was destroyed or otherwise lost."""

    disposition: ClassVar[Literal["lost"]] = "lost"


@dataclass(frozen=True)
class FleetRetiredTraded:
    """Retirement outcome: the ship was given to another player."""

    disposition: ClassVar[Literal["traded"]] = "traded"
    counterparty_player_id: int


FleetRetirementOutcome = FleetRetiredLost | FleetRetiredTraded


@dataclass(frozen=True)
class FleetRetirement:
    """Why and when one fleet ship record stopped being active.

    ``ship_class`` is the class the retirement leaves. ``charged_departure_turn``
    names the scoreboard departure entry the retirement is charged to, chosen once
    at retirement; None means unbacked (no entry had room). The record's
    disposition equals ``outcome.disposition``.
    """

    outcome: FleetRetirementOutcome
    turn: int
    source: FleetRetirementSource
    ship_class: FleetShipClass
    charged_departure_turn: int | None


@dataclass
class FleetShipRecord:
    record_id: str
    disposition: FleetShipDisposition = "active"
    qualifiers: FleetRowQualifiers = field(default_factory=FleetRowQualifiers)
    fields: FleetShipRecordFields = field(default_factory=FleetShipRecordFields)
    build_option_sets: list[FleetBuildOptionSet] = field(default_factory=list)
    display_default_option_set_index: int | None = None
    last_seen: FleetLastSeen | None = None
    events: list[FleetEvidenceEvent] = field(default_factory=list)
    # Present exactly when disposition is lost or traded.
    retirement: FleetRetirement | None = None


@dataclass(frozen=True)
class RetirableRecord:
    """An active fleet ship record resolved for retirement, and the class it leaves.

    ``ship_class`` is the record's known class, or the requested class when the
    record's is unknown. Produced only by ``disposition.retirable_record`` (by
    convention) and consumed immediately, never held across another retirement.
    """

    record: FleetShipRecord
    ship_class: FleetShipClass


CounterpartyFleetStatus = Literal["final", "missing", "not_final"]


@dataclass(frozen=True, slots=True)
class CounterpartyFleet:
    """Another player's ships on the prior chain turn, and whether its ledger can be used.

    ``status`` is ``final`` for an ensure-final ledger, ``missing`` when none is
    stored, and ``not_final`` for a stored ledger that is not ensure-final. Only a
    ``final`` fleet is evidence, and only then does the loader fill ``active_records``.
    A ``final`` fleet can have no active ship.
    """

    status: CounterpartyFleetStatus
    active_records: tuple[FleetShipRecord, ...]


CounterpartyFleetLoader = Callable[[int], CounterpartyFleet]


@dataclass(frozen=True)
class FleetCountDiscrepancy:
    host_turn: int
    active_row_count: int
    scoreboard_implied_count: int
    report_refs: tuple[str, ...] = ()


@dataclass(frozen=True)
class FleetScoreboardDeparture:
    """Per-class ships the player's scoreboard row lost on one scoreboard turn.

    Counts are non-negative and not both zero; a turn with no drop has no entry.
    """

    scoreboard_turn: int
    warships: int
    freighters: int

    def drops(self, ship_class: FleetShipClass) -> int:
        """The drop count of ``ship_class`` on this scoreboard turn."""
        if ship_class == "warship":
            return self.warships
        return self.freighters


@dataclass
class FleetAcquisitionLedger:
    player_id: int
    player_name: str = ""
    records: list[FleetShipRecord] = field(default_factory=list)
    discrepancy: FleetCountDiscrepancy | None = None
    scoreboard_departures: list[FleetScoreboardDeparture] = field(default_factory=list)


@dataclass(frozen=True)
class FleetMaterializationProvenance:
    """Per-player closure flags for fleet@N materialization legs.

    ``turn_evidence_at_n`` and ``prior_ledger_at_n_minus_1`` mean those inputs
    arrived. ``eliminated_at_turn`` is a separate finality rule: the player is
    eliminated on this turn, so the ledger is empty and does not claim a prior
    ledger or closed scores evidence.
    """

    turn_evidence_at_n: bool = False
    prior_ledger_at_n_minus_1: bool = False
    eliminated_at_turn: bool = False

    @property
    def is_final(self) -> bool:
        if self.eliminated_at_turn:
            return True
        return self.turn_evidence_at_n and self.prior_ledger_at_n_minus_1


@dataclass(frozen=True)
class FleetEvidenceMark:
    """Durable scores-evidence generation for one player.

    ``applies_from_turn`` is the earliest host turn whose fleet ledgers must
    carry ``evidence_generation``. Turns before that are on the mark whatever
    generation they carry. ``None`` means no durable bump has narrowed the
    range, so every turn must carry the generation.

    ``is_on_mark`` is the one comparison of a stored generation with the mark,
    for fleet ledgers and scoreboard rows alike.
    """

    evidence_generation: int = 0
    applies_from_turn: int | None = None

    @property
    def is_absent(self) -> bool:
        """Whether no mark was ever written: generation 0 with ``appliesFromTurn`` unset."""
        return self.evidence_generation == 0 and self.applies_from_turn is None

    def is_before_applies_from(self, turn: int) -> bool:
        """Whether ``turn`` is before ``appliesFromTurn``, so its fleet is on the mark."""
        return self.applies_from_turn is not None and turn < self.applies_from_turn

    def is_on_mark(self, turn: int, generation: int) -> bool:
        """Whether fleet at ``turn``, stamped with ``generation``, is on this mark.

        A turn before ``appliesFromTurn`` is on the mark. Otherwise the
        generation must equal the mark's.
        """
        return self.is_before_applies_from(turn) or generation == self.evidence_generation

    @classmethod
    def first_at(cls, baseline_turn: int) -> FleetEvidenceMark:
        """A player's first mark: generation 1 from ``baseline_turn``."""
        return cls(evidence_generation=1, applies_from_turn=baseline_turn)

    def widened_to(self, turn: int) -> FleetEvidenceMark:
        """This mark with ``appliesFromTurn`` moved backward to ``turn``, never forward.

        An unset ``appliesFromTurn`` becomes ``turn``. The generation is unchanged.
        """
        if self.applies_from_turn is not None and turn >= self.applies_from_turn:
            return self
        return replace(self, applies_from_turn=turn)

    def reopened_from(self, turn: int) -> FleetEvidenceMark:
        """This mark once fleet from ``turn`` on must be built again, generation unchanged.

        An absent mark becomes the first mark at ``turn``. A mark with no
        ``appliesFromTurn`` already covers every turn and stays as it is.
        """
        if self.is_absent:
            return FleetEvidenceMark.first_at(turn)
        if self.applies_from_turn is None:
            return self
        return self.widened_to(turn)

    def asks_for_more_than(self, earlier: FleetEvidenceMark) -> bool:
        """Whether fleet that is on ``earlier`` can be off this mark.

        True when the generation rose, which includes the first mark stored, or
        when the turns that must carry it now start earlier. An unset
        ``appliesFromTurn`` covers every turn, so setting it asks for less.
        """
        if self.evidence_generation > earlier.evidence_generation:
            return True
        if earlier.applies_from_turn is None:
            return False
        return self.applies_from_turn is None or self.applies_from_turn < earlier.applies_from_turn


@dataclass(frozen=True)
class RerunAffectedTurns:
    """The turns whose fleet a scores re-run with a changed answer makes stale.

    ``first`` and ``last`` are both included; a ``last`` of None has no end.
    ``mark_reopens_from`` is the turn the player's evidence mark reopens from, which
    can be later than ``first``, or None when the mark stays as it is.
    """

    first: int
    last: int | None
    mark_reopens_from: int | None

    def includes(self, turn: int) -> bool:
        return self.first <= turn and (self.last is None or turn <= self.last)


@dataclass(frozen=True)
class StampCurrentEvidenceMark:
    """Write the generation on the player's current evidence mark.

    A ledger put always stores an integer generation. This value means that
    integer is the mark's generation, read at write time.
    """


STAMP_CURRENT_EVIDENCE_MARK = StampCurrentEvidenceMark()


class FleetLedgerWriteIntent(Enum):
    """Which stored ledger a fleet ledger put may replace.

    ``REPLACE_ANY`` replaces whatever is stored. ``REPLACE_NON_FINAL`` replaces
    only a missing ledger or one that is not ensure-final under the player's
    current evidence mark: a refresh derived from an earlier turn's ledger
    must not overwrite a final result computed for that turn.
    """

    REPLACE_ANY = "replace_any"
    REPLACE_NON_FINAL = "replace_non_final"


@dataclass(kw_only=True)
class PersistedLedgerMetadata:
    """What a stored ledger file says about its ledger, apart from the ledger itself.

    Together with the player's evidence mark, it decides whether the ledger is
    ensure-final.
    """

    provenance: FleetMaterializationProvenance = field(
        default_factory=FleetMaterializationProvenance,
    )
    materialization_version: int = 0
    evidence_generation: int = 0


@dataclass(kw_only=True)
class PersistedFleetLedger(PersistedLedgerMetadata):
    """One player's fleet acquisition ledger at a turn, plus its metadata."""

    ledger: FleetAcquisitionLedger


@dataclass(frozen=True)
class PersistedLedgerPaint:
    """A stored ledger as a fleet stream paints it: the file and its evidence gaps.

    ``evidence_gaps`` were computed when the ledger was written or read, under
    the mark of that moment (``fleet_ledger_evidence_gaps``).
    """

    stored: PersistedFleetLedger
    evidence_gaps: frozenset[EvidenceGapKind]


@dataclass
class FleetTurnSnapshot:
    analytic_id: str = ANALYTIC_ID
    game_id: int = 0
    perspective: int = 0
    turn: int = 0
    materialization_version: int = 0
    players: list[FleetAcquisitionLedger] = field(default_factory=list)
