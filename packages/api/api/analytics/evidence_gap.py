"""What evidence a stored fleet ledger or scoreboard row is missing.

A stored artefact with no gap reflects every piece of evidence its analytic
reads. Fleet ledgers and scoreboard rows name their gaps with the same kinds.
"""

from __future__ import annotations

from enum import StrEnum


class EvidenceGapKind(StrEnum):
    """One piece of evidence a stored fleet ledger or scoreboard row lacks.

    ``FLEET_HISTORY_BEHIND_MARK``: the fleet history it was built from may be
    older than the player's evidence mark (``FleetEvidenceMark.is_on_mark`` is
    false for it).
    ``THIS_TURN_SCOREBOARD``: a fleet ledger that does not include its own
    turn's scoreboard result yet. Fleet only.
    ``PRIOR_FLEET_INCOMPLETE``: the previous-turn fleet it was built on is
    missing or not ensure-final.
    """

    FLEET_HISTORY_BEHIND_MARK = "fleet_history_behind_mark"
    THIS_TURN_SCOREBOARD = "this_turn_scoreboard"
    PRIOR_FLEET_INCOMPLETE = "prior_fleet_incomplete"
