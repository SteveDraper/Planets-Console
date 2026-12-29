"""Import-isolation tests: light modules must not load the build-inference package."""

import subprocess
import sys
from pathlib import Path

_API_ROOT = Path(__file__).resolve().parent.parent
_BFF_ROOT = _API_ROOT.parent / "bff"


def _assert_import_does_not_load_inference(import_statement: str, *, cwd: Path) -> None:
    script = f"""
import sys
{import_statement}
heavy = [name for name in sys.modules if "military_score_inference" in name]
if heavy:
    raise SystemExit(f"unexpected modules: {{heavy}}")
"""
    _assert_script_succeeds(script, cwd=cwd)


def _assert_script_succeeds(script: str, *, cwd: Path) -> None:
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=cwd,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr or result.stdout


def test_catalog_module_import_does_not_load_compute_graph():
    """BFF metadata imports should not pull Core compute modules."""
    _assert_import_does_not_load_inference(
        "from api.analytics.catalog import "
        "TurnAnalyticCatalogEntry, tuple_aligned_with_turn_analytic_catalog",
        cwd=_API_ROOT,
    )


def test_catalog_entry_resolves_without_registry_import():
    """Descriptor modules can resolve catalog_entry without eager compute imports."""
    script = """
import sys
from api.analytics.catalog import catalog_entry
heavy = [name for name in sys.modules if "military_score_inference" in name]
if heavy:
    raise SystemExit(f"unexpected modules before lookup: {heavy}")
entry = catalog_entry("scores")
if entry.id != "scores":
    raise SystemExit(f"unexpected entry: {entry!r}")
heavy = [name for name in sys.modules if "military_score_inference" in name]
if heavy:
    raise SystemExit(f"unexpected modules after lookup: {heavy}")
"""
    _assert_script_succeeds(script, cwd=_API_ROOT)


def test_bff_descriptor_import_does_not_load_compute_graph():
    """BFF analytic descriptor modules should not pull Core compute at import."""
    _assert_import_does_not_load_inference("import bff.analytics.base_map", cwd=_BFF_ROOT)


def test_bff_analytics_registry_import_does_not_load_compute_graph():
    """BFF registry alignment should use the catalog without Core compute."""
    _assert_import_does_not_load_inference("import bff.analytics.registry", cwd=_BFF_ROOT)


def test_search_effort_level_import_does_not_load_inference():
    """The level is a game-wide setting, readable without the solver."""
    _assert_import_does_not_load_inference("import api.models.search_effort_level", cwd=_API_ROOT)
