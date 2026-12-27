"""The limits ``scripts/run_inference_corpus.py`` gives a corpus run's cases."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from api.analytics.military_score_inference.actions import DEFAULT_INFERENCE_TIME_LIMIT_SECONDS
from api.analytics.military_score_inference.search_effort import SearchEffortLevel
from typer.testing import CliRunner

from tests.inference_corpus.models import CorpusReport

SCRIPT_PATH = Path(__file__).resolve().parents[3] / "scripts" / "run_inference_corpus.py"


@pytest.fixture
def corpus_cli(monkeypatch):
    """The script's module, with a corpus run that has no storage and no cases."""
    monkeypatch.setattr(sys, "path", list(sys.path))
    spec = importlib.util.spec_from_file_location("run_inference_corpus", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "_configure_services", lambda _root: (MagicMock(),) * 4)
    monkeypatch.setattr(module, "run_local_corpus", MagicMock(return_value=CorpusReport()))
    return module


@pytest.mark.parametrize(
    ("arguments", "level", "case_time_limit_seconds"),
    [
        ([], None, DEFAULT_INFERENCE_TIME_LIMIT_SECONDS),
        (["--case-time-limit-seconds", "7.5"], None, 7.5),
        (["--case-time-limit-seconds", "0"], None, None),
        *(
            (["--search-effort-level", level.value], level, DEFAULT_INFERENCE_TIME_LIMIT_SECONDS)
            for level in SearchEffortLevel
        ),
    ],
)
def test_the_arguments_set_the_limits_of_every_case(
    corpus_cli, arguments, level, case_time_limit_seconds
) -> None:
    completed = CliRunner().invoke(corpus_cli.app, arguments)

    assert completed.exit_code == 0, completed.output
    options = corpus_cli.run_local_corpus.call_args.kwargs["case_options"]
    assert options.search_effort_level is level
    assert options.case_time_limit_seconds == case_time_limit_seconds


@pytest.mark.parametrize("seconds", ["0", "20"])
def test_a_level_and_a_case_time_limit_are_rejected_together(corpus_cli, seconds) -> None:
    completed = CliRunner().invoke(
        corpus_cli.app,
        ["--search-effort-level", "balanced", "--case-time-limit-seconds", seconds],
    )

    assert completed.exit_code == 2
    assert "--search-effort-level" in completed.output
    assert "--case-time-limit-seconds" in completed.output
    corpus_cli.run_local_corpus.assert_not_called()
