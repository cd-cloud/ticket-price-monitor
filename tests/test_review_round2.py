"""eb33d2d 第二轮独立回归用例。仅在临时目录写入配置和 SQLite，通知用 Mock 截获。
项目根目录运行 python -m pytest -q tests/test_review_round2.py
"""
import asyncio
import json
import re
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from browser.browser_query_result import build_query_result
from browser.browser_session_policy import BrowserSessionMetadata
from core.analyzer import PriceAnalyzer, flat_quote_scope_fields
from core.data_storage import PriceSnapshot
from domain.quotes import quote_terms
from providers.base import ProviderQueryOutcome
from providers.ctrip.result import _ctrip_quote_terms
from services.notification_service import NotificationService
from services.query_service import QueryService
from services.app_service import FlightPriceApplication
from services.report_service import ReportService
from tests.test_review_regressions import BASE, add_quote, monitor, tasks


def test_deleted_unfiltered_monitor_cannot_trigger_ca_signal(monitor):
    service, repo = monitor
    service.upsert_route(BASE)
    original = service.get_config().routes[0]
    # 明确记录的是东航航班，不能为仅限国航的监控提供达标信号。
    dt = "2026-11-02T13:02:04Z"
    repo.insert_snapshot(PriceSnapshot(
        "ctrip", original.route_key, "PEK", "SHA", original.departure_date, None,
        "economy", 1, "CNY", 200, dt, dt, [],
        {"quote_terms": quote_terms("ctrip", 1, tax_included=True, price_basis="per_person"),
         "flight_details": [{"flight_no": "MU5102", "airline_code": "MU"}]},
    ))
    ca = service.upsert_route(dict(BASE, preferred_airlines=["CA"]))["route"]["route_key"]
    assert not tasks(service, repo)[ca]["target_price_hit"]
    assert service.delete_route(original.route_key)
    task = tasks(service, repo)[ca]
    assert not task["target_price_hit"]
    assert task["latest_price"] is None
    app = SimpleNamespace(repository=repo, config=service.get_config())
    assert FlightPriceApplication.route_price_history(app, ca, provider="ctrip")["stats"]["count"] == 0


def test_disabled_legacy_history_is_not_moved_by_later_date_edit(monitor):
    service, repo = monitor
    service.upsert_route(BASE)
    original = service.get_config().routes[0]
    add_quote(repo, original)
    ca = dict(BASE, preferred_airlines=["CA"])
    key = service.upsert_route(dict(ca, previous_route_key=original.route_key))["route"]["route_key"]
    assert not tasks(service, repo)[key]["target_price_hit"]
    later = service.upsert_route(dict(ca, previous_route_key=key, departure_date="2099-02-01"))["route"]
    remaining = len(repo.fetch_snapshots(route_key=original.route_key))
    restored = service.upsert_route(dict(ca, previous_route_key=later["route_key"]))["route"]
    hit = tasks(service, repo)[restored["route_key"]]["target_price_hit"]
    assert (remaining, hit) == (1, False)


def _edit_twice(service, repo):
    service.upsert_route(dict(BASE, return_date="2099-01-05"))
    original = service.get_config().routes[0]
    add_quote(repo, original)
    second = service.upsert_route(dict(BASE, departure_date="2099-02-01",
        return_date="2099-02-05", previous_route_key=original.route_key))["route"]
    service.upsert_route(dict(BASE, return_date="2099-01-09", previous_route_key=second["route_key"]))
    return service.get_config().routes[0]


def test_old_round_trip_with_other_return_not_a_hit(monitor):
    service, repo = monitor
    current = _edit_twice(service, repo)
    assert not tasks(service, repo)[current.route_key]["target_price_hit"]


def test_round_trip_summary_separates_different_returns(monitor):
    service, repo = monitor
    current = _edit_twice(service, repo)
    add_quote(repo, current, price=800, observed="2026-11-03T13:02:04Z")
    rows = [dict(r, **flat_quote_scope_fields(r)) for r in repo.fetch_snapshots()]
    analyzer = PriceAnalyzer(service.get_config().output_dir)
    summary = analyzer.summarize(analyzer.to_dataframe(rows))
    assert sorted(summary["min_price"]) == [200, 800]


def test_pre_upgrade_wrong_destination_row_is_excluded(monitor):
    service, repo = monitor
    service.upsert_route(BASE)
    old = service.get_config().routes[0]
    add_quote(repo, old)
    new = service.upsert_route(dict(BASE, previous_route_key=old.route_key, destination="CAN"))["route"]
    # 模拟 eb5554c 保存过的历史行，列中仍是 SHA，但 route_key 已指向 CAN。
    repo.rebind_route_snapshots([old.route_key], new["route_key"])
    repo.initialize()
    assert not tasks(service, repo)[new["route_key"]]["target_price_hit"]
    app = SimpleNamespace(repository=repo, config=service.get_config())
    history = FlightPriceApplication.route_price_history(app, new["route_key"], provider="ctrip")
    assert history["stats"]["count"] == 0
    paths = ReportService(config=service.get_config(), repository=repo).report()
    assert "No snapshots available" in Path(paths["markdown_path"]).read_text(encoding="utf-8")
    assert len(repo.fetch_snapshots()) == 1  # leave original evidence intact


@pytest.mark.parametrize("provider", ["ctrip", "feizhu"])
def test_default_usd_does_not_relabel_cny_and_trigger_usd_target(monitor, provider):
    service, repo = monitor
    manager = service.config_manager
    raw = json.loads(manager.config_path.read_text(encoding="utf-8"))
    raw["defaults"]["currency"] = "USD"
    raw["providers"]["feizhu"] = dict(raw["providers"]["ctrip"], min_delay_seconds=0, max_delay_seconds=0)
    raw["routes"] = [dict(BASE, providers=[provider], target_currency="USD")]
    manager.config_path.write_text(json.dumps(raw), encoding="utf-8")
    config = manager.load()
    route = config.routes[0]
    terms = (_ctrip_quote_terms(route, {"price_breakdown": {"has_explicit_tax": True}})
             if provider == "ctrip" else quote_terms("feizhu", 1, "CNY", price_basis="per_person"))
    assert terms["currency"] == "CNY"
    outcome = ProviderQueryOutcome(price=400, final_url="https://example.test/", title="fixture",
                                   extra_payload={"quote_terms": terms})

    class OfflineBrowser:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def query_provider(self, name, item):
            return build_query_result(
                provider_name=name, route=item, outcome=outcome, response_store=[],
                session_metadata=BrowserSessionMetadata("chrome", False, False),
                automation_backend="chrome", browser_use_note="", include_browser_backend_note=False,
                browser_use_status=SimpleNamespace(available=False, reason="", config_dir=""),
                default_currency=config.default_currency,
            )

    async def offline_cli(*args, **kwargs):
        return outcome

    notifier = NotificationService(manager)
    notifier.get_settings = Mock(return_value=dict(enabled=True, notify_target_hit=True, notify_price_drop=False))
    notifier._deliver = Mock(return_value={})
    query = QueryService(config_manager=manager, repository=repo, run_lock=threading.Lock(),
        get_config=lambda: config, refresh_config=lambda: None, update_summary=lambda summary: None,
        automation_factory=lambda *_: OfflineBrowser(), alert_dispatcher=notifier.dispatch_price_alerts)
    with patch("providers.feizhu.query", offline_cli):
        result = asyncio.run(query.run_once(provider_filter=provider))
    assert result["saved"] == 1, result
    snapshot = repo.fetch_snapshots()[0]
    assert result["saved_pairs"][0]["currency"] == "CNY"
    assert result["recent_successes"][0]["currency"] == "CNY"
    assert (snapshot["currency"], notifier._deliver.called) == ("CNY", False), notifier._deliver.call_args


def test_markdown_data_rows_keep_the_header_column_count(monitor):
    service, repo = monitor
    service.upsert_route(BASE)
    add_quote(repo, service.get_config().routes[0])
    report = ReportService(config=service.get_config(), repository=repo).report()
    contents = Path(report["markdown_path"]).read_text(encoding="utf-8")
    counts = []
    for block in contents.split("## ")[1:]:
        lines = [line for line in block.splitlines() if line.startswith("|")]
        counts.append([len(re.findall(r"(?<!\\)\|", line)) - 1 for line in (lines[0], lines[2])])
    assert len(counts) == 2 and all(a == b for a, b in counts), counts
