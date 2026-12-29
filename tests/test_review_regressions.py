"""针对 cd-cloud/ticket-price-monitor eb5554c 的独立回归测试。

在项目根目录执行 python -m pytest -q /path/to/test_review_regressions.py
断言描述预期行为。使用临时配置、SQLite 和模拟推送，无需登录或联网。
"""
import json
from datetime import timedelta
from unittest.mock import Mock

import pytest

from core.analyzer import PriceAnalyzer, flat_quote_scope_fields
from core.config_manager import ConfigManager
from core.data_storage import PriceRepository, PriceSnapshot
from domain.models import RouteQuery
from domain.quotes import quote_terms
from services.notification_service import NotificationService
from services.route_service import RouteService
from web.dashboard_builder import build_dashboard_payload

BASE = dict(origin="PEK", destination="SHA", departure_date="2099-01-01",
            providers=["ctrip"], target_price=500)


@pytest.fixture
def monitor(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({
        "storage": {
            "runtime_dir": "./runtime", "output_dir": "./output",
            "database_path": "./runtime/test.db",
            "encrypted_credentials_path": "./runtime/credentials.enc.json",
            "salt_file": "./runtime/master.salt", "log_file": "./runtime/test.log",
        },
        "defaults": {"locale": "zh-CN", "currency": "CNY"},
        "scheduler": {"timezone": "Asia/Shanghai"},
        "providers": {"ctrip": {
            "enabled": True, "login_url": "https://example.test/login",
            "search_url_template": "https://example.test/{origin}-{destination}",
            "storage_state_file": "./runtime/ctrip_state.json",
        }},
        "routes": [],
    }), encoding="utf-8")
    manager = ConfigManager(config_path=path)
    repo = PriceRepository(tmp_path / "runtime/test.db")
    repo.initialize()
    service = RouteService(
        config_manager=manager, get_config=manager.load, refresh_config=manager.load,
        rebalance_auto_query=lambda routes: None, auto_query_interval_hours=12,
        rebind_snapshots=repo.rebind_route_snapshots,
    )
    return service, repo


def add_quote(repo, route, price=200, observed="2026-11-02T13:02:04Z"):
    repo.insert_snapshot(PriceSnapshot(
        "ctrip", route.route_key, route.origin, route.destination,
        route.departure_date, route.return_date, route.cabin, route.passengers,
        "CNY", price, observed, observed, [],
        {"quote_terms": quote_terms("ctrip", 1, tax_included=True, price_basis="per_person")},
    ))


def tasks(service, repo):
    data = build_dashboard_payload(
        config=service.get_config(), routes=service.list_routes(),
        snapshots=repo.fetch_recent_snapshots_per_route(), report_paths={},
        last_run_summary={}, auto_query_interval_hours=12, auto_query_min_gap_minutes=10,
    )
    return {item["route_key"]: item for item in data["tasks"]}


def test_airline_filter_does_not_inherit_unrestricted_quote(monitor):
    service, repo = monitor
    service.upsert_route(BASE)
    add_quote(repo, service.get_config().routes[0])
    ca = service.upsert_route(dict(BASE, preferred_airlines=["CA"]))["route"]
    assert not tasks(service, repo)[ca["route_key"]]["target_price_hit"]


def test_editing_filtered_target_preserves_other_monitor_history(monitor):
    service, repo = monitor
    service.upsert_route(BASE)
    original = service.get_config().routes[0]
    add_quote(repo, original)
    filtered = dict(BASE, preferred_airlines=["CA"])
    ca = service.upsert_route(filtered)["route"]
    service.upsert_route(dict(filtered, previous_route_key=ca["route_key"], target_price=600))
    assert len(repo.fetch_snapshots(route_key=original.route_key)) == 1


def test_changing_destination_requires_a_new_quote(monitor):
    service, repo = monitor
    service.upsert_route(BASE)
    old = service.get_config().routes[0]
    add_quote(repo, old)
    new = service.upsert_route(dict(BASE, destination="CAN", previous_route_key=old.route_key))["route"]
    assert not tasks(service, repo)[new["route_key"]]["target_price_hit"]


def test_shift_one_group_preserves_existing_active_group(monitor):
    service, _ = monitor
    today = service._today_for_config(service.get_config())
    past = RouteQuery(**dict(BASE, group_id="old", departure_date=str(today - timedelta(days=5))))
    live = RouteQuery(**dict(BASE, group_id="active", target_price=900,
                             departure_date=str(today + timedelta(days=30))))
    service.config_manager.save_routes([past, live])
    try:
        service.shift_expired_routes(days=30, group_id="old")
    except ValueError:
        pass  # 拒绝冲突也应保留原有配置。
    assert ("active", 900) in [(r.group_id, r.target_price) for r in service.get_config().routes]


@pytest.mark.parametrize("target_currency,should_notify", [("CNY", False), ("USD", True)])
def test_usd_target_alert_matches_quote_currency(target_currency, should_notify):
    notifier = NotificationService(None)
    notifier.get_settings = Mock(return_value=dict(
        enabled=True, notify_target_hit=True, notify_price_drop=False,
    ))
    notifier._deliver = Mock(return_value={})
    route = RouteQuery("LAX", "JFK", "2099-01-01", providers=["priceline"],
                       target_price=500, target_currency=target_currency)
    pair = dict(provider="priceline", route_key=route.route_key, price=400,
                currency="USD", quote_terms=quote_terms("priceline", 1, "USD"))
    notifier.dispatch_price_alerts([route], {"saved_pairs": [pair]}, {})
    assert notifier._deliver.called == should_notify
    if should_notify:
        assert "¥" not in notifier._deliver.call_args.kwargs["body"]


def test_rebound_dates_do_not_share_a_report_minimum(monitor):
    service, repo = monitor
    old = RouteQuery(**BASE)
    new = RouteQuery(**dict(BASE, departure_date="2099-02-01"))
    add_quote(repo, old)
    repo.rebind_route_snapshots([old.route_key], new.route_key)
    add_quote(repo, new, price=800, observed="2026-11-03T13:02:04Z")
    rows = [dict(row, **flat_quote_scope_fields(row)) for row in repo.fetch_snapshots()]
    analyzer = PriceAnalyzer(service.get_config().output_dir)
    summary = analyzer.summarize(analyzer.to_dataframe(rows))
    assert sorted(summary["min_price"]) == [200, 800]


# ---------------------------------------------------------------------------
# 扩展边界回归（防过宽重绑、防重绑偷占键、防币种混算、防报告跨日期混组）
# ---------------------------------------------------------------------------

from types import SimpleNamespace
from services.app_service import FlightPriceApplication


def test_shift_conflict_reverse_order_atomic_reject(monitor):
    service, repo = monitor
    today = service._today_for_config(service.get_config())
    past = RouteQuery(**dict(BASE, group_id="old", departure_date=str(today - timedelta(days=5))))
    live = RouteQuery(**dict(BASE, group_id="active", target_price=900,
                             departure_date=str(today + timedelta(days=30))))
    for ordered in ([past, live], [live, past]):
        service.config_manager.save_routes(ordered)
        add_quote(repo, past, price=200)
        spy = Mock(side_effect=repo.rebind_route_snapshots)
        service.rebind_snapshots = spy
        with pytest.raises(ValueError):
            service.shift_expired_routes(days=30, group_id="old")
        assert spy.call_count == 0
        routes = service.get_config().routes
        assert len(routes) == 2
        assert ("active", 900) in [(r.group_id, r.target_price) for r in routes]
        assert ("old", 500) in [(r.group_id, r.target_price) for r in routes]


def test_shift_rebind_does_not_steal_unselected_legacy_occupier(monitor):
    service, repo = monitor
    today = service._today_for_config(service.get_config())
    unrestricted = RouteQuery(**dict(BASE, group_id="other", departure_date=str(today - timedelta(days=5))))
    ca = RouteQuery(**dict(BASE, preferred_airlines=["CA"], group_id="target",
                           departure_date=str(today - timedelta(days=5))))
    assert ca.legacy_route_key == unrestricted.route_key
    service.config_manager.save_routes([unrestricted, ca])
    add_quote(repo, unrestricted, price=200)
    add_quote(repo, ca, price=300)
    out = service.shift_expired_routes(days=40, group_id="target")
    ca_new = next(r for r in service.get_config().routes if r.group_id == "target")
    assert out["shifted"] == 1
    assert [row["price"] for row in repo.fetch_snapshots(route_key=unrestricted.route_key)] == [200]
    assert [row["price"] for row in repo.fetch_snapshots(route_key=ca_new.route_key)] == [300]


@pytest.mark.parametrize("changes", [
    {"preferred_airlines": ["CA"]},
    {"cabin": "business"},
    {"passengers": 2},
    {"origin": "CTU"},
    {"return_date": "2099-01-06"},
])
def test_condition_changes_do_not_rebind_or_inherit_price(monitor, changes):
    service, repo = monitor
    service.upsert_route(BASE)
    old = service.get_config().routes[0]
    add_quote(repo, old, price=200)
    spy = Mock(side_effect=repo.rebind_route_snapshots)
    service.rebind_snapshots = spy
    new = service.upsert_route(dict(BASE, **changes, previous_route_key=old.route_key))["route"]
    assert spy.call_count == 0
    old_rows = repo.fetch_snapshots(route_key=old.route_key)
    assert len(old_rows) == 1
    assert old_rows[0]["origin"] == "PEK" and old_rows[0]["destination"] == "SHA"
    task = tasks(service, repo)[new["route_key"]]
    assert task["latest_price"] is None
    assert task["date_snapshot_mismatch"] is False
    assert task["target_price_hit"] is False
    assert task["target_price_reference_below"] is False
    assert [row["price"] for row in old_rows] == [200]
    reloaded = next(r for r in service.config_manager.load().routes if r.route_key == new["route_key"])
    if changes.get("preferred_airlines") or reloaded.legacy_route_key != reloaded.route_key:
        assert reloaded.allow_legacy_route_key is False
    if changes.get("preferred_airlines"):
        # 二次同键编辑（仅改目标价）不得把禁用标记重置回 True 导致重新继承旧报价
        edited_again = service.upsert_route(dict(
            BASE, **changes, previous_route_key=new["route_key"], target_price=600,
        ))["route"]
        assert edited_again["route_key"] == new["route_key"]
        task_again = tasks(service, repo)[edited_again["route_key"]]
        assert task_again["latest_price"] is None and task_again["target_price_hit"] is False
        assert service.config_manager.load().routes[0].allow_legacy_route_key is False


def test_target_price_only_edit_keeps_history_without_rebind(monitor):
    service, repo = monitor
    service.upsert_route(BASE)
    old = service.get_config().routes[0]
    add_quote(repo, old, price=200)
    spy = Mock(side_effect=repo.rebind_route_snapshots)
    service.rebind_snapshots = spy
    updated = service.upsert_route(dict(BASE, previous_route_key=old.route_key, target_price=600))["route"]
    assert spy.call_count == 0
    task = tasks(service, repo)[updated["route_key"]]
    assert task["latest_price"] == 200 and task["target_price_hit"] is True
    assert len(repo.fetch_snapshots(route_key=old.route_key)) == 1


def test_pure_round_trip_date_change_rebinds_prior_reference(monitor):
    service, repo = monitor
    service.upsert_route(dict(BASE, return_date="2099-01-05"))
    old = service.get_config().routes[0]
    add_quote(repo, old, price=200)
    new = service.upsert_route(dict(BASE, departure_date="2099-02-01", return_date="2099-02-06",
                                    previous_route_key=old.route_key))["route"]
    assert new["route_key"] != old.route_key
    task = tasks(service, repo)[new["route_key"]]
    assert task["latest_price"] == 200
    assert task["date_snapshot_mismatch"] is True
    assert task["target_price_hit"] is False
    rows = repo.fetch_snapshots(route_key=new["route_key"])
    assert len(rows) == 1 and rows[0]["departure_date"] == "2099-01-01"


def test_change_destination_and_date_together_does_not_rebind(monitor):
    service, repo = monitor
    service.upsert_route(BASE)
    old = service.get_config().routes[0]
    add_quote(repo, old, price=200)
    new = service.upsert_route(dict(BASE, destination="CAN", departure_date="2099-02-01",
                                    previous_route_key=old.route_key))["route"]
    task = tasks(service, repo)[new["route_key"]]
    assert task["latest_price"] is None and task["target_price_hit"] is False
    rows = repo.fetch_snapshots(route_key=old.route_key)
    assert len(rows) == 1 and rows[0]["destination"] == "SHA"


def test_dashboard_legacy_fallback_occupied_checks_previous_too(monitor):
    service, repo = monitor
    service.upsert_route(BASE)
    original = service.get_config().routes[0]
    add_quote(repo, original, price=210, observed="2026-11-01T13:02:04Z")
    add_quote(repo, original, price=200, observed="2026-11-02T13:02:04Z")
    ca = service.upsert_route(dict(BASE, preferred_airlines=["CA"]))["route"]
    task = tasks(service, repo)[ca["route_key"]]
    assert task["latest_price"] is None and task["previous_price"] is None
    assert task["target_price_hit"] is False


def test_usd_drop_alert_formats_dollar_and_blocks_cross_currency_drop():
    def make_notifier():
        notifier = NotificationService(None)
        notifier.get_settings = Mock(return_value=dict(
            enabled=True, notify_target_hit=False, notify_price_drop=True, min_drop_amount=20,
        ))
        notifier._deliver = Mock(return_value={})
        return notifier

    route = RouteQuery("LAX", "JFK", "2099-01-01", providers=["priceline"],
                       target_price=300, target_currency="USD")
    rk = route.route_key
    n1 = make_notifier()
    n1.dispatch_price_alerts(
        [route],
        {"saved_pairs": [{
            "provider": "priceline", "route_key": rk, "price": 380, "currency": "USD",
            "quote_terms": quote_terms("priceline", 1, "USD"),
            "prior_quote_terms": quote_terms("priceline", 1, "USD"),
        }]},
        {(rk, "priceline"): 450},
    )
    assert n1._deliver.called
    body = n1._deliver.call_args.kwargs["body"]
    assert "$380" in body and "较上次降 $70" in body and "¥" not in body

    n2 = make_notifier()
    n2.dispatch_price_alerts(
        [route],
        {"saved_pairs": [{
            "provider": "priceline", "route_key": rk, "price": 380, "currency": "USD",
            "quote_terms": None,
            "prior_quote_terms": quote_terms("priceline", 1, "CNY"),
        }]},
        {(rk, "priceline"): 450},
    )
    assert not n2._deliver.called, "cross-currency drop must not notify or mix currencies"


def test_markdown_report_separates_rebound_dates(monitor, tmp_path):
    service, repo = monitor
    old = RouteQuery(**BASE)
    new = RouteQuery(**dict(BASE, departure_date="2099-02-01"))
    add_quote(repo, old, price=200)
    repo.rebind_route_snapshots([old.route_key], new.route_key)
    add_quote(repo, new, price=800, observed="2026-11-03T13:02:04Z")
    rows = [dict(row, **flat_quote_scope_fields(row)) for row in repo.fetch_snapshots()]
    analyzer = PriceAnalyzer(tmp_path / "out")
    analyzer.output_dir.mkdir(parents=True, exist_ok=True)
    frame = analyzer.to_dataframe(rows)
    summary = analyzer.summarize(frame)
    assert sorted(summary["sample_count"].tolist()) == [1, 1]
    assert sorted(summary["avg_price"].tolist()) == [200.0, 800.0]
    path = analyzer.build_markdown_report(frame, summary, filename="r.md", title="R")
    text = path.read_text(encoding="utf-8")
    lowest = text.split("## Lowest Price By Provider", 1)[1]
    data_lines = [ln for ln in lowest.splitlines() if ln.startswith("| ") and not ln.startswith("| provider")]
    assert len(data_lines) == 2
    assert any("200" in ln and "2099-01-01" in ln for ln in data_lines)
    assert any("800" in ln and "2099-02-01" in ln for ln in data_lines)


def test_route_price_history_excludes_occupied_twin_legacy_key(monitor):
    service, repo = monitor
    service.upsert_route(BASE)
    base_route = service.get_config().routes[0]
    add_quote(repo, base_route, price=200)
    add_quote(repo, base_route, price=190, observed="2026-11-03T13:02:04Z")
    ca_payload = service.upsert_route(dict(BASE, preferred_airlines=["CA"]))["route"]
    cfg = service.get_config()
    fake_self = SimpleNamespace(config=cfg, get_config=lambda: cfg, repository=repo)
    hist = FlightPriceApplication.route_price_history(fake_self, ca_payload["route_key"], provider="ctrip")
    assert hist["points"] == []
    assert hist["stats"]["count"] == 0

    # 无孪生占用时保留 legacy 历史兼容（CA 单独在配置中）
    service.delete_route(base_route.route_key)
    cfg2 = service.get_config()
    fake_self2 = SimpleNamespace(config=cfg2, get_config=lambda: cfg2, repository=repo)
    hist2 = FlightPriceApplication.route_price_history(fake_self2, ca_payload["route_key"], provider="ctrip")
    assert len(hist2["points"]) == 2


# ---------------------------------------------------------------------------
# Fresh-eyes 二轮收口专项回归
# ---------------------------------------------------------------------------

from types import SimpleNamespace as _SN
from web.dashboard_builder import build_dashboard_payload as _build_dash


@pytest.mark.parametrize("reverse", [False, True])
def test_shift_ca_and_unrestricted_together_preserve_each_history_in_both_orders(monitor, reverse):
    service, repo = monitor
    today = service._today_for_config(service.get_config())
    dep = str(today - timedelta(days=5))
    un = RouteQuery(**dict(BASE, departure_date=dep))
    ca = RouteQuery(**dict(BASE, preferred_airlines=["CA"], departure_date=dep))
    assert ca.legacy_route_key == un.route_key
    ordered = [un, ca] if reverse else [ca, un]
    service.config_manager.save_routes(ordered)
    add_quote(repo, un, price=200)
    add_quote(repo, ca, price=300)

    out = service.shift_expired_routes(days=30)
    assert out["shifted"] == 2
    un_new = next(r for r in service.get_config().routes if not r.preferred_airlines)
    ca_new = next(r for r in service.get_config().routes if r.preferred_airlines == ["CA"])
    assert [row["price"] for row in repo.fetch_snapshots(route_key=ca_new.route_key)] == [300]
    assert [row["price"] for row in repo.fetch_snapshots(route_key=un_new.route_key)] == [200]


def test_shift_ca_group_does_not_move_shared_legacy_fallback_of_mu(monitor):
    service, repo = monitor
    today = service._today_for_config(service.get_config())
    dep = str(today - timedelta(days=5))
    ca = RouteQuery(**dict(BASE, preferred_airlines=["CA"], group_id="g-ca", departure_date=dep))
    mu = RouteQuery(**dict(BASE, preferred_airlines=["MU"], group_id="g-mu", departure_date=dep))
    assert ca.legacy_route_key == mu.legacy_route_key
    service.config_manager.save_routes([ca, mu])
    legacy_key = ca.legacy_route_key
    repo.insert_snapshot(PriceSnapshot(
        "ctrip", legacy_key, "PEK", "SHA", dep, None, "economy", 1,
        "CNY", 450, "2026-11-02T13:02:04Z", "2026-11-02T13:02:04Z", [],
        {"quote_terms": quote_terms("ctrip", 1, tax_included=True, price_basis="per_person")},
    ))

    service.shift_expired_routes(days=40, group_id="g-ca")
    assert [row["price"] for row in repo.fetch_snapshots(route_key=legacy_key)] == [450]
    tmap = tasks(service, repo)
    mu_now = next(r for r in service.get_config().routes if r.group_id == "g-mu")
    assert tmap[mu_now.route_key]["latest_price"] == 450


def test_batch_edit_unrestricted_to_airline_disables_legacy_fallback(monitor):
    service, repo = monitor
    service.upsert_route(dict(BASE, group_id="g1"))
    old = service.get_config().routes[0]
    add_quote(repo, old, price=200)
    spy = Mock(side_effect=repo.rebind_route_snapshots)
    service.rebind_snapshots = spy

    res = service.upsert_route_batch(dict(
        BASE, route_batch=True, previous_group_id="g1", group_id="g1", preferred_airlines=["CA"],
    ))
    assert spy.call_count == 0
    new_routes = service.get_config().routes
    assert len(new_routes) == 1
    ca_new = new_routes[0]
    assert ca_new.allow_legacy_route_key is False
    task = tasks(service, repo)[ca_new.route_key]
    assert task["latest_price"] is None and task["target_price_hit"] is False
    cfg = service.get_config()
    fake_self = _SN(config=cfg, get_config=lambda: cfg, repository=repo)
    hist = FlightPriceApplication.route_price_history(fake_self, ca_new.route_key, provider="ctrip")
    assert hist["points"] == []

    service.upsert_route_batch(dict(
        BASE, route_batch=True, previous_group_id="g1", group_id="g1",
        preferred_airlines=["CA"], target_price=650,
    ))
    ca_again = service.get_config().routes[0]
    assert ca_again.allow_legacy_route_key is False
    assert tasks(service, repo)[ca_again.route_key]["latest_price"] is None


def test_upsert_stale_route_key_payload_does_not_move_other_route_snapshots(monitor):
    service, repo = monitor
    service.upsert_route(dict(BASE, departure_date="2099-01-01"))
    a = service.get_config().routes[0]
    add_quote(repo, a, price=200)
    spy = Mock(side_effect=repo.rebind_route_snapshots)
    service.rebind_snapshots = spy

    service.upsert_route(dict(
        BASE, departure_date="2099-03-01", route_key=a.route_key, previous_route_key="",
    ))
    assert spy.call_count == 0
    assert a.route_key in [r["route_key"] for r in service.list_routes()]
    assert [row["price"] for row in repo.fetch_snapshots(route_key=a.route_key)] == [200]


def test_cross_currency_prior_snapshot_currency_blocks_target_and_drop():
    def run_with(prior_cur):
        notifier = NotificationService(None)
        notifier.get_settings = Mock(return_value=dict(
            enabled=True, notify_target_hit=True, notify_price_drop=True, min_drop_amount=20,
        ))
        notifier._deliver = Mock(return_value={})
        route = RouteQuery("PEK", "SHA", "2099-01-01", providers=["ctrip"], target_price=500)
        pair = {
            "provider": "ctrip", "route_key": route.route_key, "price": 380, "currency": "CNY",
            "quote_terms": None, "prior_quote_terms": None, "prior_currency": prior_cur,
        }
        notifier.dispatch_price_alerts([route], {"saved_pairs": [pair]}, {(route.route_key, "ctrip"): 450})
        return notifier._deliver

    d_block = run_with("USD")
    assert not d_block.called, "prior_currency USD vs current CNY must block cross-currency target/drop comparison"
    d_ok = run_with("CNY")
    assert d_ok.called
    body = d_ok.call_args.kwargs["body"]
    assert "已达目标 ¥500" in body and "较上次降 ¥70" in body and "¥380" in body


def test_dashboard_twin_legacy_error_does_not_mask_occupied_route():
    u = RouteQuery(origin="PEK", destination="SHA", departure_date="2099-01-01",
                   providers=["ctrip"], target_price=500)
    ca = RouteQuery(origin="PEK", destination="SHA", departure_date="2099-01-01",
                    providers=["ctrip"], target_price=500, preferred_airlines=["CA"])
    assert ca.legacy_route_key == u.route_key
    config = _SN(routes=[u, ca], providers={"ctrip": _SN(enabled=True)}, default_currency="CNY", timezone="Asia/Shanghai")
    snapshots = [{
        "provider": "ctrip", "route_key": ca.route_key, "price": 450, "currency": "CNY",
        "observed_at": "2026-11-02T13:02:04Z", "scraped_at": "2026-11-02T13:02:04Z",
        "departure_date": "2099-01-01",
        "raw_payload": {"quote_terms": quote_terms("ctrip", 1, tax_included=True, price_basis="per_person")},
    }]
    last_run = {
        "errors": [],
        "route_error_details": {f"ctrip::{u.route_key}": {"message": "携程要求登录"}},
    }
    data = _build_dash(
        config=config, routes=[], snapshots=snapshots, report_paths={}, last_run_summary=last_run,
        auto_query_interval_hours=12, auto_query_min_gap_minutes=10,
    )
    by_key = {t["route_key"]: t for t in data["tasks"]}
    assert by_key[u.route_key]["last_error"]
    assert not by_key[ca.route_key]["last_error"]
    assert by_key[ca.route_key]["latest_price"] == 450
