"""Visibility analytic identity, coverage version and overlay defaults."""

ANALYTIC_ID = "visibility"
HISTORY_ANALYTIC_ID = "visibility-history"

# Version of the coverage rules behind saved coverage. Bump it when saved coverage
# would come out different: a changed rule, a region kind added or removed, or a
# change to which kinds are cumulative.
COVERAGE_ALGORITHM_VERSION = 2

# Wire default; SPA may override with client preferences.
DEFAULT_FILL_OPACITY = 0.28
