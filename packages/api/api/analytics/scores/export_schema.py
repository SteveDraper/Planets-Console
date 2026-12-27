"""JSON Schema for scores turn analytic export values."""

from __future__ import annotations

from typing import Any, get_args

from api.analytics.exports.departure_receiver_schema import DEPARTURE_RECEIVER_ITEM_SCHEMA
from api.analytics.military_score_inference.uncharacterized_roster_types import DonorLedgerStatus

_DONOR_RECORD_ITEM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": (
        "One of the donor's prior-turn fleet records that can explain this arrival. When "
        "several ships arrived, two listed records need not fit together."
    ),
    "properties": {
        "recordId": {
            "type": "string",
            "description": (
                "Record id in the donor's prior-turn fleet ledger. The ledger can have been "
                "rebuilt since; skip an id it does not have."
            ),
        },
        "total2x": {
            "type": "integer",
            "description": (
                "Military score delta (times two) of the whole arrival when this record "
                "takes part. Records whose total equals the arrival's scoreDelta2xSubtotal "
                "are the ships behind that line item; the others are equally good "
                "alternatives."
            ),
        },
    },
}

_ACTION_ITEM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": "One aggregate build action attributed to this solution.",
    "properties": {
        "actionId": {
            "type": "string",
            "description": "Stable catalog action id (e.g. planet_defense_posts_added_total).",
        },
        "label": {
            "type": "string",
            "description": "Human-readable action label for display.",
        },
        "count": {
            "type": "integer",
            "description": "How many units of this aggregate action the solution assigns.",
        },
        "donorRecords": {
            "type": "array",
            "description": (
                "On a warship arrival, the donor's ships it can be. Omitted when the "
                "arrival has no recorded ships to choose from, and on every other action."
            ),
            "items": _DONOR_RECORD_ITEM_SCHEMA,
        },
        "counterpartyPlayerId": {
            "type": "integer",
            "description": (
                "Other scoreboard-row owner when public pairing pins one counterparty "
                "(trade or acquired ship). Omitted for other actions."
            ),
        },
    },
}

_SHIP_BUILD_ITEM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": "One ship build combo attributed to this solution.",
    "properties": {
        "comboId": {
            "type": "string",
            "description": "Stable ship build combo id from the inference catalog.",
        },
        "label": {
            "type": "string",
            "description": "Human-readable combo label for display.",
        },
        "count": {
            "type": "integer",
            "description": "How many ships of this combo the solution builds.",
        },
        "hullId": {
            "type": "integer",
            "description": "Host hull id for this combo.",
        },
        "engineId": {
            "type": "integer",
            "description": "Host engine id for this combo.",
        },
        "beamId": {
            "type": ["integer", "null"],
            "description": (
                "Host beam weapon id when beamCount > 0; JSON null when no beam is "
                "fitted (beamCount == 0). Absence of a beam is not encoded as a "
                "numeric sentinel."
            ),
        },
        "torpId": {
            "type": ["integer", "null"],
            "description": (
                "Host torpedo id when launcherCount > 0; JSON null when no torpedo "
                "launcher is fitted (launcherCount == 0). Absence of a torpedo is "
                "not encoded as a numeric sentinel."
            ),
        },
        "beamCount": {
            "type": "integer",
            "description": "Number of beam slots filled on this hull.",
        },
        "launcherCount": {
            "type": "integer",
            "description": "Number of torpedo launcher slots filled on this hull.",
        },
    },
}

_ARITHMETIC_LINE_ITEM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": (
        "Military score contribution from one aggregate action or ship build combo "
        "in this solution."
    ),
    "properties": {
        "actionId": {
            "type": "string",
            "description": "Present when the line item is an aggregate action.",
        },
        "comboId": {
            "type": "string",
            "description": "Present when the line item is a ship build combo.",
        },
        "label": {
            "type": "string",
            "description": "Human-readable label for the contributing action or combo.",
        },
        "count": {
            "type": "integer",
            "description": "Units of the action or combo included in this solution.",
        },
        "scoreDelta2xPerUnit": {
            "type": "integer",
            "description": "Host military score delta (times two) contributed per unit.",
        },
        "militaryChangePerUnit": {
            "type": "integer",
            "description": "Displayed military score change per unit (scoreDelta2xPerUnit // 2).",
        },
        "scoreDelta2xSubtotal": {
            "type": "integer",
            "description": "Total scoreDelta2xPerUnit * count for this line item.",
        },
        "militaryChangeSubtotal": {
            "type": "integer",
            "description": "Total military score change for this line item (subtotal // 2).",
        },
        "scoreDelta2xSubtotalMin": {
            "type": "integer",
            "description": (
                "Inclusive lower bound on scoreDelta2xSubtotal after tightening this "
                "interval action against the other elements of this solution. Omitted "
                "when the contribution is a point."
            ),
        },
        "scoreDelta2xSubtotalMax": {
            "type": "integer",
            "description": (
                "Inclusive upper bound on scoreDelta2xSubtotal after tightening this "
                "interval action against the other elements of this solution. Omitted "
                "when the contribution is a point."
            ),
        },
        "militaryChangeSubtotalMin": {
            "type": "integer",
            "description": "Displayed lower bound (scoreDelta2xSubtotalMin // 2).",
        },
        "militaryChangeSubtotalMax": {
            "type": "integer",
            "description": "Displayed upper bound (scoreDelta2xSubtotalMax // 2).",
        },
    },
}

_MILITARY_SCORE_ARITHMETIC_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": (
        "Reconciliation of how this solution's actions and ship builds sum to the "
        "observed military score delta for the row."
    ),
    "properties": {
        "observedMilitaryChange": {
            "type": "integer",
            "description": "Observed military score change for the row (display units).",
        },
        "observedMilitaryDelta2x": {
            "type": "integer",
            "description": "Observed military score delta in host times-two units.",
        },
        "explainedMilitaryChange": {
            "type": "integer",
            "description": "Military score change explained by this solution (display units).",
        },
        "explainedMilitaryDelta2x": {
            "type": "integer",
            "description": "Explained military score delta in host times-two units.",
        },
        "militaryPartitionSlack2x": {
            "type": "integer",
            "description": "Allowed slack (times-two units) when matching observed vs explained.",
        },
        "matchesObserved": {
            "type": "boolean",
            "description": (
                "True when explainedMilitaryDelta2x is within militaryPartitionSlack2x "
                "of observedMilitaryDelta2x."
            ),
        },
        "lineItems": {
            "type": "array",
            "description": "Per-action and per-combo military score contributions.",
            "items": _ARITHMETIC_LINE_ITEM_SCHEMA,
        },
    },
}

_SOLUTION_WIRE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": (
        "One held build explanation: aggregate actions, ship builds, rank weight, and "
        "optional military score reconciliation."
    ),
    "properties": {
        "objectiveValue": {
            "type": "integer",
            "description": (
                "Inference solution rank weight (UI: Plausibility). Higher means more "
                "plausible. Built from scaled integer sums of prior log-probability "
                "terms (bucketed aggregate bins, ship-combo weights) plus ranking "
                "heuristics (occurrence cost, tier overflow, partial weapon-slot "
                "penalties). Interpret as plausibility on a pseudo log-likelihood "
                "scale: monotonic with prior support, not a calibrated probability "
                "or literal joint log-likelihood. Wire name kept for solver history."
            ),
        },
        "actions": {
            "type": "array",
            "description": "Aggregate build actions assigned by this explanation.",
            "items": _ACTION_ITEM_SCHEMA,
        },
        "shipBuilds": {
            "type": "array",
            "description": "Ship build combos assigned by this explanation.",
            "items": _SHIP_BUILD_ITEM_SCHEMA,
        },
        "militaryScoreArithmetic": _MILITARY_SCORE_ARITHMETIC_SCHEMA,
        "shipFirstFamily": {
            "type": "string",
            "enum": ["mine_overshoot", "ammo_top_up"],
            "description": (
                "Core-owned ship-first family tag on an in-regime near-solution. "
                "Omitted on leftover-0 exact. SPA chrome reads this field; it does "
                "not re-derive the family."
            ),
        },
    },
}

_META_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": "Export materialization lifecycle for this scoped scores query.",
    "properties": {
        "searchStatus": {
            "type": "string",
            "enum": [
                "not_started",
                "in_progress",
                "paused",
                "stopped",
                "complete",
            ],
            "description": (
                "Inference search lifecycle for this row scope: not_started (no work "
                "yet), in_progress (scheduler or stream active), paused (global "
                "pause on active stream), stopped (user halt with held solutions), "
                "complete (terminal persisted or immediate result). Product inference "
                "outcomes (skip, residual, no_exact_solution) are not encoded here; "
                "they live on $.status."
            ),
        },
        "solutionsHeld": {
            "type": "integer",
            "description": (
                "Count of solutions currently held in the top-K ladder. Omitted when zero."
            ),
        },
        "hostTurn": {
            "type": "integer",
            "description": "Turn number for the materialized export scope.",
        },
    },
}

_DIAGNOSTICS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": (
        "Developer-facing inference diagnostics for this row. Same shape as scores row "
        "inference diagnostics wire. Present when persisted, admission, or scheduler "
        "inference produced diagnostics. Additional solver-owned keys may appear "
        "beyond those listed."
    ),
    "additionalProperties": True,
    "properties": {
        "turn": {
            "type": "integer",
            "description": "Turn number the diagnostics were produced for.",
        },
        "constraints": {
            "type": "object",
            "description": (
                "Observed constraint deltas and hard-limit display payload for the "
                "inference problem."
            ),
            "additionalProperties": True,
        },
        "actionCatalog": {
            "type": "object",
            "description": "Snapshot of aggregate actions and ship combos considered.",
            "additionalProperties": True,
        },
        "rankingHeuristics": {
            "type": "object",
            "description": "Ranking heuristic configuration applied during search.",
            "additionalProperties": True,
        },
        "solver": {
            "type": "object",
            "description": "Raw solver status and statistics from the inference run.",
            "additionalProperties": True,
        },
        "catalog_size": {
            "type": "integer",
            "description": "Total aggregate actions plus ship build combos in the catalog.",
        },
        "aggregate_action_count": {
            "type": "integer",
            "description": "Number of aggregate actions in the inference catalog.",
        },
        "ship_build_combo_count": {
            "type": "integer",
            "description": "Number of ship build combos in the inference catalog.",
        },
        "policy_step_id": {
            "type": "string",
            "description": "Active catalog policy step id for this inference run.",
        },
        "policy_step_index": {
            "type": "integer",
            "description": "Zero-based index of the active catalog policy step.",
        },
        "bucketed_action_count": {
            "type": "integer",
            "description": "Aggregate actions that use bucketed magnitude priors.",
        },
        "priorWeights": {
            "type": "object",
            "description": "Prior weight diagnostics for the active catalog step.",
            "additionalProperties": True,
        },
        "policy_steps_attempted": {
            "type": "array",
            "description": "Policy step ids attempted during multi-step inference.",
            "items": {
                "type": "string",
                "description": "One attempted policy step id.",
            },
        },
        "policy_step_attempts": {
            "type": "array",
            "description": (
                "Per-step attempt diagnostics from multi-step inference, including "
                "durationMs and newlyAdmitted solution emissions (objective + compact "
                "build/action signature)."
            ),
            "items": {
                "type": "object",
                "description": "Diagnostics for one policy step attempt.",
                "additionalProperties": True,
            },
        },
        "reason": {
            "type": "string",
            "description": "Terminal reason when inference did not run or failed early.",
        },
    },
}

_HULL_CATALOG_MASK_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": (
        "Effective hull catalog mask for this player scope. Present when player_id is "
        "set on the query scope."
    ),
    "properties": {
        "enabledHullIds": {
            "type": "array",
            "description": "Sorted hull ids enabled for ship build inference.",
            "items": {
                "type": "integer",
                "description": "One enabled host hull id.",
            },
        },
    },
}

_PLACEHOLDER_ITEM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": (
        "One post-unsat placeholder: unknown military ship (hull sentinel -1, typed id "
        "unknown_military_ship), observation-derived generic freighter (hull id 0, "
        "typed id combo_freighter), or placeholder departure (typed id "
        "placeholder_departure, class-tagged, no hullId). Not a ranked solutions[] "
        "entry. Residual / no_exact_solution / uncharacterized_roster rows include "
        "the collection; skip rows keep an empty array."
    ),
    "additionalProperties": True,
    "properties": {
        "id": {
            "type": "string",
            "description": "Typed placeholder id: unknown_military_ship or combo_freighter.",
        },
        "hullId": {
            "type": "integer",
            "description": (
                "Hull sentinel: -1 for unknown military ship, 0 for generic freighter."
            ),
        },
        "count": {
            "type": "integer",
            "description": "Unexplained positive remainder count for this placeholder.",
        },
        "militaryScoreDelta2xMin": {
            "type": "integer",
            "description": (
                "Per-unit military score delta (times two) lower bound from the race "
                "construction envelope. Present on unknown military ship placeholders."
            ),
        },
        "militaryScoreDelta2xMax": {
            "type": "integer",
            "description": (
                "Per-unit military score delta (times two) upper bound from the race "
                "construction envelope. Present on unknown military ship placeholders."
            ),
        },
        "buildSlotUsage": {
            "type": "integer",
            "description": "Starbase build-slot usage per unit (1 for both placeholder kinds).",
        },
    },
}

_PRODUCT_STATUS_SCHEMA: dict[str, Any] = {
    "type": "string",
    "enum": [
        "exact",
        "moderate_residual",
        "mine_score_residual",
        "no_exact_solution",
        "uncharacterized_roster",
        "viewpoint_owner",
        "dead",
        "full_alliance",
        "horwasp",
        "no_prior_turn",
        "player_not_found",
        "invalid_problem",
        "solver_error",
        "time_limited",
        "stopped",
        "paused",
        "pending",
        "fetch_error",
    ],
    "description": (
        "Product inference outcome for this row. Distinct from $.meta.searchStatus "
        "(lifecycle only). Includes exact, both residual statuses, no_exact_solution, "
        "per-reason admission skips, and remaining solver/problem terminals. Stealth "
        "Mode is build-inference availability, not a row status."
    ),
}

_DONOR_LEDGER_ITEM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": "How much of one donor's prior-turn fleet ledger could be priced.",
    "properties": {
        "playerId": {
            "type": "integer",
            "description": "Player that may have given the row a warship.",
        },
        "status": {
            "type": "string",
            "enum": list(get_args(DonorLedgerStatus)),
            "description": (
                "recorded: every candidate ship has a price. partial: some have one. "
                "unpriced: none has. no_warships: the ledger leaves no candidate. missing "
                "or not_final: the ledger was not used. It does not say whether the row "
                "offered the donor's recorded ships: a row that cannot afford them, or takes "
                "three or more warships, offers none."
            ),
        },
        "unpricedWarships": {
            "type": "integer",
            "description": "Candidate ships without a price, ships of unknown class included.",
        },
        "inferredWarships": {
            "type": "integer",
            "description": (
                "Candidate ships priced from inferred build option sets, which can lack "
                "the true build."
            ),
        },
    },
}

EXPORT_VALUE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": (
        "Scores turn analytic export tree for one query scope. Mirrors held inference "
        "row wire shape: lifecycle in meta, product status / leftover / placeholders "
        "as siblings of ranked solutions, optional diagnostics, and optional hull "
        "catalog mask when player_id is set."
    ),
    "properties": {
        "meta": _META_SCHEMA,
        "status": _PRODUCT_STATUS_SCHEMA,
        "solutions": {
            "type": "array",
            "description": (
                "Held top-K build explanations for this row scope, highest "
                "objectiveValue first. $.solutions[0] is the top explanation."
            ),
            "items": _SOLUTION_WIRE_SCHEMA,
        },
        "placeholders": {
            "type": "array",
            "description": (
                "Post-unsat placeholder collection for residual / no_exact_solution / "
                "uncharacterized_roster / skip rows. Sibling of $.solutions. Residual "
                "leftover stays on unexplainedMilitaryDelta2x; roster leftover is the "
                "tagged leftover sibling. Skip rows keep an empty array."
            ),
            "items": _PLACEHOLDER_ITEM_SCHEMA,
        },
        "unexplainedMilitaryDelta2x": {
            "type": "integer",
            "description": (
                "Unexplained military score leftover in host times-two units for "
                "moderate_residual, mine_score_residual, and no_exact_solution rows. "
                "Omitted for exact, uncharacterized_roster unknown-loss bounds, and "
                "admission-skip terminals. Sibling of $.solutions; not assigned onto "
                "placeholders."
            ),
        },
        "leftover": {
            "type": "object",
            "description": (
                "Tagged unknown-loss leftover for uncharacterized_roster rows. "
                "kind is point or unknown_loss_bound. A bound is not a point leftover "
                "and must not be read as unexplainedMilitaryDelta2x. Sibling of "
                "$.solutions."
            ),
            "additionalProperties": True,
            "properties": {
                "kind": {
                    "type": "string",
                    "description": "point or unknown_loss_bound.",
                },
                "lowerBound2x": {
                    "type": "integer",
                    "description": (
                        "Lower bound on unexplained military in solver 2x units when "
                        "kind is unknown_loss_bound."
                    ),
                },
                "unexplainedMilitaryDelta2x": {
                    "type": "integer",
                    "description": ("Point leftover in solver 2x units when kind is point."),
                },
            },
        },
        "latticeSignatures": {
            "type": "array",
            "description": (
                "Idle-dock class alternatives (build + placeholder departure) on "
                "uncharacterized_roster rows. Sibling of $.solutions; not ranked "
                "solutions and not solution stream events."
            ),
            "items": {
                "type": "object",
                "description": "One lattice signature pair.",
                "additionalProperties": True,
            },
        },
        "departureReceivers": {
            "type": "array",
            "description": (
                "Players that may have received the ships that left this row; being lost "
                "is always the other explanation. An empty array means none were found. "
                "Omitted when the row did not record them. Not exhaustive. Sibling of "
                "$.solutions."
            ),
            "items": DEPARTURE_RECEIVER_ITEM_SCHEMA,
        },
        "donorLedgers": {
            "type": "array",
            "description": (
                "The prior-turn fleet ledger of each player that may have given this row a "
                "warship. An empty array means there was no such donor or the row can take "
                "no arrival. Omitted when the row was not evaluated or is still being "
                "solved. Sibling of $.solutions."
            ),
            "items": _DONOR_LEDGER_ITEM_SCHEMA,
        },
        "diagnostics": _DIAGNOSTICS_SCHEMA,
        "tierEmissions": {
            "type": "array",
            "description": (
                "Compact per-policy-step emission ledger (step id, wall ms, newly "
                "admitted solutions with objective values). Durable first-class "
                "field; not stripped with full solver diagnostics."
            ),
            "items": {
                "type": "object",
                "description": "One policy-step emission record.",
                "additionalProperties": True,
            },
        },
        "hullCatalogMask": _HULL_CATALOG_MASK_SCHEMA,
    },
}
