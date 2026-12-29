from __future__ import annotations

import hashlib
import json
import logging
import re
import subprocess
import sys
import urllib.request
from typing import Any
from urllib.parse import urlsplit

from core.config_manager import ConfigConflictError, ConfigManager, _atomic_write_bytes, _read_json_with_fingerprint
from core.private_files import interprocess_lock
from domain.quotes import extract_quote_scope, same_quote_scope
from domain.sanitization import sanitize_sensitive_text


LOGGER = logging.getLogger(__name__)

DEFAULT_NOTIFICATION_SETTINGS: dict[str, Any] = {
    "enabled": False,
    "bark_url": "",
    "webhook_url": "",
    "macos_notify": False,
    "notify_target_hit": True,
    "notify_price_drop": True,
    "min_drop_amount": 50,
}


_MACOS_SUMMARY_LINE_RE = re.compile(r"^另有\s+(\d+)\s+条航线")
_TAX_EXCLUSIVE_TAG = "（不含税起价，机建燃油另计）"


def _currency_symbol(currency: Any) -> str:
    code = str(currency or "CNY").strip().upper() or "CNY"
    if code == "CNY":
        return "¥"
    if code == "USD":
        return "$"
    return f"{code} "


def _format_amount(value: Any, currency: Any) -> str:
    num = float(value)
    text = str(int(num)) if num.is_integer() else f"{num:.2f}"
    return f"{_currency_symbol(currency)}{text}"


def _macos_notification_body(body: str, *, limit: int = 200) -> str:
    text = str(body or "")
    if len(text) <= limit:
        return text
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        return text[:limit]
    route_lines: list[str] = []
    extra_alerts = 0
    for line in lines:
        match = _MACOS_SUMMARY_LINE_RE.match(line.strip())
        if match:
            extra_alerts += int(match.group(1))
        else:
            route_lines.append(line)
    total_alerts = len(route_lines) + extra_alerts or len(lines)
    footer = f"…共 {total_alerts} 条，详见报告"
    source_lines = route_lines or lines
    for count in (3, 2, 1):
        if len(source_lines) < count:
            continue
        candidate = "\n".join([*source_lines[:count], footer])
        if len(candidate) <= limit:
            return candidate
    first = source_lines[0]
    if _TAX_EXCLUSIVE_TAG in first:
        head = first.split(_TAX_EXCLUSIVE_TAG, 1)[0]
        head_budget = limit - len(footer) - len(_TAX_EXCLUSIVE_TAG) - 3
        if head_budget >= 1:
            return f"{head[:head_budget]}…{_TAX_EXCLUSIVE_TAG}\n{footer}"
    budget = max(1, limit - len(footer) - 2)
    return f"{first[:budget]}…\n{footer}"


def _is_allowed_endpoint(value: str) -> bool:
    try:
        parsed = urlsplit(value)
    except ValueError:
        return False
    if not parsed.hostname or parsed.username or parsed.password:
        return False
    if parsed.scheme == "https":
        return True
    return parsed.scheme == "http" and parsed.hostname.lower() in {"127.0.0.1", "localhost", "::1"}


def mask_endpoint(value: str) -> str:
    if not value:
        return ""
    try:
        parsed = urlsplit(value)
        if not parsed.scheme or not parsed.hostname:
            return "已配置"
        host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
        port = f":{parsed.port}" if parsed.port else ""
        return f"{parsed.scheme}://{host}{port}/••••"
    except ValueError:
        return "已配置"


def _validate_endpoint(value: str, label: str) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if len(text) > 500 or not _is_allowed_endpoint(text):
        raise ValueError(f"{label}必须是有效的 https:// 地址（本机服务可用 http://127.0.0.1）。")
    return text


class NotificationService:
    def __init__(self, config_manager: ConfigManager) -> None:
        self.config_manager = config_manager

    def get_settings(self) -> dict[str, Any]:
        with self.config_manager.lock, interprocess_lock(self.config_manager._config_lock_path):
            raw, _ = _read_json_with_fingerprint(self.config_manager.config_path)
        stored = raw.get("notifications") if isinstance(raw.get("notifications"), dict) else {}
        return {**DEFAULT_NOTIFICATION_SETTINGS, **stored}

    def public_settings(self) -> dict[str, Any]:
        settings = self.get_settings()
        return {
            "enabled": bool(settings["enabled"]),
            "bark_configured": bool(settings["bark_url"]),
            "bark_masked": mask_endpoint(str(settings["bark_url"])),
            "webhook_configured": bool(settings["webhook_url"]),
            "webhook_masked": mask_endpoint(str(settings["webhook_url"])),
            "macos_notify": bool(settings["macos_notify"]),
            "macos_supported": sys.platform == "darwin",
            "notify_target_hit": bool(settings["notify_target_hit"]),
            "notify_price_drop": bool(settings["notify_price_drop"]),
            "min_drop_amount": float(settings["min_drop_amount"]),
        }

    def save_settings(self, payload: dict[str, Any]) -> dict[str, Any]:
        bool_fields = ("enabled", "macos_notify", "notify_target_hit", "notify_price_drop")
        for field in bool_fields:
            if field in payload and type(payload[field]) is not bool:
                raise ValueError(f"{field} 必须为布尔值。")
        try:
            min_drop = float(payload.get("min_drop_amount", 50))
        except (TypeError, ValueError) as exc:
            raise ValueError("降价提醒阈值必须是数字。") from exc
        if not 0 <= min_drop <= 100000:
            raise ValueError("降价提醒阈值需在 0–100000 之间。")

        new_bark = _validate_endpoint(str(payload.get("bark_url") or ""), "Bark 地址")
        new_webhook = _validate_endpoint(str(payload.get("webhook_url") or ""), "Webhook 地址")

        with self.config_manager.lock:
            for attempt in range(4):
                stale = False
                with interprocess_lock(self.config_manager._config_lock_path):
                    raw, fingerprint = _read_json_with_fingerprint(self.config_manager.config_path)
                    if (
                        self.config_manager._loaded_fingerprint is not None
                        and fingerprint != self.config_manager._loaded_fingerprint
                    ):
                        stale = True
                    else:
                        current = raw.get("notifications") if isinstance(raw.get("notifications"), dict) else {}
                        updated = {**DEFAULT_NOTIFICATION_SETTINGS, **current}
                        for field in bool_fields:
                            if field in payload:
                                updated[field] = payload[field]
                        updated["min_drop_amount"] = min_drop
                        if new_bark:
                            updated["bark_url"] = new_bark
                        elif payload.get("clear_bark") is True:
                            updated["bark_url"] = ""
                        if new_webhook:
                            updated["webhook_url"] = new_webhook
                        elif payload.get("clear_webhook") is True:
                            updated["webhook_url"] = ""
                        raw["notifications"] = updated
                        encoded = json.dumps(raw, ensure_ascii=False, indent=2).encode("utf-8")
                        _atomic_write_bytes(self.config_manager.config_path, encoded, mode=0o600)
                        self.config_manager._loaded_fingerprint = hashlib.sha256(encoded).hexdigest()
                        self.config_manager._config_cache = None
                if not stale:
                    break
                if attempt == 3:
                    raise ConfigConflictError("配置已被其他进程修改，请重试。")
                self.config_manager._config_cache = None
                self.config_manager.load()
        return self.public_settings()

    def send_test(self) -> dict[str, Any]:
        settings = self.get_settings()
        return self._deliver(
            settings,
            title="航班价格监控 · 测试通知",
            body="通知渠道配置成功，价格达标或显著降价时会推送到这里。",
            force=True,
        )

    def dispatch_price_alerts(
        self,
        routes: list[Any],
        summary: dict[str, Any],
        prior_prices: dict[tuple[str, str], float | None],
    ) -> dict[str, Any]:
        try:
            settings = self.get_settings()
        except Exception:
            LOGGER.warning("failed to load notification settings", exc_info=True)
            return {"sent": [], "errors": ["settings_unavailable"]}
        if not settings.get("enabled") or summary.get("cancelled"):
            return {"sent": [], "errors": []}

        routes_by_key = {route.route_key: route for route in routes}
        min_drop = float(settings.get("min_drop_amount") or 0)
        alerts: dict[tuple[str, str], dict[str, Any]] = {}
        for pair in summary.get("saved_pairs") or []:
            provider = str(pair.get("provider") or "")
            route_key = str(pair.get("route_key") or "")
            route = routes_by_key.get(route_key)
            if route is None:
                continue
            price = float(pair.get("price") or 0)
            if price <= 0:
                continue
            previous = prior_prices.get((route_key, provider))
            cur_scope = {"quote_terms": pair.get("quote_terms"), "price_kind": pair.get("price_kind")}
            prev_scope = {"quote_terms": pair.get("prior_quote_terms"), "price_kind": pair.get("prior_price_kind")}
            same_scope = same_quote_scope(cur_scope, prev_scope)
            cur_info = extract_quote_scope(cur_scope)
            cur_tax_included = cur_info["tax_included"]
            cur_price_kind = cur_info["price_kind"]
            raw_q_cur = pair.get("currency") or cur_info.get("currency")
            quote_currency = str(raw_q_cur).strip().upper() if raw_q_cur is not None and str(raw_q_cur).strip() else None
            if quote_currency is None and provider == "priceline":
                quote_currency = "USD"
            tax_exclusive_reference = bool(
                cur_tax_included is False or cur_price_kind == "starting_fare" or provider == "airchina"
            )
            prior_info = extract_quote_scope(prev_scope)
            raw_prior_cur = pair.get("prior_currency") or prior_info.get("currency")
            prior_currency = (
                str(raw_prior_cur).strip().upper()
                if raw_prior_cur is not None and str(raw_prior_cur).strip()
                else None
            )
            target = getattr(route, "target_price", None)
            target_currency = str(getattr(route, "target_currency", "CNY") or "CNY").upper()
            target_currency_matches = bool(quote_currency is None or quote_currency == target_currency)
            currency_matches_previous = (
                previous is None
                or prior_currency is None
                or quote_currency is None
                or quote_currency == prior_currency
            )
            hit_target = bool(
                settings.get("notify_target_hit")
                and not tax_exclusive_reference
                and target is not None
                and target_currency_matches
                and currency_matches_previous
                and price <= float(target)
                and (previous is None or price < previous)
            )
            reference_below = bool(
                settings.get("notify_target_hit")
                and tax_exclusive_reference
                and target is not None
                and target_currency_matches
                and price <= float(target)
                and (previous is None or price != previous)
            )
            drop_amount = (previous - price) if previous is not None else 0.0
            significant_drop = bool(
                settings.get("notify_price_drop")
                and same_scope
                and previous is not None
                and drop_amount >= min_drop
                and drop_amount > 0
                and currency_matches_previous
            )
            if not hit_target and not reference_below and not significant_drop:
                continue
            date_label = str(route.departure_date or "")[5:]
            if route.return_date and not route.is_multi_city:
                date_label = f"{date_label}~{str(route.return_date)[5:]}"
            provider_label = {"ctrip": "携程", "feizhu": "飞猪", "airchina": "国航"}.get(provider, provider)
            tax_exclusive_fare = bool(
                cur_price_kind == "starting_fare"
                or cur_tax_included is False
                or provider == "airchina"
            )
            display_currency = quote_currency or target_currency
            price_text = f"{_format_amount(price, display_currency)}（不含税起价，机建燃油另计）" if tax_exclusive_fare else _format_amount(price, display_currency)
            reasons = []
            if hit_target:
                reasons.append(f"已达目标 {_format_amount(float(target), target_currency)}")
            if reference_below:
                reasons.append(f"参考价低于目标 {_format_amount(float(target), target_currency)}（未含税费）")
            if significant_drop:
                reasons.append(f"较上次降 {_format_amount(drop_amount, display_currency)}")
            alerts[(route_key, provider)] = {
                "hit_target": hit_target,
                "reference_below": reference_below,
                "line": f"{route.display_label}（{date_label}）{provider_label} {price_text}：{'，'.join(reasons)}",
            }

        if not alerts:
            return {"sent": [], "errors": []}
        ordered = sorted(alerts.values(), key=lambda item: not item["hit_target"])
        lines = [item["line"] for item in ordered[:5]]
        has_reference = any(item["reference_below"] for item in ordered)
        has_target = any(item["hit_target"] for item in ordered)
        if len(ordered) > 5:
            suffix_label = "提醒" if has_reference else "降价/达标"
            lines.append(f"另有 {len(ordered) - 5} 条航线{suffix_label}")
        title = "机票价格参考提醒" if has_reference else f"机票价格提醒 · {len(ordered)} 条{'达标' if has_target else '降价'}"
        return self._deliver(settings, title=title, body="\n".join(lines))

    def _deliver(self, settings: dict[str, Any], *, title: str, body: str, force: bool = False) -> dict[str, Any]:
        sent: list[str] = []
        errors: list[str] = []
        bark_url = str(settings.get("bark_url") or "").strip()
        webhook_url = str(settings.get("webhook_url") or "").strip()

        if bark_url:
            try:
                self._post_json(bark_url.rstrip("/") + "/", {"title": title, "body": body, "group": "航班价格监控"})
                sent.append("bark")
            except Exception as exc:
                LOGGER.warning("Bark notification failed: %s", sanitize_sensitive_text(exc))
                errors.append(f"Bark 推送失败：{sanitize_sensitive_text(exc)}")

        if webhook_url:
            try:
                self._post_json(webhook_url, {"title": title, "text": f"{title}\n{body}", "body": body})
                sent.append("webhook")
            except Exception as exc:
                LOGGER.warning("Webhook notification failed: %s", sanitize_sensitive_text(exc))
                errors.append(f"Webhook 推送失败：{sanitize_sensitive_text(exc)}")

        if settings.get("macos_notify"):
            if sys.platform == "darwin":
                try:
                    mac_body = _macos_notification_body(body)
                    script = (
                        'display notification '
                        + json.dumps(mac_body, ensure_ascii=False)
                        + ' with title '
                        + json.dumps(title, ensure_ascii=False)
                    )
                    subprocess.run(["osascript", "-e", script], capture_output=True, timeout=5, check=True)
                    sent.append("macos")
                except Exception as exc:
                    errors.append(f"macOS 通知失败：{type(exc).__name__}")
            elif force:
                errors.append("macOS 本机通知仅支持 macOS。")

        if force and not sent and not errors:
            errors.append("请至少配置 Bark 地址、Webhook 地址或开启 macOS 本机通知。")
        return {"sent": sent, "errors": errors}

    @staticmethod
    def _post_json(url: str, payload: dict[str, Any]) -> None:
        if not _is_allowed_endpoint(url):
            raise ValueError("通知地址不在允许范围内。")
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=data,
            headers={"Content-Type": "application/json; charset=utf-8", "User-Agent": "FlightPriceMonitor/1.0"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=8) as response:
            status = int(getattr(response, "status", 200) or 200)
            if status >= 400:
                raise RuntimeError(f"HTTP {status}")
