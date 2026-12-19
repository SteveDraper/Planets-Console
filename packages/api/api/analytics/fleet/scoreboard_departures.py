"""Scoreboard departures: a player's per-class scoreboard drops, and the charges against them.

A **fleet scoreboard departure** records how many warships and freighters a
player's own scoreboard row lost on one scoreboard turn (loss, gift or capture),
whatever else that row built. Entries are recorded once per turn, carried down
the chain with the rest of the ledger, and never edited.

A retirement is charged to at most one entry, chosen once when the row is
retired and stored on its ``FleetRetirement``. An entry's room in a class is
its drop count minus the retirements charged to it in that class; the
unretired drops of a class are the sum of that room over every entry.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from types import MappingProxyType

from api.analytics.fleet.types import (
    DONOR_TRIM_EVENT_SOURCE,
    SCORES_INFERENCE_EVENT_SOURCE,
    ChargeMode,
    FleetAcquisitionLedger,
    FleetRetirementSource,
    FleetScoreboardDeparture,
    FleetShipClass,
    RetirableRecord,
)
from api.concepts.scoreboard_deltas import reported_scoreboard_deltas
from api.concepts.scoreboard_rows import (
    current_turn_score_for_player,
    has_inferable_scoreboard_row,
)
from api.exceptions import FleetLedgerInvariantError
from api.models.game import TurnInfo


def record_scoreboard_departures(ledger: FleetAcquisitionLedger, turn: TurnInfo) -> None:
    """Record this turn's per-class drops of the player's own scoreboard row.

    Drops are ``max(0, -delta)`` per class of the row's reported deltas, so a
    same-class build nets against losses on one turn. Nothing is recorded when
    the row is missing, has no inferable deltas, or drops nothing. The entry is
    keyed by the shell turn. Raises ``FleetLedgerInvariantError`` when the
    ledger already holds an entry for that turn.
    """
    scoreboard_turn = turn.settings.turn
    if any(entry.scoreboard_turn == scoreboard_turn for entry in ledger.scoreboard_departures):
        raise FleetLedgerInvariantError(
            f"fleet ledger of player {ledger.player_id} already records scoreboard "
            f"departures for turn {scoreboard_turn}"
        )
    score = current_turn_score_for_player(turn, ledger.player_id)
    if score is None or not has_inferable_scoreboard_row(score, turn):
        return
    deltas = reported_scoreboard_deltas(score, turn)
    if deltas is None:
        return
    warships = max(0, -deltas.warship_delta)
    freighters = max(0, -deltas.freighter_delta)
    if warships == 0 and freighters == 0:
        return
    ledger.scoreboard_departures.append(
        FleetScoreboardDeparture(
            scoreboard_turn=scoreboard_turn,
            warships=warships,
            freighters=freighters,
        )
    )


def charged_retirements(ledger: FleetAcquisitionLedger) -> Counter[tuple[int, FleetShipClass]]:
    """Retirements charged per (departure turn, class)."""
    return Counter(
        (record.retirement.charged_departure_turn, record.retirement.ship_class)
        for record in ledger.records
        if record.retirement is not None and record.retirement.charged_departure_turn is not None
    )


def departure_room(
    entry: FleetScoreboardDeparture,
    ship_class: FleetShipClass,
    charged: Counter[tuple[int, FleetShipClass]],
) -> int:
    """Drops of ``ship_class`` at ``entry`` not yet charged; negative when over-charged.

    ``charged`` is the ledger's ``charged_retirements``.
    """
    return entry.drops(ship_class) - charged[(entry.scoreboard_turn, ship_class)]


def unretired_drops(ledger: FleetAcquisitionLedger, ship_class: FleetShipClass) -> int:
    """Drops of ``ship_class`` across every entry not yet charged by a retirement."""
    charged = charged_retirements(ledger)
    return sum(departure_room(entry, ship_class, charged) for entry in ledger.scoreboard_departures)


DepartureWindow = Callable[
    [FleetAcquisitionLedger, RetirableRecord, int], tuple[FleetScoreboardDeparture, ...]
]


def _exact_turn_window(
    ledger: FleetAcquisitionLedger,
    _retirable: RetirableRecord,
    turn: int,
) -> tuple[FleetScoreboardDeparture, ...]:
    return tuple(entry for entry in ledger.scoreboard_departures if entry.scoreboard_turn == turn)


def _after_last_seen_window(
    ledger: FleetAcquisitionLedger,
    retirable: RetirableRecord,
    turn: int,
) -> tuple[FleetScoreboardDeparture, ...]:
    record = retirable.record
    if record.last_seen is None:
        raise FleetLedgerInvariantError(
            f"fleet record {record.record_id} of player {ledger.player_id} has never "
            "been seen and cannot be charged after its last sighting"
        )
    last_seen_turn = record.last_seen.turn
    return tuple(
        sorted(
            (
                entry
                for entry in ledger.scoreboard_departures
                if last_seen_turn < entry.scoreboard_turn <= turn
            ),
            key=lambda entry: entry.scoreboard_turn,
        )
    )


# Candidate entries a retirement may be charged to, in preference order, per mode.
_MODE_WINDOW: MappingProxyType[ChargeMode, DepartureWindow] = MappingProxyType(
    {
        ChargeMode.EXACT_TURN: _exact_turn_window,
        ChargeMode.AFTER_LAST_SEEN: _after_last_seen_window,
    }
)

# How each retirement source picks its departure entry.
_CHARGE_MODE: MappingProxyType[FleetRetirementSource, ChargeMode] = MappingProxyType(
    {
        SCORES_INFERENCE_EVENT_SOURCE: ChargeMode.EXACT_TURN,
        DONOR_TRIM_EVENT_SOURCE: ChargeMode.AFTER_LAST_SEEN,
    }
)


def charge_departure(
    ledger: FleetAcquisitionLedger,
    retirable: RetirableRecord,
    *,
    turn: int,
    source: FleetRetirementSource,
) -> int | None:
    """The departure turn a retirement of ``retirable`` at ``turn`` is charged to.

    The source's charge mode names the candidate entries; the first with room in
    ``retirable.ship_class`` is charged. None when none has room (unbacked).
    Read-only: the caller stores the result on the record's retirement.
    """
    window = _MODE_WINDOW[_CHARGE_MODE[source]]
    ship_class = retirable.ship_class
    charged = charged_retirements(ledger)
    for entry in window(ledger, retirable, turn):
        if departure_room(entry, ship_class, charged) > 0:
            return entry.scoreboard_turn
    return None
