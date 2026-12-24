"""A row stays solved when its player is believed to own more torpedo launcher types.

Each believed type adds a torpedo load to every ship build the search weighs, so a
wider belief set makes the same row's search much larger.
"""

from __future__ import annotations

import pytest
from api.analytics.military_score_inference.fleet_torp_overlay import FleetTorpOverlay

from tests import scoreboard_691384_fixtures as game_691384
from tests.fixtures.military_score_inference import prior_fleet_without_max_tech
from tests.scores_ladder_helpers import solve_stream_row

pytestmark = pytest.mark.usefixtures("no_scores_row_runs")

MARK_4 = "Mark 4 Photon"


@pytest.mark.parametrize(
    "believed_torpedoes",
    [(MARK_4,), (MARK_4, "Mark 6c Photon"), (MARK_4, "Heavy Proton+", "Mark 6c Photon")],
    ids=["one type", "two types", "three types"],
)
def test_691384_turn_4_player_2_holds_its_mark_4_cruiser(
    believed_torpedoes: tuple[str, ...],
) -> None:
    turn = game_691384.omitting_turn_691384_with_player_2_components()
    torpedo_ids = {torpedo.name: torpedo.id for torpedo in turn.torpedos}
    overlay = FleetTorpOverlay.from_torp_ids(torpedo_ids[name] for name in believed_torpedoes)

    result = solve_stream_row(
        turn,
        player_id=2,
        game_id=game_691384.GAME_ID,
        perspective=game_691384.PERSPECTIVE,
        prior_fleet=prior_fleet_without_max_tech(overlay=overlay),
    )

    assert game_691384.is_explained_by_the_mark_4_cruiser(result, mark_4_id=torpedo_ids[MARK_4])
