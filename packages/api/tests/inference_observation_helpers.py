"""Inference observations for test rows whose scoreboard deltas are known."""

from api.analytics.military_score_inference.inference_target import build_inference_observation
from api.analytics.military_score_inference.models import InferenceObservation
from api.concepts.scoreboard_deltas import reported_scoreboard_deltas
from api.models.game import TurnInfo
from api.models.player import Score


def reported_row_observation(score: Score, turn: TurnInfo) -> InferenceObservation:
    """The observation inference builds for a row with known deltas."""
    deltas = reported_scoreboard_deltas(score, turn)
    assert deltas is not None, f"player {score.ownerid}'s row has no known deltas"
    return build_inference_observation(score, turn, deltas)
