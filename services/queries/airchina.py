from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timezone
import logging
import re
import threading
import time
from typing import Any
from urllib.parse import urlsplit

from domain.models import AppConfig, RouteQuery
from domain.sanitization import sanitize_sensitive_text
from services.queries.common import (
    ProviderSnapshotResult,
    _RunCancelled,
    _route_is_expired,
    resolve_prior_quote_scope,
)


AIRCHINA_VERIFY_ERROR = "国航安全验证未通过，需要人工在浏览器完成验证后重试"
AIRCHINA_LOGIN_ERROR = "国航登录态失效，需要重新登录后查询"
AIRCHINA_RATE_LIMIT_PAUSE_ERROR = "国航查询保护暂停：限流冷却中"
AIRCHINA_TIMEOUT_ERROR = "国航查询超时，可稍后重试"
AIRCHINA_CACHE_REJECTED_ERROR = "国航查询返回了缓存参考价而非实时报价，已拒绝写入正式快照"
AIRCHINA_MONITOR_CONFLICT_ERROR = "国航验证会话正在处理中，请先完成或关闭验证窗口"
AIRCHINA_NO_FLIGHTS_MESSAGE = "国航官网当前显示无可售航班（建议换日期或稍后重查）"
AIRCHINA_AIRLINE_MISMATCH_MESSAGE = "国航官网报价均不符合当前航司或舱位筛选条件（筛选后 0 条报价），请调整筛选后重查"
AIRCHINA_AIRPORT_MESSAGE = "国航机场选择未完成或机场码无效，请确认明确三字机场码（如 PEK/SHA）后重试"

AIRCHINA_SUCCESS_STATES = {"reference_fares_observed", "fare_products_observed"}
MONITOR_STATES = {"closed", "preparing", "waiting_user", "ready", "error"}

AIRCHINA_STAGE_LABELS = {
    "starting_browser": "国航：正在准备浏览器",
    "waiting_query_gate": "国航：等待查询队列或限流间隔",
    "navigating": "国航：正在打开国航查询页面",
    "opening_home": "国航：正在打开国航官网首页",
    "filling_form": "国航：正在填写查询条件",
    "selecting_origin": "国航：正在填写出发机场",
    "selecting_destination": "国航：正在填写到达机场",
    "selecting_date": "国航：正在选择出发日期",
    "selecting_passengers": "国航：正在选择乘客人数",
    "checking_form": "国航：正在核对查询条件",
    "submitting_form": "国航：正在提交查询条件",
    "result_page": "国航：正在加载航班列表",
    "reading_notices": "国航：正在处理页面提示",
    "reading_results": "国航：正在加载航班列表",
    "reading_products": "国航：正在读取票价产品",
    "needs_verification": "国航：等待人工完成安全验证",
    "waiting_verification": "国航：等待人工完成安全验证",
    "verification_cleared": "国航：安全验证已通过，继续查询",
    "needs_notice_confirmation": "国航：等待人工确认页面提示",
    "stopped": "国航：正在整理查询结果",
}

CONTEXT_MISMATCH_REASONS = {
    "unsupported_request", "visible_route_mismatch", "visible_date_mismatch",
    "unknown_price_scope", "url_mismatch", "ambiguous_header", "invalid_context",
}
DATE_REASONS = {
    "date_unavailable", "calendar_navigation_limit", "calendar_navigation_unavailable",
    "calendar_not_ready", "calendar_did_not_change", "date_selection_unconfirmed",
}


def airchina_stage_label(stage: Any) -> str:
    text = str(stage or "").strip()
    if text in AIRCHINA_STAGE_LABELS:
        return AIRCHINA_STAGE_LABELS[text]
    return "国航：正在处理查询"


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _detail(message: str, kind: str, recovery: str, retry_after: int = 0) -> dict[str, Any]:
    return {
        "message": message,
        "error_kind": kind,
        "recovery_mode": recovery,
        "retry_after_seconds": max(0, _safe_int(retry_after, 0)),
    }


def _clean_chinese_detail(value: Any) -> str:
    cleaned = re.sub(r"\s+", " ", sanitize_sensitive_text(value or "")).strip()
    if not cleaned or len(cleaned) > 200:
        return ""
    if "Traceback" in cleaned or "[url]" in cleaned:
        return ""
    if re.search(r"[A-Za-z]+_[A-Za-z_]+", cleaned):
        return ""
    if not re.search(r"[\u4e00-\u9fff]", cleaned):
        return ""
    return cleaned


def airchina_error_detail(report: dict | None = None, exc: BaseException | None = None) -> dict[str, Any]:
    if exc is not None:
        return _airchina_exception_detail(exc)
    report = report if isinstance(report, dict) else {}
    state = str(report.get("state") or "").strip()
    policy = report.get("query_policy") if isinstance(report.get("query_policy"), dict) else {}
    if policy.get("source") == "cache":
        return _detail(AIRCHINA_CACHE_REJECTED_ERROR, "cache_rejected", "retry_once")
    message = str(report.get("message") or "").strip()
    clean_message = _clean_chinese_detail(message)
    entry_evidence = report.get("entry_evidence") if isinstance(report.get("entry_evidence"), dict) else {}
    entry_reason = str(entry_evidence.get("reason") or "").strip()
    preview = report.get("reference_preview") if isinstance(report.get("reference_preview"), dict) else {}
    preview_reason = str(preview.get("reason") or "").strip()
    wait_evidence = report.get("wait_evidence") if isinstance(report.get("wait_evidence"), dict) else {}
    wait_reason = str(wait_evidence.get("reason") or "").strip()
    last_obs = wait_evidence.get("last_observation") if isinstance(wait_evidence.get("last_observation"), dict) else {}
    obs_parser_reason = str(last_obs.get("parser_reason") or "").strip()
    http_status = report.get("http_status")
    page_host = str(report.get("page_host") or "").lower()
    page_path = str(report.get("page_path") or "").lower()
    filtered_offers = _safe_int(preview.get("filtered_offers"), _safe_int(last_obs.get("filtered_offers"), 0))

    if state == "provider_paused" or policy.get("source") == "paused":
        pause_reason = str(policy.get("pause_reason") or report.get("pause_reason") or "").strip()
        retry_after = _safe_int(policy.get("retry_after_seconds"), 0)
        if pause_reason in {"rate_limited", "rate_limit"} or "限流" in pause_reason:
            return _detail(
                f"国航自动查询已暂停：{AIRCHINA_RATE_LIMIT_PAUSE_ERROR}",
                "rate_limit", "rate_limit_wait", retry_after,
            )
        if pause_reason in {"needs_verification", "verification", "captcha"} or "验证码" in pause_reason:
            return _detail(
                f"国航自动查询已暂停：{AIRCHINA_VERIFY_ERROR}",
                "verify", "verify_in_session", 0,
            )
        reason_cn = {
            "blocked": "访问受限",
            "access_restricted": "访问受限",
            "interrupted": "上次查询异常中断",
        }.get(pause_reason, "")
        if not reason_cn and re.search(r"[\u4e00-\u9fff]", pause_reason):
            reason_cn = pause_reason
        if reason_cn:
            msg = f"国航自动查询已暂停：{reason_cn}，请在浏览器检查后重试" if pause_reason not in {"interrupted"} else "国航自动查询已暂停：上次查询异常中断，请直接重试"
        elif clean_message and "国航自动查询已暂停" in clean_message:
            msg = clean_message
        else:
            msg = "国航自动查询已暂停：请人工检查访问状态并明确恢复后重试"
        if pause_reason == "interrupted":
            return _detail(msg, "gate_paused", "retry_once", 0)
        return _detail(msg, "gate_paused", "verify_in_session", max(0, retry_after))

    if state == "needs_verification" or entry_reason == "verification":
        return _detail(AIRCHINA_VERIFY_ERROR, "verify", "verify_in_session", 0)
    if state == "rate_limited" or http_status == 429 or "限流" in message or "访问过于频繁" in message:
        return _detail(
            AIRCHINA_RATE_LIMIT_PAUSE_ERROR,
            "rate_limit", "rate_limit_wait",
            _safe_int(policy.get("retry_after_seconds"), 0),
        )

    if (
        entry_reason.startswith("airport_")
        or entry_reason in {"ambiguous_airport_input", "invalid_airports"}
        or preview_reason == "invalid_airports"
        or obs_parser_reason == "invalid_airports"
    ):
        return _detail(AIRCHINA_AIRPORT_MESSAGE, "airport", "retry_once", 0)
    if entry_reason in DATE_REASONS or entry_reason.startswith("date_"):
        return _detail("国航查询日期在官网日历中不可选或超出可售范围（支持未来 365 天内日期）", "other", "retry_once", 0)
    if entry_reason.startswith("passenger_") or preview_reason in {"visible_passengers_mismatch", "unsupported_request"} or obs_parser_reason in {"visible_passengers_mismatch", "unsupported_request"}:
        return _detail("国航乘客或行程条件不受支持（国航仅支持 1 成人单程直飞），请调整航线条件后重试", "other", "retry_once", 0)

    if any(marker in message for marker in ("安全验证", "滑块", "验证码", "人机验证", "请点击上图", "请完成验证")):
        return _detail(AIRCHINA_VERIFY_ERROR, "verify", "verify_in_session", 0)
    if (
        state in {"needs_login", "login_required", "login_expired"}
        or any(marker in message for marker in ("登录态", "重新登录", "请登录", "需要登录", "登录页面", "账号登录"))
        or "passport" in page_host
        or "passport" in page_path
        or "/login" in page_path
        or page_path.startswith("login")
    ):
        return _detail(AIRCHINA_LOGIN_ERROR, "login", "verify_in_session", 0)

    if state == "blocked":
        return _detail("国航自动查询已暂停：访问受限，请在浏览器窗口检查后点击继续", "gate_paused", "verify_in_session", 0)
    if state == "needs_notice_confirmation":
        return _detail("国航页面有待确认的乘机提示，请在浏览器窗口确认后点击继续查询", "notice", "verify_in_session", 0)
    if state == "stale_results":
        return _detail("国航页面提示结果已过期，请在浏览器窗口确认刷新后点击继续查询", "stale_page", "verify_in_session", 0)
    if state == "unexpected_page":
        return _detail("国航页面跳转异常，未停留在预期航线查询页，未保存报价", "other", "retry_once", 0)
    if state == "http_error":
        return _detail("国航官网返回异常响应，未获取到有效报价，可稍后重试", "other", "retry_once", 0)

    specific_reasons = [r for r in (preview_reason, obs_parser_reason) if r]
    for reason in specific_reasons:
        if reason == "page_reports_no_results":
            return _detail(AIRCHINA_NO_FLIGHTS_MESSAGE, "no_flights", "retry_once", 0)
        if reason == "no_supported_visible_offer":
            if filtered_offers > 0:
                return _detail(AIRCHINA_AIRLINE_MISMATCH_MESSAGE, "airline_mismatch", "retry_once", 0)
            return _detail(
                "国航暂未读取到可校验的直飞报价（页面未出现明确无票提示，不等于无票），可稍后重查",
                "inconclusive", "retry_once", 0,
            )
        if reason in CONTEXT_MISMATCH_REASONS:
            return _detail("国航页面航线、舱位或价格口径与查询条件不一致，未采用该价格", "other", "retry_once", 0)

    if state in {"timed_out", "timeout"} or wait_reason == "result_wait_timeout" or entry_reason.endswith("_timeout") or "超时" in message:
        return _detail(AIRCHINA_TIMEOUT_ERROR, "timeout", "retry_once", 0)

    if state == "form_entry_unverified":
        return _detail("国航查询表单条件或提交结果未确认，未取得有效报价，可重查一次", "inconclusive", "retry_once", 0)
    if state == "query_page_unverified":
        return _detail("国航暂未读取到稳定可校验的报价（不等于无票），可稍后重试", "inconclusive", "retry_once", 0)
    if state == "product_details_unverified":
        return _detail("国航票价详情未能校验，未保存报价，可稍后重试", "inconclusive", "retry_once", 0)
    if clean_message:
        return _detail(clean_message, "other", "retry_once", 0)
    return _detail("国航查询未获得有效报价，请稍后重试或在浏览器中检查会话状态", "other", "retry_once", 0)


def _airchina_exception_detail(exc: BaseException) -> dict[str, Any]:
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return _detail(AIRCHINA_TIMEOUT_ERROR, "timeout", "retry_once", 0)
    text = str(exc or "").strip()
    if not text:
        return _detail("国航查询异常中断，请稍后重试", "other", "retry_once", 0)
    clean = _clean_chinese_detail(text)
    if "机场" in text and any(word in text for word in ("三字码", "机场码", "城市聚合码", "选择", "input")):
        msg = clean or AIRCHINA_AIRPORT_MESSAGE
        return _detail(msg, "airport", "retry_once", 0)
    if any(marker in text for marker in ("安全验证", "滑块", "验证码")):
        return _detail(AIRCHINA_VERIFY_ERROR, "verify", "verify_in_session", 0)
    if any(marker in text for marker in ("登录态", "重新登录", "请登录")):
        return _detail(AIRCHINA_LOGIN_ERROR, "login", "verify_in_session", 0)
    if "限流" in text or "访问过于频繁" in text:
        return _detail(AIRCHINA_RATE_LIMIT_PAUSE_ERROR, "rate_limit", "rate_limit_wait", 0)
    if "timeout" in text.lower() or "超时" in text:
        if "airport_" in text:
            return _detail(AIRCHINA_AIRPORT_MESSAGE, "airport", "retry_once", 0)
        return _detail(AIRCHINA_TIMEOUT_ERROR, "timeout", "retry_once", 0)
    if "舱位与航司条件" in text or "航司筛选" in text:
        msg = clean or "国航未返回符合当前舱位与航司条件的直飞报价"
        return _detail(msg, "airline_mismatch", "retry_once", 0)
    if clean:
        return _detail(clean, "other", "retry_once", 0)
    return _detail("国航查询失败，请稍后重试或在浏览器中检查会话状态", "other", "retry_once", 0)


def airchina_error_from_report(report: dict | None) -> str:
    return airchina_error_detail(report=report)["message"]


def airchina_error_from_exception(exc: BaseException) -> str:
    return airchina_error_detail(exc=exc)["message"]


def airchina_report_observed_at(report: dict | None, fallback_iso: str) -> str:
    report = report if isinstance(report, dict) else {}
    policy = report.get("query_policy") if isinstance(report.get("query_policy"), dict) else {}
    if policy.get("source") == "cache":
        return fallback_iso
    candidate = report.get("observed_at") or policy.get("observed_at")
    if candidate:
        try:
            parsed = datetime.fromisoformat(str(candidate).strip().replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        except (TypeError, ValueError):
            pass
    return fallback_iso


def _on_runner_loop(runner: Any) -> bool:
    try:
        return asyncio.get_running_loop() is getattr(runner, "_loop", None)
    except RuntimeError:
        return False


class AirChinaQueryMixin:
    async def inspect_airchina_experiment(
        self, route, *, flight_no, progress, manual_handler, cancel_event,
        timeout_seconds=240, auto_confirm_notices=False, notice_callback=None, diagnostic_callback=None,
        entry_mode="direct", entry_callback=None,
        session_mode="fresh", session_pool=None, session_callback=None,
        network_callback=None,
        reference_cache=None, retain_on_block=False, retain_verification=False,
    ):
        """Caller owns shared run_lock; session lease is entered once inside this method.

        Reuse browser/session infrastructure, but not production snapshot writes,
        credential loading, backend query retries or generic price extraction.
        """
        from browser.provider_runtime import ProviderRuntime
        from providers import airchina

        airchina.validate_inspection(route, flight_no=flight_no)
        airchina.validate_entry(route, entry_mode)
        if session_mode not in ("fresh", "reuse", "persistent") or (
            session_mode in {"reuse", "persistent"} and session_pool is None
        ):
            raise ValueError("会话复用需要国航实验的专用浏览器服务。")
        if entry_mode == "results" and (session_mode != "reuse" or manual_handler is not None):
            raise ValueError("结果页续查仅支持短时复用、遇阻即停。")
        self.refresh_config()
        config = replace(
            self.get_config(),
            headless=False,
            browser_backend="chrome",
            browser_backend_fallbacks=[],
        )
        provider = config.providers.get("airchina")
        if provider is None:
            raise ValueError("配置中缺少 airchina；请参考示例配置。")
        gate = self.airchina_query_gate()
        from browser.browser_environment import environment_key
        key = gate.key(route, flight_no=flight_no, entry_mode=entry_mode,
                       session_mode=session_mode, manual=manual_handler is not None,
                       notices=auto_confirm_notices, environment=environment_key(provider))
        rate_limited = asyncio.Event()

        def on_rate_limit(seconds):
            gate.pause("rate_limited", retry_after=seconds)
            rate_limited.set()

        async def execute():
            from providers.airchina.network_diagnostics import NetworkDiagnostics
            audit = NetworkDiagnostics(
                network_callback, rate_limit_callback=on_rate_limit,
            )
            outcome = "error"

            def tracked_progress(stage):
                audit.mark(stage)
                progress(stage)

            def tracked_entry(evidence):
                audit.mark(evidence.get("stage"))
                if entry_callback:
                    entry_callback(evidence)

            async def tracked_manual(state):
                if state in {"needs_verification", "blocked"}:
                    gate.pause(state)
                audit.mark("waiting_user")
                await manual_handler(state)
                audit.mark("result_page")

            async def inspect(automation, page, context):
                nonlocal outcome
                audit.set_environment(automation, context)
                audit.attach(page)
                try:
                    report = await airchina.inspect(
                        ProviderRuntime(automation), provider, route, page,
                        flight_no=flight_no, progress=tracked_progress,
                        manual_handler=tracked_manual if manual_handler else None,
                        auto_confirm_notices=auto_confirm_notices, notice_callback=notice_callback,
                        diagnostic_callback=diagnostic_callback,
                        entry_mode=entry_mode, entry_callback=tracked_entry,
                        access_callback=gate.pause,
                    )
                    outcome = report["state"]
                    return report
                finally:
                    audit.detach()
                    await audit.finish_rate_limits()

            try:
                tracked_progress("starting_browser")
                if session_pool is not None:
                    async with session_pool.lease(
                        config, provider, self.automation_factory, mode=session_mode, callback=session_callback,
                        **({"require_existing": True} if entry_mode == "results" else {}),
                    ) as lease:
                        report = await inspect(lease.automation, lease.page, lease.context)
                        reference_observed = report["state"] in {
                            "reference_fares_observed", "fare_products_observed",
                        }
                        verification_cleared = bool(
                            report.get("verification_cleared")
                            or (report.get("entry_evidence") or {}).get("verification_cleared")
                        )
                        safe_inconclusive = report["state"] == "query_page_unverified"
                        retain_blocked = bool(retain_on_block) and report["state"] in {
                            "needs_verification", "needs_notice_confirmation", "blocked",
                            "form_entry_unverified", "stale_results",
                        }
                        # An ordinary formal query must leave the actual challenge
                        # visible for the human, without preserving an access denial.
                        if (retain_verification and report["state"] == "needs_verification"
                                and not rate_limited.is_set()
                                and str(getattr(lease.page, "url", "")).startswith("https://www.airchina.com.cn/")):
                            retain_blocked = True
                        lease.keep = not cancel_event.is_set() and (
                            reference_observed
                            or verification_cleared and safe_inconclusive
                            or session_mode == "persistent" and safe_inconclusive
                            or retain_blocked
                        )
                        if reference_observed:
                            lease.retention_reason = "reference_validated"
                        elif verification_cleared and safe_inconclusive:
                            lease.retention_reason = "manual_verification_cleared"
                        elif retain_blocked and lease.keep:
                            lease.retention_reason = "awaiting_manual_verification"
                        elif lease.keep:
                            lease.retention_reason = "access_validated"
                        return report
                async with self.automation_factory(config, {}) as automation:
                    page, context = await automation._new_page(provider)
                    try:
                        return await inspect(automation, page, context)
                    finally:
                        await automation._close_context_quietly(context)
            except asyncio.CancelledError:
                outcome = "cancelled"
                raise
            except Exception:
                outcome = "error"
                raise
            finally:
                audit.close(outcome)

        async def watch_cancel(task):
            while not cancel_event.is_set() and not rate_limited.is_set():
                await asyncio.sleep(.1)
            task.cancel()

        async with asyncio.timeout(timeout_seconds):
            task = asyncio.create_task(gate.run(
                key, execute, cancel_event=cancel_event, progress=progress,
                cache_allowed=entry_mode != "results" and (
                    session_mode != "fresh" if reference_cache is None else reference_cache is True),
            ))
            watcher = asyncio.create_task(watch_cancel(task))
            try:
                if cancel_event.is_set():
                    task.cancel()
                try:
                    return await task
                except asyncio.CancelledError:
                    if rate_limited.is_set() and not cancel_event.is_set():
                        return gate.paused_report(gate.status())
                    raise
            finally:
                watcher.cancel()
                await asyncio.gather(watcher, return_exceptions=True)

    def airchina_query_gate(self):
        from experiments.airchina_query_gate import AirChinaQueryGate
        return AirChinaQueryGate(self.get_config().runtime_dir)

    def _monitor_lock(self) -> threading.RLock:
        lock = getattr(self, "_airchina_monitor_lock", None)
        if lock is None:
            lock = threading.RLock()
            self._airchina_monitor_lock = lock
        return lock

    def _set_airchina_monitor_state(self, state: str, message: str) -> None:
        with self._monitor_lock():
            self._airchina_verify_probe_cache = None
            self._airchina_monitor_state = {
                "state": state if state in MONITOR_STATES else "error",
                "message": str(message or ""),
            }

    def _set_airchina_monitor_active(self, active: bool) -> None:
        with self._monitor_lock():
            self._airchina_monitor_query_active = bool(active)

    def set_airchina_shared_session_runner(self, runner) -> None:
        if runner is None:
            return
        old_owned = None
        with self._monitor_lock():
            previous = getattr(self, "_airchina_formal_session_runner", None)
            was_shared = bool(getattr(self, "_airchina_runner_is_shared", False))
            self._airchina_shared_session_runner = runner
            self._airchina_formal_session_runner = runner
            self._airchina_runner_is_shared = True
            if previous is not None and previous is not runner and not was_shared:
                old_owned = previous
        if old_owned is not None:
            try:
                old_owned.close()
            except Exception:
                logging.warning("failed to close superseded self-owned airchina session runner", exc_info=True)

    def _get_airchina_formal_session_runner(self):
        with self._monitor_lock():
            shared = getattr(self, "_airchina_shared_session_runner", None)
            if shared is not None:
                self._airchina_formal_session_runner = shared
                self._airchina_runner_is_shared = True
                return shared
            runner = getattr(self, "_airchina_formal_session_runner", None)
            if runner is None:
                from experiments.experimental_browser_session import ExperimentalSessionRunner
                runner = ExperimentalSessionRunner()
                self._airchina_formal_session_runner = runner
                self._airchina_runner_is_shared = False
            return runner

    def _airchina_formal_pool_snapshot(self) -> dict[str, Any]:
        custom_pool = getattr(self, "airchina_formal_session_pool", None)
        if custom_pool is not None:
            custom_snapshot = getattr(custom_pool, "snapshot", None)
            if callable(custom_snapshot):
                try:
                    value = custom_snapshot()
                    if isinstance(value, dict):
                        return value
                except Exception:
                    pass
            return {"state": "retained", "reused": True}
        runner = getattr(self, "_airchina_formal_session_runner", None)
        if runner is None:
            return {"state": "closed"}
        if _on_runner_loop(runner):
            return {"state": "unknown"}
        try:
            value = runner.snapshot()
            return value if isinstance(value, dict) else {"state": "unknown"}
        except Exception:
            return {"state": "unknown"}

    @staticmethod
    def _default_monitor_message(state: str) -> str:
        return {
            "closed": "国航监控会话尚未打开",
            "preparing": "正在打开国航浏览器窗口…",
            "waiting_user": "请在国航浏览器窗口完成验证后点击继续查询",
            "ready": "国航监控会话可用",
            "error": "国航监控会话打开异常，请重试",
        }.get(state, "国航监控会话状态已更新")

    def airchina_monitor_session_status(self) -> dict[str, Any]:
        run_seq = int(getattr(self, "_airchina_monitor_run_seq", 0) or 0)
        with self._monitor_lock():
            state = str(self._airchina_monitor_state.get("state") or "closed")
            message = str(self._airchina_monitor_state.get("message") or "")
            active = bool(getattr(self, "_airchina_monitor_query_active", False))
            run_seq = int(getattr(self, "_airchina_monitor_run_seq", run_seq) or 0)
        if active:
            summary_store = getattr(self, "summary_store", None)
            summary = summary_store.get() if summary_store is not None else (getattr(self, "last_run_summary", {}) or {})
            stage = str(summary.get("current_stage") or "").strip()
            return {
                "state": "running",
                "message": stage or "正在后台重查国航航线…",
                "active": True,
                "run_seq": run_seq,
            }
        if state not in MONITOR_STATES:
            state = "error"
        if state in {"waiting_user", "ready"}:
            snapshot = self._airchina_formal_pool_snapshot()
            if snapshot.get("state") == "closed":
                with self._monitor_lock():
                    if not getattr(self, "_airchina_monitor_query_active", False) and self._airchina_monitor_state.get("state") in {"waiting_user", "ready"}:
                        self._airchina_monitor_state = {
                            "state": "closed",
                            "message": "国航监控浏览器窗口已关闭",
                        }
                        state = "closed"
                        message = "国航监控浏览器窗口已关闭"
        return {
            "state": state,
            "message": message or self._default_monitor_message(state),
            "active": False,
            "run_seq": run_seq,
        }

    def _airchina_verify_probe_mutex(self) -> threading.Lock:
        with self._monitor_lock():
            lock = getattr(self, "_airchina_verify_probe_lock", None)
            if lock is None:
                lock = threading.Lock()
                self._airchina_verify_probe_lock = lock
            return lock

    def _pending_airchina_verify_route_keys(self, config: AppConfig | None = None) -> list[str]:
        try:
            config = config or self.get_config()
        except Exception:
            config = None
        if config is None:
            return []
        ac_cfg = (getattr(config, "providers", None) or {}).get("airchina")
        if not (ac_cfg is not None and getattr(ac_cfg, "enabled", False)):
            return []
        routes_by_key = {route.route_key: route for route in (config.routes if config else [])}
        summary_store = getattr(self, "summary_store", None)
        summary = summary_store.get() if summary_store is not None else (getattr(self, "last_run_summary", {}) or {})
        details = summary.get("route_error_details") if isinstance(summary, dict) else {}
        keys: list[str] = []
        for key, entry in (details.items() if isinstance(details, dict) else []):
            if not str(key).startswith("airchina::") or not isinstance(entry, dict):
                continue
            if str(entry.get("recovery_mode") or "") != "verify_in_session":
                continue
            if str(entry.get("error_kind") or "") != "verify":
                continue
            rk = str(key)[len("airchina::"):]
            route = routes_by_key.get(rk)
            if route is None:
                continue
            providers = getattr(route, "providers", None) or config.providers
            if "airchina" not in providers:
                continue
            if rk not in keys:
                keys.append(rk)
        return keys

    def probe_airchina_monitor_verify_cleared(self) -> dict[str, Any]:
        """Read-only probe: did the human already pass verification in the monitor window?

        Uses ExperimentalBrowserSession.peek_page_text (never pool.lease): never clicks,
        navigates, opens, disposes or recreates the window even on key/revision changes.
        """
        with self._monitor_lock():
            active = bool(getattr(self, "_airchina_monitor_query_active", False))
            state = str(self._airchina_monitor_state.get("state") or "closed")
        if active:
            return {"cleared": False, "message": "国航后台查询正在运行中", "pending_route_keys": []}
        if state not in {"waiting_user", "ready"}:
            return {"cleared": False, "message": self._default_monitor_message(state), "pending_route_keys": []}

        now = time.monotonic()
        cached = getattr(self, "_airchina_verify_probe_cache", None)
        if isinstance(cached, dict) and now - float(getattr(self, "_airchina_verify_probe_ts", 0.0) or 0.0) < 2.0:
            return dict(cached)

        lock = self._airchina_verify_probe_mutex()
        if not lock.acquire(blocking=False):
            return {"cleared": False, "message": "国航验证状态探测正在进行中", "pending_route_keys": self._pending_airchina_verify_route_keys()}
        try:
            now = time.monotonic()
            cached = getattr(self, "_airchina_verify_probe_cache", None)
            if isinstance(cached, dict) and now - float(getattr(self, "_airchina_verify_probe_ts", 0.0) or 0.0) < 2.0:
                return dict(cached)
            try:
                runner = self._get_airchina_formal_session_runner()
                if _on_runner_loop(runner):
                    result = {
                        "cleared": False,
                        "message": "当前已在浏览器线程内，暂不执行同步探测",
                        "pending_route_keys": self._pending_airchina_verify_route_keys(),
                    }
                else:
                    result = runner.run(lambda pool: self._run_airchina_verify_probe(pool))
                    if not isinstance(result, dict):
                        raise RuntimeError("国航验证探测返回异常")
            except (Exception, asyncio.CancelledError) as exc:
                result = {
                    "cleared": False,
                    "message": f"国航验证状态暂时无法读取：{airchina_error_from_exception(exc) if not isinstance(exc, asyncio.CancelledError) else '读取被取消'}",
                    "pending_route_keys": self._pending_airchina_verify_route_keys(),
                }
            with self._monitor_lock():
                if not getattr(self, "_airchina_monitor_query_active", False):
                    self._airchina_verify_probe_cache = dict(result)
                    self._airchina_verify_probe_ts = time.monotonic()
            return result
        finally:
            lock.release()

    async def _run_airchina_verify_probe(self, pool) -> dict[str, Any]:
        from providers.airchina.page import HOME_URL, build_search_url, classify_page

        pending_keys = self._pending_airchina_verify_route_keys()
        config = self.get_config()
        peek_fn = getattr(pool, "peek_page_text", None)
        if (config.providers or {}).get("airchina") is None:
            return {"cleared": False, "message": "配置缺少国航平台", "pending_route_keys": []}
        if not pending_keys:
            return {"cleared": False, "message": "无待自动恢复的国航安全验证航线", "pending_route_keys": []}
        if not callable(peek_fn):
            return {"cleared": False, "message": "当前会话服务不支持只读验证探测", "pending_route_keys": pending_keys}

        peek = await peek_fn(timeout_ms=2000)
        if not isinstance(peek, dict) or not peek.get("available"):
            return {
                "cleared": False,
                "page_state": "unavailable",
                "message": "国航窗口忙碌或页面暂不可读取，稍后自动重试",
                "pending_route_keys": self._pending_airchina_verify_route_keys(config),
            }
        url = str(peek.get("url") or "")
        text = str(peek.get("text") or "")
        report = classify_page(url, text, url)
        page_state = str(report.get("state") or "")
        official = bool(report.get("official_host"))
        pending_after = self._pending_airchina_verify_route_keys(config)
        # A blank page, a login redirect, or an unrelated flight is not
        # confirmation. Read only: never submit a form or navigate in a probe.
        path = urlsplit(url).path
        matching_keys = []
        for route in config.routes:
            if route.route_key not in pending_after:
                continue
            try:
                if path == urlsplit(build_search_url(route)).path:
                    matching_keys.append(route.route_key)
            except ValueError:
                continue
        if matching_keys:
            # Consume the verified page before visiting another pending route.
            pending_after = matching_keys + [k for k in pending_after if k not in matching_keys]
        if official and page_state == "query_page_unverified" and (
            not report.get("selection_page_visible")
            or not (matching_keys or path == urlsplit(HOME_URL).path)
            or any(marker in text for marker in ("请先登录", "登录已失效", "请重新登录", "请输入验证码"))
        ):
            page_state = "awaiting_confirmation"
        cleared = bool(official and page_state == "query_page_unverified" and pending_after)
        if cleared:
            message = "人工验证已通过，准备自动继续查询"
        elif page_state in {"needs_verification", "blocked"}:
            message = "仍在国航验证或访问限制页面，请在浏览器窗口继续完成验证"
        elif page_state in {"needs_notice_confirmation", "stale_results"}:
            message = "国航页面存在待确认提示或结果已过期，请先在浏览器窗口检查后手动继续"
        elif page_state == "awaiting_confirmation":
            message = "尚未确认目标航班页面，请在原窗口检查后手动继续"
        elif not official:
            message = "国航窗口尚未停留在官网页面，请继续完成验证"
        elif not pending_after:
            message = "无待自动恢复的国航安全验证航线"
        else:
            message = "国航页面尚未就绪，稍后自动重试"
        return {
            "cleared": cleared,
            "page_state": page_state if official else "not_official_page",
            "message": message,
            "pending_route_keys": pending_after if cleared else [],
        }

    def _coordinator_owner_label(self) -> str:
        try:
            owner = self.coordinator.active_owner()
        except Exception:
            owner = None
        return {
            "airchina_monitor_continue": "国航恢复查询正在运行",
            "airchina_monitor_prepare": "国航验证会话准备任务正在运行",
            "query": "航线查询正在运行",
            "route_query": "航线查询正在运行",
            "route_group_query": "航线组查询正在运行",
            "run_once": "航线查询正在运行",
            "run_route_once": "航线查询正在运行",
            "run_route_group_once": "航线组查询正在运行",
            "service": "国航实验或会话任务正在运行（可能在等待人工处理）",
            "external": "外部查询进程正在运行",
        }.get(str(owner or ""), "其他查询或任务正在运行")

    def claim_airchina_monitor_run_seq(self) -> int:
        with self._monitor_lock():
            self._airchina_monitor_run_seq = int(getattr(self, "_airchina_monitor_run_seq", 0) or 0) + 1
            self._airchina_monitor_query_active = True
            return self._airchina_monitor_run_seq

    def reset_airchina_monitor_active(self) -> None:
        self._set_airchina_monitor_active(False)

    async def _open_monitor_pool_session(self, pool, route_key=None):
        from providers.airchina.page import HOME_URL, verification_visible

        config = replace(
            self.get_config(),
            headless=False,
            browser_backend="chrome",
            browser_backend_fallbacks=[],
        )
        provider = config.providers.get("airchina")
        if provider is None:
            raise RuntimeError("配置中缺少 airchina；请参考示例配置。")
        async with pool.lease(
            config, provider, self.automation_factory, mode="persistent",
        ) as lease:
            page = lease.page
            current_url = str(getattr(page, "url", "") or "")
            if not current_url.startswith("https://www.airchina.com.cn/"):
                await page.goto(HOME_URL, wait_until="domcontentloaded", timeout=provider.timeout_ms)
            text = ""
            try:
                text = await page.locator("body").inner_text(timeout=5000)
            except Exception:
                text = ""
            lease.keep = True
            lease.retention_reason = "airchina_monitor_prepared"
            if verification_visible(text):
                return "waiting_user", "国航监控窗口已打开，请在浏览器中完成安全验证后点击「我已完成验证，继续查询」"
            if any(marker in text for marker in ("访问过于频繁", "访问异常", "访问被拒绝")):
                return "waiting_user", "国航页面提示访问受限，请在浏览器窗口检查或稍后点击继续查询"
            return "waiting_user", "国航监控浏览器已打开，请确认验证完成后点击「我已完成验证，继续查询」"

    def _open_airchina_monitor_session(self, route_key: str | None = None) -> dict[str, Any]:
        self.refresh_config()
        self._set_airchina_monitor_state("preparing", "正在打开国航浏览器窗口…")
        runner = self._get_airchina_formal_session_runner()
        try:
            if _on_runner_loop(runner):
                raise RuntimeError("不能在浏览器 owner loop 内同步打开会话")
            state, message = runner.run(lambda pool: self._open_monitor_pool_session(pool, route_key))
            self._set_airchina_monitor_state(state, message)
        except Exception as exc:
            logging.warning("airchina monitor session prepare failed: %s", airchina_error_from_exception(exc))
            detail = _clean_chinese_detail(str(exc))
            message = "国航监控会话打开失败，请检查 Chrome 是否可用及档案是否被占用后重试"
            if detail and "国航" in detail:
                message = f"国航监控会话打开失败：{detail}"
            self._set_airchina_monitor_state("error", message)
        return self.airchina_monitor_session_status()

    def _airchina_monitor_prepare_worker(self, lease, route_key: str | None) -> None:
        try:
            self._open_airchina_monitor_session(route_key=route_key)
        except Exception as exc:
            logging.warning("unexpected error in airchina monitor prepare worker: %s", exc)
            self._set_airchina_monitor_state("error", "国航监控会话打开异常，请稍后重试")
        finally:
            with self._monitor_lock():
                if getattr(self, "_airchina_prepare_lease", None) is lease:
                    self._airchina_prepare_lease = None
                if getattr(self, "_airchina_prepare_thread", None) is threading.current_thread():
                    self._airchina_prepare_thread = None
            try:
                lease.release()
            except Exception:
                logging.warning("failed to release airchina monitor prepare lease", exc_info=True)

    def prepare_airchina_monitor_session(self, route_key: str | None = None) -> dict[str, Any]:
        with self._monitor_lock():
            if getattr(self, "_airchina_monitor_query_active", False):
                raise RuntimeError("国航恢复查询正在运行，请等待当前查询结束后再准备国航会话。")
            state = str(self._airchina_monitor_state.get("state") or "closed")
            if state == "preparing":
                status = self.airchina_monitor_session_status()
                return {"started": False, **status}
            if state in {"waiting_user", "ready"} and self._airchina_formal_pool_snapshot().get("state") in {
                "retained", "in_use", "opening",
            }:
                status = self.airchina_monitor_session_status()
                return {"started": False, **status}

        lease = self.coordinator.try_acquire("airchina_monitor_prepare")
        if lease is None:
            raise RuntimeError(f"{self._coordinator_owner_label()}，请等待当前任务结束后再准备国航会话。")
        with self._monitor_lock():
            if getattr(self, "_airchina_monitor_query_active", False):
                lease.release()
                raise RuntimeError("国航恢复查询正在运行，请等待当前查询结束后再准备国航会话。")
            self._airchina_monitor_state = {"state": "preparing", "message": "正在打开国航浏览器窗口…"}
            self._airchina_prepare_lease = lease
        thread = threading.Thread(
            target=self._airchina_monitor_prepare_worker,
            args=(lease, route_key),
            name="airchina-monitor-prepare",
            daemon=True,
        )
        with self._monitor_lock():
            self._airchina_prepare_thread = thread
        try:
            thread.start()
        except Exception:
            with self._monitor_lock():
                if self._airchina_monitor_state.get("state") == "preparing":
                    self._airchina_monitor_state = {"state": "error", "message": "国航浏览器窗口打开任务启动失败"}
            try:
                lease.release()
            finally:
                pass
            raise
        status = self.airchina_monitor_session_status()
        return {"started": True, **status}

    def close_airchina_monitor_session(self) -> None:
        with self._monitor_lock():
            runner = getattr(self, "_airchina_formal_session_runner", None)
            shared_runner = getattr(self, "_airchina_shared_session_runner", None)
            is_shared = bool(runner is not None and runner is shared_runner)
            prev_state = str(self._airchina_monitor_state.get("state") or "closed")
            self._airchina_monitor_state = {"state": "closed", "message": "国航监控会话已关闭"}
            self._airchina_monitor_query_active = False
            if not is_shared:
                self._airchina_formal_session_runner = None
        if runner is None or _on_runner_loop(runner):
            return
        if is_shared:
            try:
                if prev_state in {"waiting_user", "ready", "preparing"}:
                    loop = getattr(runner, "_loop", None)
                    thread = getattr(runner, "_thread", None)
                    if loop is not None and not loop.is_closed() and thread is not None and thread.is_alive():
                        snap = runner.snapshot()
                        if snap.get("state") == "retained":
                            runner.close_idle()
            except Exception:
                logging.warning("failed to close retained airchina window on shared runner", exc_info=True)
            return
        try:
            runner.close()
        except Exception:
            logging.warning("failed to close airchina formal session runner cleanly", exc_info=True)

    def close_airchina_session_resources(self) -> None:
        self.close_airchina_monitor_session()

    def _reconcile_airchina_monitor_after_run(self) -> None:
        with self._monitor_lock():
            needs_verify = bool(getattr(self, "_airchina_monitor_needs_verification", False))
            current_state = str(self._airchina_monitor_state.get("state") or "closed")
            current_message = str(self._airchina_monitor_state.get("message") or "")
        pause_message = current_message if (
            "限流冷却" in current_message or current_message.startswith("国航自动查询已暂停")
        ) else ""
        snapshot = self._airchina_formal_pool_snapshot()
        pool_state = str(snapshot.get("state") or "")
        if pool_state == "closed":
            message = pause_message or (AIRCHINA_VERIFY_ERROR if needs_verify else "国航监控浏览器会话已关闭")
            self._set_airchina_monitor_state("closed", message)
        elif pause_message:
            target_state = "waiting_user" if (needs_verify or current_state == "waiting_user") else "ready"
            self._set_airchina_monitor_state(target_state, pause_message)
        elif needs_verify:
            self._set_airchina_monitor_state("waiting_user", AIRCHINA_VERIFY_ERROR)
        elif pool_state in {"retained", "in_use", "opening"}:
            self._set_airchina_monitor_state("ready", "国航监控会话可用，可继续复用")
        elif current_state == "preparing":
            self._set_airchina_monitor_state("waiting_user", "国航监控会话状态待确认，可点击继续查询")

    def _airchina_paused_skip_summary(self, routes: list, detail_map: dict[str, dict]) -> dict[str, Any]:
        recent_failures: list[dict[str, Any]] = []
        for route in routes:
            d = detail_map[route.route_key]
            self._record_route_error(
                "airchina", route.route_key, d["message"],
                error_kind=d["error_kind"], recovery_mode=d["recovery_mode"],
                retry_after_seconds=d["retry_after_seconds"],
            )
            recent_failures.append(
                {
                    "provider": "airchina",
                    "route_key": route.route_key,
                    "route_display": getattr(route, "display_label", route.route_key),
                    "error": d["message"],
                }
            )
        now = self._now_iso()
        current = self.summary_store.get()
        details = dict(current.get("route_error_details") or {})
        summary = {
            "running": False,
            "cancelled": False,
            "saved": 0,
            "errors": list(current.get("errors") or []),
            "route_error_details": details,
            "completed_targets": 0,
            "total_targets": len(routes),
            "current_target": None,
            "current_stage": "",
            "skipped_count": 0,
            "skipped_summary": "",
            "started_at": now,
            "finished_at": now,
            "saved_pairs": [],
            "recent_successes": [],
            "recent_failures": recent_failures[-8:],
        }
        self._set_summary(summary)
        return summary

    def _best_effort_gate_resume(self, gate) -> dict[str, Any] | None:
        for attempt in range(3):
            try:
                return gate.resume(confirmed=True)
            except ValueError:
                return None
            except RuntimeError:
                return None
            except Exception:
                time.sleep(0.05)
        return None

    async def run_airchina_monitor_continue(
        self,
        route_keys: list[str],
        *,
        lease=None,
        run_seq: int | None = None,
        manage_active: bool = True,
    ) -> dict[str, Any]:
        with self.coordinator.admit("airchina_monitor_continue", lease=lease) as admission:
            if admission is None:
                return {"running": True, "saved": 0, "errors": ["A query run is already in progress."]}
            with self._monitor_lock():
                if run_seq is None:
                    self._airchina_monitor_run_seq = int(getattr(self, "_airchina_monitor_run_seq", 0) or 0) + 1
                run_seq = self._airchina_monitor_run_seq
                prev_monitor_state = str(self._airchina_monitor_state.get("state") or "closed")
                if manage_active:
                    self._airchina_monitor_query_active = True
            try:
                self._cancel_event.clear()
                self.refresh_config()
                config = self.get_config()
                keys = list(dict.fromkeys(str(k).strip() for k in (route_keys or []) if str(k or "").strip()))
                routes_by_key = {route.route_key: route for route in config.routes}
                routes = [routes_by_key[key] for key in keys if key in routes_by_key]
                if not routes:
                    return self._finish_no_targets(0, "")
                try:
                    gate = self.airchina_query_gate()
                    gate_status = gate.status()
                except Exception:
                    gate = None
                    gate_status = None
                if gate is not None and gate_status and gate_status.get("paused"):
                    pause_reason = str(gate_status.get("pause_reason") or "")
                    retry_after = max(0, _safe_int(gate_status.get("retry_after_seconds"), 0))
                    if pause_reason == "rate_limited" and retry_after > 0:
                        detail = _detail(AIRCHINA_RATE_LIMIT_PAUSE_ERROR, "rate_limit", "rate_limit_wait", retry_after)
                        summary = self._airchina_paused_skip_summary(
                            routes, {r.route_key: detail for r in routes},
                        )
                        restore_state = prev_monitor_state if prev_monitor_state in {"waiting_user", "ready"} else "ready"
                        with self._monitor_lock():
                            self._airchina_monitor_needs_verification = False
                        self._set_airchina_monitor_state(
                            restore_state, "国航查询限流冷却中，请等待倒计时结束后重试",
                        )
                        summary["run_seq"] = run_seq
                        return summary
                    self._best_effort_gate_resume(gate)
                    try:
                        after_resume = gate.status()
                    except Exception:
                        after_resume = None
                    if after_resume and after_resume.get("paused"):
                        paused_detail = airchina_error_detail(report=gate.paused_report(after_resume))
                        summary = self._airchina_paused_skip_summary(
                            routes, {r.route_key: paused_detail for r in routes},
                        )
                        restore_state = "waiting_user" if paused_detail["error_kind"] == "verify" else (
                            prev_monitor_state if prev_monitor_state in {"waiting_user", "ready"} else "ready"
                        )
                        with self._monitor_lock():
                            self._airchina_monitor_needs_verification = restore_state == "waiting_user"
                        self._set_airchina_monitor_state(restore_state, paused_detail["message"])
                        summary["run_seq"] = run_seq
                        return summary

                with self._monitor_lock():
                    stored_monitor_state = str(self._airchina_monitor_state.get("state") or "closed")
                pool_state = str(self._airchina_formal_pool_snapshot().get("state") or "")
                if stored_monitor_state in {"closed", "error"} or (
                    stored_monitor_state in {"waiting_user", "ready"} and pool_state == "closed"
                ):
                    self._open_airchina_monitor_session(route_key=keys[0] if keys else None)
                with self._monitor_lock():
                    run_state = str(self._airchina_monitor_state.get("state") or "ready")
                self._set_airchina_monitor_state(run_state, "正在后台重查国航航线…")
                summary = await self._query_routes(
                    routes, provider_filter="airchina", monitor_session=True,
                )
                summary["run_seq"] = run_seq
                return summary
            except Exception as exc:
                summary = self._finish_with_setup_error(exc)
                summary["run_seq"] = run_seq
                return summary
            finally:
                if manage_active:
                    self._set_airchina_monitor_active(False)
                self._reconcile_airchina_monitor_after_run()

    def run_airchina_monitor_continue_blocking(
        self,
        route_keys: list[str],
        *,
        lease=None,
        run_seq: int | None = None,
        manage_active: bool = True,
    ) -> dict[str, Any]:
        return asyncio.run(self.run_airchina_monitor_continue(
            route_keys, lease=lease, run_seq=run_seq, manage_active=manage_active,
        ))

    async def _query_airchina_provider_routes(
        self,
        config: AppConfig,
        targets: list[tuple[RouteQuery, str, Any]],
        errors: list[str],
        *,
        total_targets: int,
        completed_offset: int = 0,
        saved_offset: int = 0,
        saved_pairs_seed: list[dict[str, Any]] | None = None,
        recent_successes_seed: list[dict[str, Any]] | None = None,
        recent_failures_seed: list[dict[str, Any]] | None = None,
        prior_quote_scopes: dict[tuple[str, str], tuple[dict[str, Any] | None, str | None]] | None = None,
        prior_currencies: dict[tuple[str, str], str | None] | None = None,
        monitor_session: bool = False,
    ) -> tuple[int, int, list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        from providers import airchina

        saved = 0
        completed_targets = 0
        saved_pairs: list[dict[str, Any]] = []
        recent_successes: list[dict[str, Any]] = []
        recent_failures: list[dict[str, Any]] = []

        if not monitor_session:
            # A user may have closed the window while the recovery banner was hidden.
            # Refresh stale waiting_user state without acquiring a browser lease.
            self.airchina_monitor_session_status()
            with self._monitor_lock():
                monitor_conflict = (
                    bool(getattr(self, "_airchina_monitor_query_active", False))
                    or self._airchina_monitor_state.get("state") in {"preparing", "waiting_user"}
                )
            if monitor_conflict:
                self._append_non_route_error(AIRCHINA_MONITOR_CONFLICT_ERROR)
                for route, provider_name, _cfg in targets:
                    if self._cancel_event.is_set():
                        break
                    self._sync_errors_list(errors)
                    recent_failures.append(
                        {
                            "provider": provider_name,
                            "route_key": route.route_key,
                            "route_display": getattr(route, "display_label", route.route_key),
                            "error": AIRCHINA_MONITOR_CONFLICT_ERROR,
                        }
                    )
                    recent_failures[:] = recent_failures[-8:]
                    completed_targets += 1
                    self._patch_summary(
                        running=True,
                        current_target=self._target_payload(route, provider_name),
                        current_stage="",
                        completed_targets=completed_offset + completed_targets,
                        total_targets=total_targets,
                        saved=saved_offset,
                        saved_pairs=list(saved_pairs_seed or []),
                        recent_successes=list(recent_successes_seed or []),
                        recent_failures=([*(recent_failures_seed or []), *recent_failures])[-8:],
                    )
                self._patch_summary(current_stage="")
                self._sync_errors_list(errors)
                return saved, completed_targets, saved_pairs, recent_successes, recent_failures

            try:
                gate = self.airchina_query_gate()
                gate_status = gate.status() if gate is not None else None
            except Exception:
                gate, gate_status = None, None
            if gate is not None and gate_status and gate_status.get("paused"):
                pause_reason = str(gate_status.get("pause_reason") or "")
                retry_after = max(0, _safe_int(gate_status.get("retry_after_seconds"), 0))
                if (pause_reason == "rate_limited" and retry_after <= 0) or pause_reason == "interrupted":
                    self._best_effort_gate_resume(gate)
                elif pause_reason == "rate_limited" and retry_after > 0:
                    detail = _detail(AIRCHINA_RATE_LIMIT_PAUSE_ERROR, "rate_limit", "rate_limit_wait", retry_after)
                    for route, provider_name, _cfg in targets:
                        self._record_route_error(
                            provider_name, route.route_key, detail["message"],
                            error_kind=detail["error_kind"], recovery_mode=detail["recovery_mode"],
                            retry_after_seconds=detail["retry_after_seconds"],
                        )
                        recent_failures.append(
                            {
                                "provider": provider_name,
                                "route_key": route.route_key,
                                "route_display": getattr(route, "display_label", route.route_key),
                                "error": detail["message"],
                            }
                        )
                        recent_failures[:] = recent_failures[-8:]
                        completed_targets += 1
                        self._patch_summary(
                            running=True,
                            current_target=self._target_payload(route, provider_name),
                            current_stage="",
                            completed_targets=completed_offset + completed_targets,
                            total_targets=total_targets,
                            saved=saved_offset,
                            saved_pairs=list(saved_pairs_seed or []),
                            recent_successes=list(recent_successes_seed or []),
                            recent_failures=[*(recent_failures_seed or []), *recent_failures][-8:],
                        )
                    self._patch_summary(current_stage="")
                    self._sync_errors_list(errors)
                    return saved, completed_targets, saved_pairs, recent_successes, recent_failures

        custom_pool = getattr(self, "airchina_formal_session_pool", None)
        runner = None if custom_pool is not None else self._get_airchina_formal_session_runner()
        session_mode = "persistent"
        retain_on_block = bool(monitor_session)
        entry_mode_arg = "current" if monitor_session else "form"
        batch_needs_user_action = False

        async def run_inspect(route_arg, timeout_seconds, progress_cb, entry_cb):
            kwargs = {
                "flight_no": None,
                "progress": progress_cb,
                "manual_handler": None,
                "cancel_event": self._cancel_event,
                "timeout_seconds": timeout_seconds,
                "auto_confirm_notices": True,
                "entry_mode": entry_mode_arg,
                "session_mode": session_mode,
                "entry_callback": entry_cb,
                "network_callback": None,
                "reference_cache": False,
                "retain_on_block": retain_on_block,
                "retain_verification": not monitor_session,
            }
            if custom_pool is not None:
                return await self.inspect_airchina_experiment(
                    route_arg, session_pool=custom_pool, **kwargs,
                )

            def operation(pool):
                return self.inspect_airchina_experiment(route_arg, session_pool=pool, **kwargs)

            return await asyncio.to_thread(runner.run, operation)

        self._airchina_formal_batch_active = True
        try:
            for route, provider_name, provider_cfg in targets:
                if self._cancel_event.is_set():
                    break
                stage_box = {"label": "国航：正在准备浏览器"}

                def on_progress(stage, _box=stage_box):
                    label = airchina_stage_label(stage)
                    _box["label"] = label
                    self._patch_summary(running=True, current_stage=label)

                def on_entry(evidence, _cb=on_progress):
                    if isinstance(evidence, dict):
                        _cb(evidence.get("stage"))

                self._patch_summary(
                    running=True,
                    current_target=self._target_payload(route, provider_name),
                    current_stage=stage_box["label"],
                    completed_targets=completed_offset + completed_targets,
                    total_targets=total_targets,
                    saved=saved_offset + saved,
                    saved_pairs=[*(saved_pairs_seed or []), *saved_pairs],
                    recent_successes=([*(recent_successes_seed or []), *recent_successes])[-8:],
                    recent_failures=([*(recent_failures_seed or []), *recent_failures])[-8:],
                )
                failure_detail: dict[str, Any] | None = None
                try:
                    timeout_seconds = max(
                        120.0,
                        min(240.0, self._provider_query_timeout_seconds(config, provider_cfg, backend_override="chrome")),
                    )
                    report = await run_inspect(route, timeout_seconds, on_progress, on_entry)
                    report = report if isinstance(report, dict) else {}
                    policy = report.get("query_policy") if isinstance(report.get("query_policy"), dict) else {}
                    if policy.get("source") == "cache" or report.get("state") not in AIRCHINA_SUCCESS_STATES:
                        failure_detail = airchina_error_detail(report=report)
                    else:
                        outcome = airchina.outcome_from_inspection_report(route, report)
                        raw_payload = dict(outcome.extra_payload)
                        raw_payload.setdefault("search_url", outcome.final_url)
                        raw_payload.setdefault("final_url", outcome.final_url)
                        raw_payload.setdefault("title", outcome.title)
                        raw_payload.setdefault("browser_backend", "chrome")
                        raw_payload.setdefault(
                            "best_offer",
                            {
                                "price": outcome.price,
                                "departure_time": outcome.departure_time,
                                "row_text": outcome.row_text,
                            },
                        )
                        raw_payload.setdefault("flight_details", outcome.flight_details)
                        prior_terms, prior_kind = resolve_prior_quote_scope(
                            self.repository, provider_name, route.route_key, prior_quote_scopes,
                        )
                        snapshot_result = ProviderSnapshotResult(
                            provider=provider_name,
                            price=outcome.price,
                            currency="CNY",
                            observed_at=airchina_report_observed_at(report, self.repository.now_iso()),
                            notes=[outcome.title] if outcome.title else [],
                            raw_payload=raw_payload,
                        )
                        self._insert_snapshot(route, snapshot_result)
                        self._clear_route_error(provider_name, route.route_key)
                        saved += 1
                        terms_value = outcome.extra_payload.get("quote_terms")
                        kind_value = raw_payload.get("price_kind")
                        saved_pair = {
                            "provider": provider_name,
                            "route_key": route.route_key,
                            "price": outcome.price,
                            "currency": snapshot_result.currency,
                            "observed_at": snapshot_result.observed_at,
                            "quote_terms": dict(terms_value) if isinstance(terms_value, dict) else None,
                            "price_kind": kind_value if isinstance(kind_value, str) else "starting_fare",
                            "prior_quote_terms": prior_terms,
                            "prior_price_kind": prior_kind,
                            "prior_currency": (
                                prior_currencies.get((route.route_key, provider_name))
                                if prior_currencies is not None else None
                            ),
                        }
                        saved_pairs.append(saved_pair)
                        recent_successes.append(
                            {
                                "provider": provider_name,
                                "route_key": route.route_key,
                                "route_display": getattr(route, "display_label", route.route_key),
                                "price": outcome.price,
                                "currency": "CNY",
                                "observed_at": snapshot_result.observed_at,
                                "quote_terms": dict(terms_value) if isinstance(terms_value, dict) else None,
                                "price_kind": kind_value if isinstance(kind_value, str) else "starting_fare",
                            }
                        )
                        recent_successes[:] = recent_successes[-8:]
                        logging.info(
                            "saved Air China snapshot route=%s price=%s (tax_excluded)",
                            route.route_key,
                            outcome.price,
                        )
                except asyncio.CancelledError:
                    if self._cancel_event.is_set():
                        break
                    raise
                except Exception as exc:
                    failure_detail = airchina_error_detail(exc=exc)

                if failure_detail is not None:
                    self._record_route_error(
                        provider_name, route.route_key, failure_detail["message"],
                        error_kind=failure_detail["error_kind"],
                        recovery_mode=failure_detail["recovery_mode"],
                        retry_after_seconds=failure_detail["retry_after_seconds"],
                    )
                    if failure_detail["recovery_mode"] == "verify_in_session":
                        batch_needs_user_action = True
                    recent_failures.append(
                        {
                            "provider": provider_name,
                            "route_key": route.route_key,
                            "route_display": getattr(route, "display_label", route.route_key),
                            "error": failure_detail["message"],
                        }
                    )
                    recent_failures[:] = recent_failures[-8:]
                    logging.error(
                        "provider=%s route=%s failed: %s (%s)",
                        provider_name, route.route_key, failure_detail["message"], failure_detail["error_kind"],
                    )
                self._sync_errors_list(errors)
                completed_targets += 1
                self._patch_summary(
                    running=True,
                    current_target=self._target_payload(route, provider_name),
                    current_stage=stage_box["label"],
                    completed_targets=completed_offset + completed_targets,
                    total_targets=total_targets,
                    saved=saved_offset + saved,
                    saved_pairs=[*(saved_pairs_seed or []), *saved_pairs],
                    recent_successes=([*(recent_successes_seed or []), *recent_successes])[-8:],
                    recent_failures=([*(recent_failures_seed or []), *recent_failures])[-8:],
                )
        finally:
            self._airchina_formal_batch_active = False
            with self._monitor_lock():
                self._airchina_monitor_needs_verification = batch_needs_user_action
            self._patch_summary(current_stage="")
            if monitor_session:
                self._reconcile_airchina_monitor_after_run()
            elif batch_needs_user_action and not self._cancel_event.is_set():
                snapshot = self._airchina_formal_pool_snapshot()
                if (snapshot.get("state") == "retained"
                        and snapshot.get("retention_reason") == "awaiting_manual_verification"):
                    self._set_airchina_monitor_state(
                        "waiting_user", "已保留国航原窗口，请手动完成安全验证，再继续查询",
                    )
        return saved, completed_targets, saved_pairs, recent_successes, recent_failures
