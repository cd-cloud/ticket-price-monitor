# Flight Price Tracker Architecture

This project is a local-only flight price tracker. It stores credentials, browser sessions,
query results, reports, and schedule state on the user's machine.

## Current Modules

- `main.py`: command-line entry point for credentials, session bootstrap, manual query runs,
  reports, recurring scheduler, and the local Web UI.
- `domain/`: pure domain layer with zero upper-layer dependencies (`models.py` for route/config
  dataclasses, `providers.py` and `backends.py` for capability metadata, `quotes.py` for fare terms
  and itinerary identity, `snapshot_scope.py` for original trip and currency checks,
  `records.py` for tail records, `airlines.py` for airline groups/aliases,
  `sanitization.py` for URL/log redaction, `browser_environment.py` and `fingerprint.py` for
  validated emulation config). Enforced statically by `tests/test_domain_boundaries.py`.
- `core/`: foundational persistence, configuration, and utilities depending only on `domain/` and
  stdlib (`config_manager.py`, `data_storage.py` + `core/repositories/{snapshots,tail,state,helpers}.py`,
  `state_store.py` for SQLite `app_state`, `private_files.py`, `airport_aliases.py`,
  `html_text_cleaner.py`, `local_session_state_store.py`, `analyzer.py`).
- `services/`: application orchestration (`app_service.py`, `execution_coordinator.py` for unified
  `ExecutionLease` admission across queries/tail/experiments/maintenance, `query_service.py` +
  `services/queries/{airchina,cli,common}.py`, `route_service.py`, `route_expander.py`,
  `report_service.py`, `run_summary.py`, `browser_profile_service.py`).
- `web/`: FastAPI routing layer (`web_ui.py` with local Host allowlist + Origin/CSRF checks) and
  dashboard payload builder (`dashboard_builder.py`).
- `scheduling/`: unified recurring execution kernel (`auto_worker.py` handles both 12-hour
  staggered per-route auto-query and fixed-interval/provider-filtered CLI schedules, polls tail
  schedules, and holds the cross-process `runtime/scheduler.lock` lease; `scheduler.py` is a thin
  compatibility facade).
- `browser/`: browser automation coordinator and runtime helpers (`browser_automation.py`,
  `browser_page_operations.py`, `browser_session_manager.py`, `browser_session_policy.py`,
  `browser_environment_audit.py`, `browser_query_result.py`, `browser_retry_policy.py`,
  `browser_use_adapter.py`, `adaptive_selectors.py`, `provider_runtime.py`).
- `tail/`: tail-discovery orchestration, batch/job management, history, validation, and scheduling
  (`tail_discovery_service.py`, `tail_discovery_manager.py`, `tail_jobs.py`,
  `tail_schedule_service.py`, `tail_service.py`, etc.).
- `experiments/`: Air China experimental session/query workflow and vendor source adapter
  (`experimental_query_service.py`, `experimental_session_service.py`,
  `experimental_browser_session.py`, `airchina_probe.py`, `airchina_query_gate.py`,
  `airchina_source_adapter.py`). Formal Air China monitoring reuses the same inspection pipeline
  and coordinates idle resident-session release through explicit service hooks.
- `tools/`: local/internal smoke runners and utility scripts (`local_smoke_test.py`,
  `internal_smoke_test.py`, `replay_tail_history.py`).
- `providers/`: platform subpackages `providers/ctrip/`, `providers/airchina/`, `providers/feizhu/`,
  and `providers/priceline/`, plus shared contracts (`base.py`, `response_capture.py`,
  `human_actions.py`, `tail_registry.py`). Legacy flat module names remain import-compatible aliases.
  - `providers/ctrip/__init__.py`: Ctrip query orchestration (direct result-page flow,
    one-way/round-trip two-step selection, and multi-city flow).
  - `providers/ctrip/page.py`: form filling, city/date selection, outbound flight selection,
    result-page date correction, and cabin-filter attempts.
  - `providers/ctrip/parser.py`, `network_parser.py`, `itinerary.py`, `result.py`: visible/network
    parsing, `priceUnitList` segment-sum validation, and frozen quote assembly.
  - `providers/ctrip/runtime.py`, `browser_operations.py`, `tail_operations.py`, `tail_runner.py`,
    `tail_discovery.py`, `tail_parser.py`, `tail_candidates.py`: Ctrip runtime and tail adapters
    explicitly composed by `BrowserAutomation` and `CtripTailDiscoveryRunner`.
- `backends/base.py`: `BrowserBackend` ABC. Implementations return Playwright-compatible
  `BrowserContext` and `Page` objects.
- `backends/chrome.py`: default backend. It launches the user's installed Chrome with a
  persistent provider-specific profile under `runtime/browser_profiles/chrome/`.
- `backends/playwright.py`: Playwright Chromium fallback backend.
- `backends/rebrowser.py`, `backends/patchright.py`, and `backends/camoufox.py`: optional
  anti-detect backends. They are disabled by default and require
  `FLIGHT_TRACKER_ENABLE_ANTI_DETECT_BACKENDS=1`; disabled backends cannot be selected or instantiated.
- `backends/fallback.py`: `BackendFallbackManager` manages backend startup fallback and
  provider-level backend switching.
- `static/` (`static/package.json` sets `"type": "module"`): native browser ES modules loaded from
  the single `<script type="module" src="/static/app.js">` entry; no global script-order coupling
  or `window.*` state mirrors.
  - `static/airport_data.js` and `static/airport_ui.js`: airport dataset and autocomplete helpers.
  - `static/app/api.js`: shared fetch wrapper, request timeouts, and response error parsing.
  - `static/app/store.js`: explicit dashboard, workspace, browser-profile, and tail state groups.
  - `static/app/common.js`: formatting, escaping, toast, in-app confirmation modal, and shared text helpers.
  - `static/app/route_form.js` and `static/app/dashboard.js`: route editing and ordinary-query dashboard.
  - `static/app/browser_profiles.js`: browser-profile controls and rendering.
  - `static/app/tail_form.js`, `tail_jobs.js`, and `tail_results.js`: tail form, job lifecycle, and quote views.
  - `static/app/workspace.js`: workspace navigation; `static/app.js` binds events and imports
    `static/airchina_experiment.js`. Node tests import isolated ES module graphs via
    `tests/esm_ui_harness.cjs`.
- `static/app.css`, `templates/index.html`: local dashboard styling and module entry.

## Tail-discovery execution

Tail providers enumerate offers; `TailDiscoveryService` filters and validates them before ranking.
`tail_quotes.py` owns itinerary/first-leg identities, quote freshness and comparable baseline rules.
`TailDiscoveryJobManager` provides in-process lifecycle and explicit resume/refresh/explore actions.
Per-destination results, attempts and completion checkpoints commit together through
`PriceRepository.transaction()`. SQLite, not the diagnostic queue JSON, is authoritative for recovery.
Feizhu tail discovery calls the CLI directly and does not start a browser. Rate limits create a
persisted provider cooldown instead of triggering backend hopping.
See [TAIL_DISCOVERY.md](TAIL_DISCOVERY.md) for API, migration, quote semantics and test commands.

## Browser Backend Policy

The default backend is Chrome. Provider execution order is Chrome first, then Playwright
Chromium fallback. If `defaults.browser_backend` is `chrome` and no fallback list is configured,
`config_manager.py` automatically supplies `["playwright"]`.

Chrome runs with a persistent profile per provider. `BrowserSessionManager` checks profile health
before use, including stale singleton locks and corrupted preferences. If a profile looks unsafe,
the Chrome backend can switch to a recovery profile instead of reusing a broken one.

The browser session diagnostics API is:

```text
GET /api/browser-session/diagnostics
```

It returns the effective backend order, Chrome profile path, profile health, and login hints.

## Ctrip Result Policy

New ordinary Ctrip queries (one-way, round-trip and multi-city) require structured itinerary
evidence matching route, dates, cabin, airline and direct/transfer conditions. Price and details are selected
together and retained in `OfferDetails.matched_quote`; outcome assembly never reparses the
mutable response list. Legacy saved `raw_payload` records may still contain:

- `parser`: which parser produced the result.
- `parser_confidence`: `high`, `medium`, or `low`.
- `detail_quality`: `complete`, `partial`, or `price_only`.
- `detail_source`: `network_exact`, `network_low_price_calendar`, `visible_row`, or `price_only`.

Calendar and visible-only prices are no longer accepted as confirmed ordinary quotes.
`ResponseStore` tracks request generations and rejects both late responses and late body parsing
from previous searches. Direct navigation, form submission and cabin-correction navigation reset
the generation. Complete response bodies remain in memory only; persisted diagnostics contain sanitized URLs and bounded structural summaries. Browser, CLI and tail result URLs are normalized again at the persistence boundary so query strings, fragments and token-like path segments cannot enter SQLite or CSV exports. The same sanitizer is applied to dashboard derivatives, in-memory job responses, runtime queues, attempts and legacy rows during repository initialization. Ctrip tail discovery loads results independently of ordinary fare selection and keeps its service-level validation; empty partial searches remain retryable and are not negative cached.
See [CTRIP_QUERY_INTEGRITY.md](CTRIP_QUERY_INTEGRITY.md) for compatibility details and limitations.

## Local Runtime Data

These paths are intentionally local-only and should not be committed:

- `.env`
- `runtime/credentials.enc.json`
- `runtime/*_state.json`
- `runtime/browser_profiles/`
- `runtime/flight_prices.db` (SQLite WAL; includes `app_state` for browser-profile preferences/quarantine state migrated from legacy `profile_state.json` and the last terminal run summary)
- `runtime/scheduler.lock` (cross-process scheduler lease)
- `runtime/flight_tracker.log` (private `0600` rotating log, 5 MB x 2 backups)
- `runtime/inspections/`
- `runtime/internal_smoke_tests/`
- `runtime/tail_diagnostics/`
- `runtime/tail_traces/`
- `output/`
- `vendor/flyclaw/config.local.yaml`

On POSIX, runtime/output directories are hardened to `0700` where possible and sensitive files to `0600`; existing `.env`, provider storage state, encrypted credential and FlyClaw local-config files are migrated when loaded. Ordinary-query full-page captures and Ctrip tail traces require `FLIGHT_TRACKER_CAPTURE_DEBUG_PAGES=true` (explicit inspect/probe commands have separate opt-ins). Route writes use an interprocess lock plus a file fingerprint; a stale writer receives a conflict and must reload instead of replacing another process's routes.

## Git Boundary

This directory is its own Git repository. Local runtime, output, credentials, browser profiles and FlyClaw local configuration must remain outside commits.

## Known Cleanup Priorities

1. Add provider modules for any provider that still relies on generic fallback behavior.
2. Continue splitting large UI/style modules (`static/app/dashboard.js`, `static/app.css`) as features grow.
3. Clean historical encoding artifacts in old config selectors and any remaining old template text.
4. Archive or delete old debug artifacts in `runtime/`, especially `multi_city_probe_*` and large
   live-result JSON files.

## Refactor Rule

Prefer behavior-preserving refactors first. After each move, verify:

- `python -m py_compile ...`
- Web UI responds with HTTP 200
- Dashboard loads
- A Ctrip single-route query still works
- A Ctrip multi-city query saves only reliable multi-city results
