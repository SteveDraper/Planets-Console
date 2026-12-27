"""Unit tests for corpus report exit codes under hard ranking policy, and its JSON records."""

import json

import pytest
from api.analytics.military_score_inference.search_effort import SearchEffortLevel

from tests.inference_corpus.models import (
    CaseOutcome,
    CaseRunOptions,
    CorpusCaseResult,
    CorpusReport,
)
from tests.inference_corpus.report import case_result_to_dict, report_to_json


def test_exit_code_zero_for_soft_ranking_miss():
    report = CorpusReport(
        results=[
            CorpusCaseResult(
                case_id="case-a",
                outcome=CaseOutcome.RANKING_MISS,
                hard_ranking_miss=False,
            )
        ]
    )
    assert report.exit_code == 0


def test_exit_code_one_for_hard_ranking_miss():
    report = CorpusReport(
        results=[
            CorpusCaseResult(
                case_id="case-a",
                outcome=CaseOutcome.RANKING_MISS,
                hard_ranking_miss=True,
            )
        ]
    )
    assert report.exit_code == 1


def test_case_result_json_includes_ranking_fields():
    payload = case_result_to_dict(
        CorpusCaseResult(
            case_id="case-a",
            outcome=CaseOutcome.RANKING_MISS,
            ground_truth_rank=4,
            top_k=3,
            failure_message="ground truth not in top 3",
        )
    )
    assert payload["outcome"] == "ranking_miss"
    assert payload["groundTruthRank"] == 4
    assert payload["topK"] == 3
    assert payload["failureMessage"] == "ground truth not in top 3"


@pytest.mark.parametrize(
    ("case_options", "limit_fields"),
    [
        pytest.param(
            CaseRunOptions(case_time_limit_seconds=7.5),
            {"caseTimeLimitSeconds": 7.5},
            id="time-limit",
        ),
        pytest.param(
            CaseRunOptions(case_time_limit_seconds=None),
            {"caseTimeLimitSeconds": None},
            id="no-time-limit",
        ),
        pytest.param(
            CaseRunOptions(search_effort_level=SearchEffortLevel.THOROUGH),
            {"searchEffortLevel": "thorough"},
            id="level",
        ),
        pytest.param(None, {}, id="not-solved"),
    ],
)
def test_a_json_record_names_only_the_limit_its_case_solved_on(case_options, limit_fields):
    result = CorpusCaseResult(
        case_id="case-a", outcome=CaseOutcome.PASSED, case_options=case_options
    )

    [record] = json.loads(report_to_json(CorpusReport(results=[result])))

    assert record == {"caseId": "case-a", "outcome": "passed", **limit_fields}
