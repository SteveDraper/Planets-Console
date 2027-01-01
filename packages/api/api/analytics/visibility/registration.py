"""Registrations of the visibility analytic and its history companion."""

from api.analytics.catalog import catalog_entry
from api.analytics.registration import TurnAnalyticRegistration
from api.analytics.visibility.compute import (
    compute_visibility_history_map,
    compute_visibility_map,
)
from api.analytics.visibility.compute_orchestration import (
    VISIBILITY_COMPUTE_PROFILE,
    VISIBILITY_COVERAGE_STEP,
    VISIBILITY_PERSISTENCE_POLICY,
    VISIBILITY_SCOPE_KEY_SPEC,
    build_visibility_coverage_job,
    run_visibility_coverage,
    settled_visibility_result_wire,
)
from api.analytics.visibility.constants import ANALYTIC_ID, HISTORY_ANALYTIC_ID
from api.analytics.visibility.history_orchestration import (
    VISIBILITY_HISTORY_COMPUTE_PROFILE,
    VISIBILITY_HISTORY_PERSISTENCE_POLICY,
    VISIBILITY_HISTORY_STEP,
    build_visibility_history_job,
    run_visibility_history,
)


def _load_visibility_export_catalog():
    from api.analytics.visibility.exports import EXPORT_CATALOG

    return EXPORT_CATALOG


def _load_visibility_history_export_catalog():
    from api.analytics.visibility.exports import HISTORY_EXPORT_CATALOG

    return HISTORY_EXPORT_CATALOG


REGISTRATION = TurnAnalyticRegistration(
    catalog_entry=catalog_entry(ANALYTIC_ID),
    compute=compute_visibility_map,
    export_catalog_loader=_load_visibility_export_catalog,
    scope_key_spec=VISIBILITY_SCOPE_KEY_SPEC,
    compute_profile=VISIBILITY_COMPUTE_PROFILE,
    persistence_policy=VISIBILITY_PERSISTENCE_POLICY,
    build_step_job_wires=((VISIBILITY_COVERAGE_STEP, build_visibility_coverage_job),),
    run_steps=((VISIBILITY_COVERAGE_STEP, run_visibility_coverage),),
    settled_result_wire=settled_visibility_result_wire,
)

HISTORY_REGISTRATION = TurnAnalyticRegistration(
    catalog_entry=catalog_entry(HISTORY_ANALYTIC_ID),
    compute=compute_visibility_history_map,
    export_catalog_loader=_load_visibility_history_export_catalog,
    scope_key_spec=VISIBILITY_SCOPE_KEY_SPEC,
    compute_profile=VISIBILITY_HISTORY_COMPUTE_PROFILE,
    persistence_policy=VISIBILITY_HISTORY_PERSISTENCE_POLICY,
    build_step_job_wires=((VISIBILITY_HISTORY_STEP, build_visibility_history_job),),
    run_steps=((VISIBILITY_HISTORY_STEP, run_visibility_history),),
    settled_result_wire=settled_visibility_result_wire,
)
