"""W3 scope separation for history, reports, CSV export, profile sessions and shared runner."""
from __future__ import annotations

import asyncio
import csv
import json
import logging
import os
import tempfile
import unittest
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

import pandas as pd

from core.analyzer import PriceAnalyzer, flat_quote_scope_fields
from core.config_manager import ConfigManager
from core.data_storage import PriceRepository, PriceSnapshot
from domain.models import RouteQuery
from services.app_service import FlightPriceApplication
from services.browser_profile_service import BrowserProfileService
from services.query_service import QueryService
from services.report_service import ReportService


def make_test_config(
    tmp_dir: Path,
    *,
    browser_backend: str = "chrome",
    browser_fallbacks: list[str] | None = None,
    headless: bool = True,
) -> ConfigManager:
    runtime_dir = tmp_dir / "runtime"
    payload = {
        "storage": {
            "runtime_dir": str(runtime_dir),
            "output_dir": str(tmp_dir / "output"),
            "database_path": str(runtime_dir / "prices.db"),
            "encrypted_credentials_path": str(runtime_dir / "credentials.enc.json"),
            "salt_file": str(runtime_dir / "master.salt"),
            "log_file": str(runtime_dir / "app.log"),
        },
        "defaults": {
            "locale": "zh-CN",
            "currency": "CNY",
            "headless": headless,
            "browser_backend": browser_backend,
            "browser_backend_fallbacks": browser_fallbacks if browser_fallbacks is not None else ["playwright"],
        },
        "scheduler": {"timezone": "Asia/Shanghai"},
        "providers": {
            "ctrip": {
                "enabled": True,
                "login_url": "https://example.test/login",
                "search_url_template": "https://example.test/{origin}-{destination}",
                "storage_state_file": str(runtime_dir / "ctrip_state.json"),
            },
            "airchina": {
                "enabled": True,
                "login_url": "https://www.airchina.com.cn/zh-CN",
                "search_url_template": "https://www.airchina.com.cn/flight/oneway/{origin}-{destination}",
                "storage_state_file": str(runtime_dir / "airchina_state.json"),
            },
        },
        "routes": [],
    }
    config_path = tmp_dir / "config.json"
    config_path.write_text(json.dumps(payload), encoding="utf-8")
    return ConfigManager(config_path=config_path, env_path=tmp_dir / "missing.env")


def scope_raw(
    tax_included: bool | None,
    *,
    price_basis: str = "per_person",
    price_kind: str | None = None,
    currency: str = "CNY",
) -> dict[str, Any]:
    terms: dict[str, Any] = {
        "currency": currency,
        "price_basis": price_basis,
        "tax_included": tax_included,
    }
    if price_kind is not None:
        terms["price_kind"] = price_kind
    raw: dict[str, Any] = {"quote_terms": terms}
    if price_kind is not None:
        raw["price_kind"] = price_kind
    return raw


def make_ac_snapshot(
    route: RouteQuery,
    *,
    price: float,
    departure_date: str | None = None,
    observed_at: str = "2099-01-01T08:00:00Z",
    currency: str = "CNY",
    raw_payload: Any = None,
    provider: str = "airchina",
) -> PriceSnapshot:
    return PriceSnapshot(
        provider=provider,
        route_key=route.route_key,
        origin=route.origin,
        destination=route.destination,
        departure_date=departure_date or route.departure_date,
        return_date=None,
        cabin=route.cabin,
        passengers=route.passengers,
        currency=currency,
        price=price,
        observed_at=observed_at,
        scraped_at=observed_at,
        notes=[],
        raw_payload=scope_raw(False, price_kind="starting_fare") if raw_payload is None else raw_payload,
    )


class _StaticHistoryRepository:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def fetch_route_price_history(
        self,
        route_key: str,
        *,
        provider: str | None = None,
        legacy_route_key: str | None = None,
        limit: int = 60,
    ) -> list[dict[str, Any]]:
        return list(self._rows)


def _row_from_snapshot(snapshot: PriceSnapshot, *, raw_as_json: bool = False) -> dict[str, Any]:
    raw = snapshot.raw_payload
    return {
        "id": None,
        "provider": snapshot.provider,
        "route_key": snapshot.route_key,
        "departure_date": snapshot.departure_date,
        "currency": snapshot.currency,
        "price": snapshot.price,
        "observed_at": snapshot.observed_at,
        "browser_backend": "chrome",
        "raw_payload": json.dumps(raw, ensure_ascii=False) if raw_as_json else raw,
    }


class RoutePriceHistoryScopeTests(unittest.TestCase):
    def _app_with_history(
        self,
        tmp_dir: Path,
        route: RouteQuery | None,
        snapshots: list[PriceSnapshot],
        *,
        raw_as_json: bool = False,
    ) -> FlightPriceApplication:
        config = make_test_config(tmp_dir).load()
        if route is not None:
            config = replace(config, routes=[route])
        app = FlightPriceApplication.__new__(FlightPriceApplication)
        app.config = config
        rows = [_row_from_snapshot(item, raw_as_json=raw_as_json) for item in snapshots]
        app.repository = _StaticHistoryRepository(rows)
        return app

    def test_mixed_scopes_and_currency_only_count_baseline_scope_with_all_points_kept(self) -> None:
        future_date = (date.today() + timedelta(days=20)).isoformat()
        route = RouteQuery("PEK", "SHA", future_date, providers=["airchina"])
        untaxed = scope_raw(False, price_kind="starting_fare")
        taxed = scope_raw(True, price_basis="per_person", price_kind="quote")
        unknown_tax = scope_raw(None, price_basis="unknown")
        snapshots = [
            make_ac_snapshot(route, price=500, observed_at="2099-01-01T08:00:00Z", raw_payload=untaxed),
            make_ac_snapshot(route, price=1200, observed_at="2099-01-02T08:00:00Z", raw_payload=taxed),
            make_ac_snapshot(route, price=520, observed_at="2099-01-03T08:00:00Z", raw_payload=untaxed),
            make_ac_snapshot(route, price=80, observed_at="2099-01-04T08:00:00Z", currency="USD", raw_payload=untaxed),
            make_ac_snapshot(route, price=999, observed_at="2099-01-05T08:00:00Z", raw_payload=unknown_tax),
            make_ac_snapshot(route, price=610, observed_at="2099-01-06T08:00:00Z", raw_payload=untaxed),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            app = self._app_with_history(Path(tmp), route, snapshots, raw_as_json=True)
            history = app.route_price_history(route.route_key, provider="airchina")

        self.assertEqual(len(snapshots), len(history["points"]))
        in_scope_flags = [point["in_scope"] for point in history["points"]]
        self.assertEqual([True, False, True, False, False, True], in_scope_flags)
        self.assertEqual("每成人不含税起价", history["points"][0]["price_scope_label"])
        self.assertEqual("每成人含税价", history["points"][1]["price_scope_label"])
        self.assertEqual("", history["points"][4]["price_scope_label"])
        self.assertEqual(route.departure_date, history["points"][0]["departure_date"])

        stats = history["stats"]
        self.assertEqual(3, stats["count"])
        self.assertEqual(500.0, stats["min_price"])
        self.assertEqual(610.0, stats["max_price"])
        self.assertAlmostEqual(543.33, stats["avg_price"])
        self.assertEqual(610.0, stats["latest_price"])
        self.assertEqual(3, stats["excluded_count"])
        self.assertEqual("每成人不含税起价", stats["scope_label"])
        self.assertEqual("CNY", stats["currency"])
        self.assertEqual("CNY", history["currency"])
        self.assertTrue(stats["mixed_currencies"])

    def test_changed_departure_date_excludes_old_date_snapshots_from_stats(self) -> None:
        new_date = (date.today() + timedelta(days=20)).isoformat()
        old_date = (date.today() + timedelta(days=5)).isoformat()
        route = RouteQuery("PEK", "SHA", new_date, providers=["airchina"])
        untaxed = scope_raw(False, price_kind="starting_fare")
        snapshots = [
            make_ac_snapshot(route, price=300, departure_date=old_date, observed_at="2099-01-01T08:00:00Z", raw_payload=untaxed),
            make_ac_snapshot(route, price=350, departure_date=old_date, observed_at="2099-01-02T08:00:00Z", raw_payload=untaxed),
            make_ac_snapshot(route, price=800, departure_date=new_date, observed_at="2099-01-03T08:00:00Z", raw_payload=untaxed),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            app = self._app_with_history(Path(tmp), route, snapshots)
            history = app.route_price_history(route.route_key, provider="airchina")

        self.assertEqual(3, len(history["points"]))
        self.assertEqual([False, False, True], [p["in_scope"] for p in history["points"]])
        self.assertEqual(old_date, history["points"][0]["departure_date"])
        stats = history["stats"]
        self.assertEqual(1, stats["count"])
        self.assertEqual(800.0, stats["min_price"])
        self.assertEqual(800.0, stats["max_price"])
        self.assertEqual(800.0, stats["avg_price"])
        self.assertEqual(2, stats["excluded_count"])

    def test_missing_current_route_does_not_force_departure_date_filter_and_tax_none_distinct(self) -> None:
        day20 = (date.today() + timedelta(days=20)).isoformat()
        day30 = (date.today() + timedelta(days=30)).isoformat()
        untaxed = scope_raw(False, price_kind="starting_fare")
        snapshots = [
            make_ac_snapshot(RouteQuery("PEK", "SHA", day20, providers=["airchina"]), price=400,
                             departure_date=day20, observed_at="2099-01-01T08:00:00Z", raw_payload=untaxed),
            make_ac_snapshot(RouteQuery("PEK", "SHA", day30, providers=["airchina"]), price=450,
                             departure_date=day30, observed_at="2099-01-02T08:00:00Z", raw_payload=untaxed),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            app = self._app_with_history(Path(tmp), None, snapshots)
            history = app.route_price_history(snapshots[0].route_key, provider="airchina")

        self.assertEqual([True, True], [p["in_scope"] for p in history["points"]])
        self.assertEqual(2, history["stats"]["count"])
        self.assertEqual(0, history["stats"]["excluded_count"])
        self.assertEqual(400.0, history["stats"]["min_price"])

    def test_legacy_route_key_lookup_finds_current_route_departure_date(self) -> None:
        new_date = (date.today() + timedelta(days=20)).isoformat()
        old_date = (date.today() + timedelta(days=6)).isoformat()
        route = RouteQuery("PEK", "SHA", new_date, providers=["airchina"], preferred_airlines=["CA"])
        self.assertNotEqual(route.route_key, route.legacy_route_key)
        untaxed = scope_raw(False, price_kind="starting_fare")
        snapshots = [
            make_ac_snapshot(route, price=200, departure_date=old_date, observed_at="2099-01-01T08:00:00Z", raw_payload=untaxed),
            make_ac_snapshot(route, price=650, departure_date=new_date, observed_at="2099-01-02T08:00:00Z", raw_payload=untaxed),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            app = self._app_with_history(Path(tmp), route, snapshots)
            history = app.route_price_history(route.legacy_route_key, provider="airchina")

        self.assertEqual([False, True], [p["in_scope"] for p in history["points"]])
        self.assertEqual(1, history["stats"]["count"])
        self.assertEqual(650.0, history["stats"]["min_price"])


class ReportAndCsvScopeTests(unittest.TestCase):
    def test_analyzer_summarize_groups_by_price_scope_only_when_column_present(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            analyzer = PriceAnalyzer(Path(tmp))
            base = [
                {"provider": "airchina", "route_key": "R", "currency": "CNY", "price": 500,
                 "observed_at": "2099-01-01T08:00:00Z"},
                {"provider": "airchina", "route_key": "R", "currency": "CNY", "price": 1300,
                 "observed_at": "2099-01-02T08:00:00Z"},
            ]
            legacy_summary = analyzer.summarize(pd.DataFrame(base))
            self.assertEqual(1, len(legacy_summary))
            self.assertEqual(500.0, legacy_summary.iloc[0]["min_price"])
            self.assertEqual(900.0, legacy_summary.iloc[0]["avg_price"])

            scoped = pd.DataFrame([
                {**base[0], "price_scope_label": "每成人不含税起价"},
                {**base[1], "price_scope_label": "每成人含税价"},
            ])
            summary = analyzer.summarize(scoped)
            self.assertEqual(2, len(summary))
            self.assertIn("price_scope_label", summary.columns)
            untaxed = summary[summary["price_scope_label"] == "每成人不含税起价"].iloc[0]
            taxed = summary[summary["price_scope_label"] == "每成人含税价"].iloc[0]
            self.assertEqual(500.0, untaxed["min_price"])
            self.assertEqual(500.0, untaxed["avg_price"])
            self.assertEqual(1300.0, taxed["min_price"])
            self.assertEqual(1300.0, taxed["avg_price"])

    def test_report_service_passes_flat_scope_without_raw_payload_and_markdown_separates_scopes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            config = make_test_config(tmp_path).load()
            repo = PriceRepository(config.database_path)
            repo.initialize()
            future_date = (date.today() + timedelta(days=20)).isoformat()
            route = RouteQuery("PEK", "SHA", future_date, providers=["airchina"])
            other_route = RouteQuery("SHA", "PEK", future_date, providers=["airchina"])

            untaxed = scope_raw(False, price_kind="starting_fare")
            taxed = scope_raw(True, price_basis="per_person", price_kind="quote")
            for snap in (
                make_ac_snapshot(route, price=500, observed_at="2099-01-01T08:00:00Z", raw_payload=untaxed),
                make_ac_snapshot(route, price=700, observed_at="2099-01-02T08:00:00Z", raw_payload=untaxed),
                make_ac_snapshot(route, price=1200, observed_at="2099-01-03T08:00:00Z", raw_payload=taxed),
                make_ac_snapshot(other_route, price=50, observed_at="2099-01-04T08:00:00Z", raw_payload=taxed),
            ):
                repo.insert_snapshot(snap)

            report_service = ReportService(config=config, repository=repo)
            with patch.object(repo, "fetch_snapshots", wraps=repo.fetch_snapshots) as spy:
                paths = report_service.report(route_key=route.route_key, provider="airchina")
            self.assertEqual(True, spy.call_args.kwargs["include_raw_payload"])

            markdown = Path(paths["markdown_path"]).read_text(encoding="utf-8")
            self.assertIn("## Summary", markdown)
            self.assertIn("## Lowest Price By Provider", markdown)
            self.assertIn("每成人不含税起价", markdown)
            self.assertIn("每成人含税价", markdown)
            self.assertIn("不同价格口径（含税/不含税起价）分开统计，不跨口径比较最低价", markdown)
            self.assertNotIn(other_route.route_key, markdown)

            summary_section = markdown.split("## Summary", 1)[1].split("## Lowest Price By Provider", 1)[0]
            summary_rows = self._parse_markdown_rows(summary_section)
            by_scope = {row["price_scope_label"]: row for row in summary_rows if row.get("provider") == "airchina"}
            self.assertEqual({"每成人不含税起价", "每成人含税价"}, set(by_scope))
            untaxed_summary = by_scope["每成人不含税起价"]
            self.assertEqual(500.0, float(untaxed_summary["min_price"]))
            self.assertEqual(700.0, float(untaxed_summary["max_price"]))
            self.assertEqual(600.0, float(untaxed_summary["avg_price"]))
            self.assertEqual(2, int(float(untaxed_summary["sample_count"])))
            taxed_summary = by_scope["每成人含税价"]
            self.assertEqual(1200.0, float(taxed_summary["min_price"]))
            self.assertEqual(1200.0, float(taxed_summary["avg_price"]))

            lowest_section = markdown.split("## Lowest Price By Provider", 1)[1]
            lowest_rows = [row for row in self._parse_markdown_rows(lowest_section) if row.get("provider") == "airchina"]
            self.assertEqual(2, len(lowest_rows))
            lowest_by_scope = {row["price_scope_label"]: float(row["price"]) for row in lowest_rows}
            self.assertEqual({"每成人不含税起价": 500.0, "每成人含税价": 1200.0}, lowest_by_scope)

            with open(paths["csv_path"], encoding="utf-8-sig", newline="") as fh:
                reader = csv.DictReader(fh)
                fieldnames = list(reader.fieldnames or [])
                csv_rows = list(reader)
            for col in ("price_kind", "tax_included", "price_basis", "price_scope_label"):
                self.assertIn(col, fieldnames)
            self.assertNotIn("raw_payload", fieldnames)
            self.assertEqual(3, len(csv_rows))
            for row in csv_rows:
                self.assertTrue(row["price_scope_label"])
            untaxed_csv = [r for r in csv_rows if r["price_scope_label"] == "每成人不含税起价"]
            self.assertTrue(untaxed_csv)
            self.assertTrue(all(r["tax_included"] == "false" and r["price_kind"] == "starting_fare" for r in untaxed_csv))

    @staticmethod
    def _parse_markdown_rows(section: str) -> list[dict[str, str]]:
        lines = [line for line in section.splitlines() if line.startswith("|")]
        if len(lines) < 3:
            return []
        headers = [cell.strip() for cell in lines[0].strip().strip("|").split("|")]
        rows: list[dict[str, str]] = []
        for line in lines[2:]:
            cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
            if len(cells) > len(headers) and "route_key" in headers:
                idx = headers.index("route_key")
                tail_count = len(headers) - idx - 1
                joined = "|".join(part.strip() for part in cells[idx:len(cells) - tail_count])
                cells = [*cells[:idx], joined, *cells[len(cells) - tail_count:]]
            if len(cells) == len(headers):
                rows.append(dict(zip(headers, cells)))
        return rows

    def test_repository_export_csv_flat_scope_columns_and_atomic_replace(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            config = make_test_config(tmp_path).load()
            repo = PriceRepository(config.database_path)
            repo.initialize()
            future_date = (date.today() + timedelta(days=20)).isoformat()
            route = RouteQuery("PEK", "SHA", future_date, providers=["airchina"])

            repo.insert_snapshot(make_ac_snapshot(
                route, price=500, observed_at="2099-01-01T08:00:00Z",
                raw_payload=scope_raw(False, price_kind="starting_fare"),
            ))
            repo.insert_snapshot(make_ac_snapshot(
                route, price=1300, observed_at="2099-01-02T08:00:00Z",
                raw_payload=scope_raw(True, price_basis="per_person"),
            ))
            repo.insert_snapshot(make_ac_snapshot(
                route, price=480, observed_at="2099-01-03T08:00:00Z",
                raw_payload={"best_offer": {"price": 480}},
            ))

            out_dir = tmp_path / "exports"
            out_dir.mkdir()
            target = out_dir / "prices.csv"
            target.write_text("stale-content", encoding="utf-8")
            first_ino = target.stat().st_ino

            result = repo.export_csv(target)
            self.assertEqual(target, result)
            if os.name != "nt":
                self.assertNotEqual(first_ino, target.stat().st_ino)
                self.assertEqual(0o600, target.stat().st_mode & 0o777)
            self.assertEqual(["prices.csv"], sorted(p.name for p in out_dir.iterdir()))

            with open(target, encoding="utf-8-sig", newline="") as fh:
                reader = csv.DictReader(fh)
                fieldnames = list(reader.fieldnames or [])
                rows = list(reader)
            for original in (
                "id", "provider", "route_key", "origin", "destination", "departure_date", "return_date",
                "cabin", "passengers", "currency", "price", "observed_at", "scraped_at", "notes",
                "parser", "parser_confidence", "detail_quality", "detail_source", "browser_backend", "raw_payload",
            ):
                self.assertIn(original, fieldnames)
            for extra in ("price_kind", "tax_included", "price_basis", "price_scope_label"):
                self.assertIn(extra, fieldnames)

            self.assertEqual("false", rows[0]["tax_included"])
            self.assertEqual("starting_fare", rows[0]["price_kind"])
            self.assertEqual("每成人不含税起价", rows[0]["price_scope_label"])
            self.assertEqual("per_person", rows[0]["price_basis"])
            self.assertEqual("true", rows[1]["tax_included"])
            self.assertEqual("每成人含税价", rows[1]["price_scope_label"])
            self.assertEqual("", rows[2]["tax_included"])
            self.assertEqual("", rows[2]["price_scope_label"])

            # Explicit snapshots with raw_payload passed as JSON string.
            json_rows = [
                {
                    "id": 99, "provider": "airchina", "route_key": "R", "price": 321,
                    "currency": "CNY", "observed_at": "2099-01-04T08:00:00Z",
                    "quote_terms": {"tax_included": False},
                    "raw_payload": json.dumps(scope_raw(False, price_kind="starting_fare"), ensure_ascii=False),
                }
            ]
            json_target = out_dir / "json_rows.csv"
            repo.export_csv(json_target, snapshots=json_rows)
            with open(json_target, encoding="utf-8-sig", newline="") as fh:
                json_out = next(csv.DictReader(fh))
            self.assertEqual("false", json_out["tax_included"])
            self.assertEqual("starting_fare", json_out["price_kind"])
            self.assertEqual("每成人不含税起价", json_out["price_scope_label"])

            # Failure during os.replace leaves original file intact and removes temp file.
            keep_target = out_dir / "keep.csv"
            keep_target.write_text("ORIGINAL", encoding="utf-8")
            before_names = sorted(p.name for p in out_dir.iterdir())
            with patch("core.repositories.snapshots.os.replace", side_effect=OSError("simulated replace failure")):
                with self.assertRaises(OSError):
                    repo.export_csv(keep_target)
            self.assertEqual("ORIGINAL", keep_target.read_text(encoding="utf-8"))
            self.assertEqual(before_names, sorted(p.name for p in out_dir.iterdir()))

            flat_unknown = flat_quote_scope_fields({"raw_payload": "not-json", "provider": "airchina"})
            self.assertEqual("", flat_unknown["tax_included"])
            self.assertEqual("", flat_unknown["price_scope_label"])


class SharedRunnerInjectionTests(unittest.TestCase):
    def _construct_app_isolated(self, manager: ConfigManager) -> FlightPriceApplication:
        root_logger = logging.getLogger()
        before = list(root_logger.handlers)
        try:
            return FlightPriceApplication(manager)
        finally:
            for handler in list(root_logger.handlers):
                if handler not in before:
                    root_logger.removeHandler(handler)
                    try:
                        handler.close()
                    except Exception:
                        pass

    def test_shared_session_runner_injected_once_via_setter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            manager = make_test_config(tmp_path)
            calls: list[tuple[Any, Any]] = []

            def fake_setter(self: QueryService, runner: Any) -> None:
                calls.append((self, runner))

            with patch.object(QueryService, "set_airchina_shared_session_runner", fake_setter, create=True):
                app = self._construct_app_isolated(manager)

            self.assertEqual(1, len(calls))
            self.assertIs(app.query_service, calls[0][0])
            self.assertIs(app.experimental_queries._session_runner, calls[0][1])
            self.assertIs(app.experimental_queries.experimental_sessions.session_runner, calls[0][1])
            self.assertFalse(app.experimental_queries._session_runner._closed)

    def test_real_w1_setter_receives_experimental_runner_when_available(self) -> None:
        if not hasattr(QueryService, "set_airchina_shared_session_runner"):
            self.skipTest("W1 setter not present yet")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            manager = make_test_config(tmp_path)
            app = self._construct_app_isolated(manager)
            try:
                shared = app.experimental_queries._session_runner
                self.assertIs(shared, getattr(app.query_service, "_airchina_shared_session_runner", None))
                self.assertFalse(shared._closed)
            finally:
                app.experimental_queries.close()

    def test_missing_setter_is_defensive_noop_and_runner_stays_open(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            manager = make_test_config(tmp_path)
            if hasattr(QueryService, "set_airchina_shared_session_runner"):
                with patch.object(QueryService, "set_airchina_shared_session_runner", None):
                    app = self._construct_app_isolated(manager)
            else:
                app = self._construct_app_isolated(manager)
            self.assertFalse(app.experimental_queries._session_runner._closed)


class _FakeSessionManager:
    def __init__(self, base_name: str = "airchina-v2", health: dict[str, Any] | None = None) -> None:
        self.base_name = base_name
        self.health = {
            "backend": "chrome",
            "provider": "airchina",
            "profile_name": base_name,
            "profile_path": f"/tmp/{base_name}",
            "selected_profile_name": base_name,
            "selected_profile_path": f"/tmp/{base_name}",
            "forced_profile": None,
            "exists": True,
            "selected_exists": True,
            "selected_ok": True,
            "selected_reason": "",
            "locked": False,
            "any_locked": False,
        }
        if health:
            self.health.update(health)
        self.selected_name = base_name
        self.known_profiles: Any = [
            base_name,
            f"{base_name}-recovery",
            f"{base_name}-recovery-2",
            f"{base_name}-recovery-3",
        ]
        self.set_preference_calls: list[dict[str, Any]] = []

    def backend_names_for_provider(self, provider: Any) -> list[str]:
        return ["chrome"]

    def chrome_profile_health(self, provider: Any, backend: str) -> dict[str, Any]:
        return dict(self.health)

    def profile_name_for_backend(self, provider: Any, backend: str) -> str:
        return self.base_name

    def selected_chrome_profile_name(self, provider: Any, backend: str) -> str:
        return self.selected_name

    def set_chrome_profile_preference(self, provider_name: str, *, forced_profile: str | None, **kwargs: Any) -> dict[str, Any]:
        self.set_preference_calls.append({"provider_name": provider_name, "forced_profile": forced_profile})
        self.health["forced_profile"] = forced_profile
        return {}

    def persistent_profile_path_for_backend(self, provider: Any, backend: str, name: str) -> Path:
        return Path(f"/tmp/{name}")

    def chrome_profile_is_locked(self, path: Path) -> bool:
        return False


class BrowserProfileSessionKindTests(unittest.TestCase):
    def _service(
        self,
        config: Any,
        *,
        session_provider: Any = None,
        activity_provider: Any = None,
        snapshots: list[dict[str, Any]] | None = None,
    ) -> BrowserProfileService:
        repo = SimpleNamespace(
            fetch_tail_discovery_attempts=Mock(return_value=[]),
            fetch_recent_snapshots_per_route=Mock(return_value=snapshots or []),
            fetch_snapshots=Mock(return_value=snapshots or []),
            fetch_tail_discovery_jobs=Mock(return_value=[]),
        )
        return BrowserProfileService(
            config=config,
            repository=repo,
            session_activity_provider=session_provider,
            profile_activity_provider=activity_provider,
        )

    def test_session_kind_branches_labels_and_hint_suppression(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = make_test_config(Path(tmp)).load()
            cases = [
                ("formal_query", True, "国航自动查询窗口（查询中请勿关闭）", False),
                ("monitor_verify", True, "国航验证恢复窗口（请完成验证后回页面点击继续）", False),
                ("experiment", True, "国航实验会话窗口", False),
                ("manual_profile", True, None, True),
            ]
            for expected_kind, locked, expected_label, expect_login_hint in cases:
                with self.subTest(kind=expected_kind):
                    fake_manager = _FakeSessionManager(health={"locked": locked, "any_locked": locked})
                    service = self._service(
                        config,
                        session_provider=lambda provider, kind=expected_kind: {"active_session_kind": kind},
                    )
                    with patch("browser.browser_session_manager.BrowserSessionManager", return_value=fake_manager):
                        item = next(p for p in service.browser_profiles()["providers"] if p["provider"] == "airchina")
                        hints = service.browser_session_hints()
                    self.assertEqual(expected_kind, item["active_session_kind"])
                    if expected_label is not None:
                        self.assertEqual(expected_label, item["window_owner_label"])
                    else:
                        self.assertTrue(item["window_owner_label"])
                    airchina_hints = [h for h in hints if h["provider"] == "airchina"]
                    self.assertEqual(expect_login_hint, bool(airchina_hints))

            fake_manager = _FakeSessionManager(health={"locked": False, "any_locked": False})
            service = self._service(config, session_provider=lambda provider: {"active_session_kind": "none"})
            with patch("browser.browser_session_manager.BrowserSessionManager", return_value=fake_manager):
                item = next(p for p in service.browser_profiles()["providers"] if p["provider"] == "airchina")
            self.assertEqual("none", item["active_session_kind"])
            self.assertEqual("", item["window_owner_label"])

            # No callback injected: locked -> manual_profile, unlocked -> none.
            no_cb_service = self._service(config)
            with patch("browser.browser_session_manager.BrowserSessionManager", return_value=_FakeSessionManager(health={"locked": True, "any_locked": True})):
                item_locked = next(p for p in no_cb_service.browser_profiles()["providers"] if p["provider"] == "airchina")
            self.assertEqual("manual_profile", item_locked["active_session_kind"])
            with patch("browser.browser_session_manager.BrowserSessionManager", return_value=_FakeSessionManager(health={"locked": False, "any_locked": False})):
                item_unlocked = next(p for p in no_cb_service.browser_profiles()["providers"] if p["provider"] == "airchina")
            self.assertEqual("none", item_unlocked["active_session_kind"])
            self.assertEqual("", item_unlocked["window_owner_label"])

    def test_app_session_activity_callback_priority_and_non_blocking_reads(self) -> None:
        app = FlightPriceApplication.__new__(FlightPriceApplication)
        app.coordinator = SimpleNamespace(active_owner=lambda: None)
        monitor_state = {"state": "closed", "message": "", "active": False}
        qs = SimpleNamespace(
            airchina_monitor_session_status=Mock(side_effect=lambda: dict(monitor_state)),
            last_run_summary={"running": False},
        )
        exp_sessions = SimpleNamespace(_control=None, _thread=None, _state={"state": "closed"})
        eq = SimpleNamespace(
            _control=None,
            _thread=None,
            experimental_sessions=exp_sessions,
            has_active_browser_session=Mock(side_effect=AssertionError("must not block on pool snapshot")),
        )
        app.query_service = qs
        app.experimental_queries = eq
        app.run_summary = SimpleNamespace(get=lambda: {"running": False})

        # 1. formal running via monitor active/running
        monitor_state.update({"state": "running", "active": True})
        eq._control = ("exp",)  # formal still wins while experiment control present
        result = app._session_activity_for_provider("airchina")
        self.assertEqual("formal_query", result["active_session_kind"])

        # 2. formal running via lease owner + summary current_target provider
        monitor_state.update({"state": "closed", "active": False})
        eq._control = None
        app.coordinator = SimpleNamespace(active_owner=lambda: "route_query")
        app.run_summary = SimpleNamespace(get=lambda: {"running": True, "current_target": {"provider": "airchina"}})
        self.assertEqual("formal_query", app._session_activity_for_provider("airchina")["active_session_kind"])

        # 3. monitor verify states when not actively running
        app.coordinator = SimpleNamespace(active_owner=lambda: None)
        app.run_summary = SimpleNamespace(get=lambda: {"running": False})
        for state in ("preparing", "waiting_user", "ready"):
            monitor_state.update({"state": state, "active": False})
            self.assertEqual("monitor_verify", app._session_activity_for_provider("airchina")["active_session_kind"])

        # 4. experiment window retained via manual session state or job thread
        monitor_state.update({"state": "closed", "active": False})
        exp_sessions._state = {"state": "ready", "retention_reason": "manual_session_prepared"}
        self.assertEqual("experiment", app._session_activity_for_provider("airchina")["active_session_kind"])
        exp_sessions._state = {"state": "closed"}
        eq._control = ("job-id", object(), object())
        self.assertEqual("experiment", app._session_activity_for_provider("airchina")["active_session_kind"])
        eq._control = None

        # 5. no session -> empty kind hint lets profile fall back to manual_profile / none
        self.assertEqual({}, app._session_activity_for_provider("airchina"))
        self.assertEqual({}, app._session_activity_for_provider("ctrip"))
        eq.has_active_browser_session.assert_not_called()

    def test_profile_activity_merges_price_snapshots_and_airchina_error_timestamps(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            manager = make_test_config(tmp_path)
            root_logger = logging.getLogger()
            before = list(root_logger.handlers)
            try:
                app = FlightPriceApplication(manager)
            finally:
                for handler in list(root_logger.handlers):
                    if handler not in before:
                        root_logger.removeHandler(handler)
                        handler.close()
            try:
                future_date = (date.today() + timedelta(days=20)).isoformat()
                route = RouteQuery("PEK", "SHA", future_date, providers=["airchina"])
                app.config = replace(app.config, routes=[route])
                snapshot_time = "2099-03-01T10:00:00Z"
                error_time = "2099-03-02T11:00:00Z"
                app.repository.insert_snapshot(make_ac_snapshot(route, price=520, observed_at=snapshot_time))

                summary = app.run_summary.get()
                summary["route_error_details"] = {
                    "airchina::" + route.route_key: {
                        "message": "国航安全验证未通过", "error_kind": "verify",
                        "recovery_mode": "verify_in_session", "retry_after_seconds": 0,
                        "observed_at": error_time,
                    },
                    "ctrip::" + route.route_key: {
                        "message": "携程失败", "observed_at": "2099-03-05T11:00:00Z",
                    },
                }
                app.run_summary.set(summary)

                fake_manager = _FakeSessionManager(health={"locked": True, "any_locked": True})
                with (
                    patch("browser.browser_session_manager.BrowserSessionManager", return_value=fake_manager),
                    patch.object(
                        app.query_service,
                        "airchina_monitor_session_status",
                        return_value={"state": "running", "active": True, "message": "国航查询中"},
                        create=True,
                    ),
                ):
                    profiles = app.browser_profiles()

                ac_item = next(p for p in profiles["providers"] if p["provider"] == "airchina")
                self.assertEqual("formal_query", ac_item["active_session_kind"])
                self.assertEqual("国航自动查询窗口（查询中请勿关闭）", ac_item["window_owner_label"])
                activity = ac_item["activity"]
                self.assertEqual(snapshot_time, activity["last_price_observed_at"])
                self.assertEqual(snapshot_time, activity["last_success_at"])
                self.assertEqual(error_time, activity["last_failure_at"])
                self.assertEqual("国航安全验证未通过", activity["last_failure_reason"])
                self.assertIn("recent_attempts", activity)
                self.assertIn("last_verification_at", activity)
            finally:
                app.experimental_queries.close()


class ProfileNameResolutionTests(unittest.TestCase):
    def test_resolve_profile_name_specific_known_and_fallback_selected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = make_test_config(Path(tmp)).load()
            provider = config.providers["airchina"]
            service = BrowserProfileService(config=config, repository=SimpleNamespace())
            base_name = "airchina-v2"
            for known in (
                [base_name, f"{base_name}-recovery", f"{base_name}-recovery-2"],
                [base_name, "recovery-2"],
                lambda *args: [{"name": f"{base_name}-recovery-2"}],
            ):
                manager = _FakeSessionManager(base_name=base_name)
                manager.selected_name = f"{base_name}-recovery-3"
                manager.known_profiles = known
                with self.subTest(known=known):
                    self.assertEqual(f"{base_name}-recovery-2", service._resolve_profile_name(manager, provider, "recovery-2"))
                    self.assertEqual(f"{base_name}-recovery-2", service._resolve_profile_name(manager, provider, f"{base_name}-recovery-2"))
                    self.assertEqual(base_name, service._resolve_profile_name(manager, provider, "primary"))
                    self.assertEqual(f"{base_name}-recovery", service._resolve_profile_name(manager, provider, "recovery"))
                    self.assertEqual(f"{base_name}-recovery-3", service._resolve_profile_name(manager, provider, "selected"))
                    self.assertEqual(f"{base_name}-recovery-3", service._resolve_profile_name(manager, provider, "unknown-profile"))
                    self.assertEqual(f"{base_name}-recovery-3", service._resolve_profile_name(manager, provider, None))

    def test_switch_browser_profile_supports_specific_profile_and_preserves_aliases(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = make_test_config(Path(tmp)).load()
            service = BrowserProfileService(config=config, repository=SimpleNamespace(
                fetch_tail_discovery_attempts=Mock(return_value=[]),
                fetch_snapshots=Mock(return_value=[]),
            ))
            fake_manager = _FakeSessionManager(base_name="airchina-v2")
            with patch("browser.browser_session_manager.BrowserSessionManager", return_value=fake_manager):
                service.switch_browser_profile("airchina", profile="recovery-2")
                self.assertEqual("airchina-v2-recovery-2", fake_manager.set_preference_calls[-1]["forced_profile"])

                service.switch_browser_profile("airchina", profile="airchina-v2")
                self.assertEqual("airchina-v2", fake_manager.set_preference_calls[-1]["forced_profile"])

                service.switch_browser_profile("airchina", profile="recovery")
                self.assertEqual("recovery", fake_manager.set_preference_calls[-1]["forced_profile"])

                service.switch_browser_profile("airchina", profile="primary")
                self.assertIsNone(fake_manager.set_preference_calls[-1]["forced_profile"])

                service.switch_browser_profile("airchina", profile="bogus-name")
                self.assertIsNone(fake_manager.set_preference_calls[-1]["forced_profile"])


class AirChinaBrowserConfigTests(unittest.TestCase):
    def test_inspect_and_bootstrap_force_chrome_headless_false_no_fallback_only_for_airchina(self) -> None:
        captured: list[dict[str, Any]] = []

        class FakeAutomation:
            def __init__(self, config: Any, credentials: dict[str, Any], backend_override: str | None = None) -> None:
                self.config = config
                self.credentials = credentials
                self.backend_override = backend_override

            async def __aenter__(self) -> "FakeAutomation":
                return self

            async def __aexit__(self, *exc: Any) -> None:
                return None

            async def bootstrap_session(self, provider: str, manual: bool = False) -> Any:
                captured.append({
                    "kind": "bootstrap", "provider": provider, "config": self.config,
                    "backend_override": self.backend_override, "manual": manual,
                })
                return SimpleNamespace(provider=provider, browser_backend="chrome", kind="k", path=Path("/tmp/a"))

            async def inspect_query_page(self, provider: str, route: Any, pause: bool = True) -> Path:
                captured.append({
                    "kind": "inspect", "provider": provider, "config": self.config,
                    "backend_override": self.backend_override, "pause": pause,
                })
                return Path("/tmp/report.json")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            base_config = make_test_config(
                tmp_path, browser_backend="playwright", browser_fallbacks=["chrome"], headless=True,
            ).load()
            future_date = (date.today() + timedelta(days=20)).isoformat()
            route = RouteQuery("PEK", "SHA", future_date, providers=["airchina"])
            config = replace(base_config, routes=[route])
            app = FlightPriceApplication.__new__(FlightPriceApplication)
            app.config = config
            app.config_manager = SimpleNamespace(load_credentials=Mock(return_value={"user": "pw"}))

            with patch("browser.browser_automation.BrowserAutomation", FakeAutomation):
                asyncio.run(app.bootstrap_session("airchina", manual=True, backend_override="playwright"))
                asyncio.run(app.inspect_page("airchina", route_index=0, pause=False, backend_override="playwright"))
                asyncio.run(app.bootstrap_session("ctrip", manual=True, backend_override="chrome"))
                asyncio.run(app.inspect_page("ctrip", route_index=0, pause=True, backend_override="chrome"))

            ac_calls = [c for c in captured if c["provider"] == "airchina"]
            self.assertEqual(2, len(ac_calls))
            for call in ac_calls:
                self.assertEqual("chrome", call["config"].browser_backend)
                self.assertFalse(call["config"].headless)
                self.assertEqual([], call["config"].browser_backend_fallbacks)
                self.assertEqual("chrome", call["backend_override"])

            ctrip_calls = [c for c in captured if c["provider"] == "ctrip"]
            self.assertEqual(2, len(ctrip_calls))
            for call in ctrip_calls:
                self.assertIs(config, call["config"])
                self.assertEqual("chrome", call["backend_override"])
            self.assertEqual("playwright", app.config.browser_backend)
            self.assertTrue(app.config.headless)


if __name__ == "__main__":
    unittest.main()
