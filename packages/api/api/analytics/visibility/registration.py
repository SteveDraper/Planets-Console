"""Visibility turn analytic registration."""

from api.analytics.catalog import catalog_entry
from api.analytics.exports.empty import empty_export_catalog_for
from api.analytics.registration import TurnAnalyticRegistration
from api.analytics.visibility.compute import compute_visibility_map
from api.analytics.visibility.constants import ANALYTIC_ID

REGISTRATION = TurnAnalyticRegistration(
    catalog_entry=catalog_entry(ANALYTIC_ID),
    compute=compute_visibility_map,
    export_catalog=empty_export_catalog_for(ANALYTIC_ID),
)
