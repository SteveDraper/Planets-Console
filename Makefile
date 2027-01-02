.PHONY: test lint lint_frontend ci ci_full ci_checks ci_python_tests store_api_test_durations typecheck_frontend check_frontend_api_slices check_frontend_api_no_monolithic_schema test_bff test_api test_api_full test_server test_macos_host test_windows test_mcp_adapter test_scripts test_frontend generate generate_frontend_api inference_corpus inference_corpus_discover inference_corpus_probe bundle_console_package wrap_console_package console_icon console_package_probe release install_git_hooks user_guide user_guide_serve user_guide_images check_user_guide publish_user_guide

# Use workspace venv (Python 3.14) and ensure dev deps (pytest, ruff) are installed.
# `test` runs lint and unit tests (API fast suite, spread over one pytest-xdist worker per CPU;
# see `test_api_full` for solver/corpus integration).
# `ci` also runs the full frontend `tsc -b` (see `typecheck_frontend`).
test: lint test_bff test_api test_server test_mcp_adapter test_scripts test_frontend

# Fast PR/iteration loop: lint, schema checks, typecheck, tests excluding @pytest.mark.slow API cases.
# The PR workflow (.github/workflows/test.yml) runs its groups as parallel jobs.
ci: ci_checks test_api ci_python_tests test_frontend

# Full validation including slow OR-Tools / inference-corpus integration tests (`test_api_full`).
ci_full: ci_checks test_api_full ci_python_tests test_frontend

# Lint, checked-in API schema checks, the frontend typecheck, and the user guide.
ci_checks: lint check_frontend_api_slices check_frontend_api_no_monolithic_schema typecheck_frontend check_user_guide

# Every Python package's tests except the API suite.
ci_python_tests: test_bff test_server test_mcp_adapter test_scripts

# Regenerate checked-in artefacts from source (BFF OpenAPI -> frontend TypeScript types).
generate: generate_frontend_api

generate_frontend_api:
	uv sync --extra dev
	cd packages/frontend && npm run generate:api

# Fail if committed schema-<slice>.ts drift from BFF OpenAPI (dump + filter + openapi-typescript --check).
check_frontend_api_slices:
	uv sync --extra dev
	cd packages/frontend && npm run check:api:slices

# Fail if monolithic packages/frontend/src/api/schema.ts reappears (ADR 0003; issue #60).
check_frontend_api_no_monolithic_schema:
	uv sync --extra dev
	uv run python scripts/check_no_monolithic_schema.py

# Full TypeScript project build for packages/frontend (tsconfig app + node / Vite).
typecheck_frontend:
	cd packages/frontend && npx tsc -b

lint: lint_frontend
	uv sync --extra dev
	uv run ruff check packages/api packages/bff packages/server packages/mcp_adapter scripts
	uv run ruff format --check packages/api packages/bff packages/server packages/mcp_adapter scripts

# ESLint for packages/frontend; errors fail the build, warnings are advisory.
lint_frontend:
	cd packages/frontend && npx eslint .

test_bff:
	uv sync --extra dev
	PYTHONPATH=packages/bff:packages/api uv run python -m pytest packages/bff/tests

# `make test_api API_TEST_SPLITS=3 API_TEST_GROUP=2` runs one of three groups balanced by
# the stored durations; the PR workflow runs each group as its own job.
API_TEST_DURATIONS = packages/api/test_durations.json
API_TEST_SPLIT_ARGS = $(if $(API_TEST_GROUP),--splits $(API_TEST_SPLITS) --group $(API_TEST_GROUP) --splitting-algorithm least_duration --durations-path $(API_TEST_DURATIONS),)

test_api:
	uv sync --extra dev
	PYTHONPATH=packages/api uv run python -m pytest packages/api/tests -m "not slow" -n auto $(API_TEST_SPLIT_ARGS) --durations=15

# Refresh the durations the API test groups are balanced by (after adding or reshaping slow tests).
store_api_test_durations:
	uv sync --extra dev
	PYTHONPATH=packages/api uv run python -m pytest packages/api/tests -m "not slow" -n auto --store-durations --durations-path $(API_TEST_DURATIONS)

test_api_full:
	uv sync --extra dev
	PYTHONPATH=packages/api uv run python -m pytest packages/api/tests --durations=15

test_server:
	uv sync --extra dev
	PYTHONPATH=packages/server:packages/api:packages/bff:packages/mcp_adapter uv run python -m pytest packages/server/tests

# The suites with tests that need AppKit or macOS file calls, which ubuntu CI skips. Keeps the
# package extra, so the release build can run it before the bundler.
test_macos_host:
	uv sync --extra package --extra dev
	PYTHONPATH=packages/server:packages/api:packages/bff:packages/mcp_adapter uv run python -m pytest \
		packages/server/tests/test_process_host_native_macos.py \
		packages/server/tests/test_macos_installer.py

# The suites with tests that need Windows: the host's window and dialog, and the real setup
# program on a tiny packaged app. Needs Inno Setup.
# Windows separates PYTHONPATH entries with semicolons. Setup logs stay in windows-setup-tests/.
test_windows:
	uv sync --extra package --extra dev
	PYTHONPATH="packages/server;packages/api;packages/bff;packages/mcp_adapter" uv run python -m pytest \
		packages/server/tests/test_process_host_native_windows.py \
		packages/server/tests/test_windows_installer.py
	PYTHONPATH="scripts;packages/server;packages/bff;packages/api" uv run python -m pytest \
		scripts/tests/test_console_setup_program.py -v --basetemp=windows-setup-tests

test_mcp_adapter:
	uv sync --extra dev
	PYTHONPATH=packages/mcp_adapter:packages/api uv run python -m pytest packages/mcp_adapter/tests

test_scripts:
	uv sync --extra dev
	PYTHONPATH=scripts:packages/server:packages/bff:packages/api uv run python -m pytest scripts/tests

test_frontend:
	cd packages/frontend && npm run test

inference_corpus:
	uv sync --extra dev
ifndef GAME_ID
	$(error GAME_ID is required, e.g. make inference_corpus GAME_ID=628580)
endif
	PYTHONPATH=packages/api uv run python scripts/run_inference_corpus.py --game-id $(GAME_ID) $(if $(STORAGE_ROOT),--storage-root $(STORAGE_ROOT),) $(if $(FROM_TURN),--from-turn $(FROM_TURN),) $(if $(TO_TURN),--to-turn $(TO_TURN),) $(if $(SEARCH_EFFORT_LEVEL),--search-effort-level $(SEARCH_EFFORT_LEVEL),)

inference_corpus_discover:
	uv sync --extra dev
ifndef GAME_ID
	$(error GAME_ID is required, e.g. make inference_corpus_discover GAME_ID=628580)
endif
	uv run python scripts/run_inference_corpus.py discover --game-id $(GAME_ID) $(if $(STORAGE_ROOT),--storage-root $(STORAGE_ROOT),) $(if $(FROM_TURN),--from-turn $(FROM_TURN),) $(if $(TO_TURN),--to-turn $(TO_TURN),)

# Walk stored turn pairs for a finished game (default 628580) in host-turn order; stop once
# the solver accumulates STOP_AFTER_FAILURES inference failures (default 10) or
# PROBE_TIME_LIMIT_SECONDS elapses (default 300). Skips do not count toward the failure budget.
# Cases run in a process pool of PROBE_WORKERS (default 4).
inference_corpus_probe:
	uv sync --extra dev
	PYTHONPATH=packages/api uv run python scripts/run_inference_corpus.py \
		--game-id $(or $(GAME_ID),628580) \
		--stop-after-failures $(or $(STOP_AFTER_FAILURES),10) \
		--probe-time-limit-seconds $(or $(PROBE_TIME_LIMIT_SECONDS),300) \
		--workers $(or $(PROBE_WORKERS),4) \
		$(if $(STORAGE_ROOT),--storage-root $(STORAGE_ROOT),) \
		$(if $(FROM_TURN),--from-turn $(FROM_TURN),) \
		$(if $(TO_TURN),--to-turn $(TO_TURN),) \
		$(if $(MAX_COMPLEXITY),--max-complexity $(MAX_COMPLEXITY),)

# Local console-package bundler (PyInstaller onedir --windowed). Requires a prebuilt SPA.
bundle_console_package:
	uv sync --extra package --extra dev
	PYTHONPATH=packages/server:packages/api:packages/bff:packages/mcp_adapter \
		uv run python scripts/bundle_console_package.py

# Wrap bundler output into a GitHub Release .dmg (macOS) or Inno setup .exe (Windows).
wrap_console_package:
	uv sync --extra package --extra dev
	PYTHONPATH=scripts:packages/server \
		uv run python scripts/wrap_console_package.py

# Redraw the app icon files from the SVG artwork in assets/app-icon. Needs macOS and Google
# Chrome. Commit the results: release builds only read them.
console_icon:
	uv run --extra docs python scripts/render_console_icon.py

# Occupancy probe: GIL overlap, file+JSON, observation persist, AppKit-on (frozen Mac).
# Optional ``SCORES_SOLVE_TREE`` points at an existing game tree (e.g. ./.data) so
# the probe times one real scores ``tier_solve`` ``Solve()`` without opening the SPA.
# Default is unpackaged ``uv``. After ``make bundle_console_package``,
# ``make console_package_probe FROZEN=1`` runs the bundled Mac process host.
# Not part of ``make ci`` / ``make test``.
PROBE_OUTPUT ?= console-package-probe.json
CONSOLE_PACKAGE_APP = dist/console-package/Planets Console.app
CONSOLE_PACKAGE_MAC_BIN = $(CONSOLE_PACKAGE_APP)/Contents/MacOS/Planets Console
ifneq ($(strip $(SCORES_SOLVE_TREE)),)
SCORES_SOLVE_ARGS = --scores-solve-tree "$(abspath $(SCORES_SOLVE_TREE))"
else
SCORES_SOLVE_ARGS =
endif
console_package_probe:
ifndef FROZEN
	uv sync --extra dev
	PYTHONPATH=packages/server:packages/api:packages/bff:packages/mcp_adapter \
		uv run python -m server.process_host --console-package-probe --output "$(PROBE_OUTPUT)" $(SCORES_SOLVE_ARGS)
else
	uv sync --extra package --extra dev
	@test -x "$(CONSOLE_PACKAGE_MAC_BIN)" || { \
		echo "bundled process host missing at $(CONSOLE_PACKAGE_MAC_BIN); run: make bundle_console_package" >&2; \
		exit 1; \
	}
	open -n -W "$(CONSOLE_PACKAGE_APP)" --args --console-package-probe --output "$(abspath $(PROBE_OUTPUT))" $(SCORES_SOLVE_ARGS)
endif

# Bump version, open a release PR, wait for merge, tag and push (starts console-package-release).
# Extra flags: make release ARGS='--minor'  or  ARGS='--major'
release:
	uv sync --extra dev
	PYTHONPATH=scripts:packages/server uv run python scripts/make_release.py $(ARGS)

# Point this clone and all its worktrees at the hooks in scripts/git_hooks (run once).
# Git takes the hooks from the checkout it runs in, so `git worktree add` needs one whose
# branch has scripts/git_hooks.
install_git_hooks:
	git config core.hooksPath scripts/git_hooks

# User guide site (docs/user-guide; see its README.md).
USER_GUIDE_MKDOCS = uv run --extra docs mkdocs
USER_GUIDE_CONFIG = docs/user-guide/mkdocs.yml

user_guide:
	$(USER_GUIDE_MKDOCS) build --strict --clean -f $(USER_GUIDE_CONFIG)

user_guide_serve:
	$(USER_GUIDE_MKDOCS) serve -f $(USER_GUIDE_CONFIG) -a 127.0.0.1:8010

# Recapture screenshots from the running app. PLANETS_GUIDE_LOGIN is the planets.nu name saved
# in the app; SHOT limits the run to the named shots.
user_guide_images:
ifndef PLANETS_GUIDE_LOGIN
	$(error PLANETS_GUIDE_LOGIN is required, e.g. make user_guide_images PLANETS_GUIDE_LOGIN=name SHOT=fleet-map)
endif
	PLANETS_GUIDE_LOGIN="$(PLANETS_GUIDE_LOGIN)" uv run --extra docs python scripts/user_guide_capture.py $(SHOT)

# Every analytic has a page, images match shots.yml, and the site builds without warnings.
check_user_guide: user_guide
	PYTHONPATH=packages/api uv run --extra docs python scripts/user_guide_check.py

# Push the built site to the gh-pages branch, which GitHub Pages serves.
publish_user_guide: check_user_guide
	uv run --extra docs ghp-import --no-jekyll --push --message "Publish user guide" build/user-guide
