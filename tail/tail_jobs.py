import logging
import inspect
import threading
import time
import uuid
from copy import deepcopy
from collections import Counter
from datetime import datetime, timezone
from typing import Any, Callable

from core.data_storage import PriceRepository
from providers.response_capture import sanitize_payload_urls, sanitize_sensitive_text
from services.execution_coordinator import ExecutionLease


LOGGER = logging.getLogger(__name__)


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _queue_counts(items: list[Any]) -> dict[str, int]:
    return dict(
        Counter(
            str(item.get("status") or "pending")
            for item in items
            if isinstance(item, dict) and "status" in item
        )
    )


def _normalize_terminal_queue_payload(value: Any) -> Any:
    if isinstance(value, list):
        return [_normalize_terminal_queue_payload(item) for item in value]
    if not isinstance(value, dict):
        return value

    normalized = {key: _normalize_terminal_queue_payload(item) for key, item in value.items()}
    if normalized.get("status") == "running":
        normalized["status"] = "cancelled_before_query"

    items = normalized.get("items")
    if isinstance(items, list):
        counts = _queue_counts(items)
        if counts:
            normalized["counts"] = counts
            normalized["running"] = counts.get("running", 0)
            normalized["pending"] = counts.get("pending", 0)
            for status, count in counts.items():
                normalized[status] = count
    return normalized


class TailDiscoveryJobManager:
    """Small in-process job manager for long-running tail discovery runs."""

    ACTIVE_STATUSES = {"queued", "running", "needs_verification", "cancelling"}
    TERMINAL_STATUSES = {"finished", "failed", "cancelled", "interrupted", "paused", "partial"}
    MAX_RETAINED_TERMINAL_JOBS = 50

    def __init__(
        self,
        runner: Callable[
            [
                dict[str, Any],
                Callable[[dict[str, Any]], None] | None,
                Callable[[], bool] | None,
                Callable[[], bool] | None,
            ],
            dict[str, Any],
        ],
        repository: PriceRepository,
    ) -> None:
        self._runner = runner
        self._repository = repository
        self._lock = threading.Lock()
        self._jobs: dict[str, dict[str, Any]] = {}
        self._cooldown_skips: dict[str, tuple[float, str]] = {}

    @staticmethod
    def _safe_job(job: dict[str, Any] | None) -> dict[str, Any] | None:
        return sanitize_payload_urls(deepcopy(job)) if job else job

    def submit(self, payload: dict[str, Any], *, lease: ExecutionLease | None = None) -> dict[str, Any]:
        payload = sanitize_payload_urls(dict(payload))
        job_id = uuid.uuid4().hex[:12]
        job = {
            "job_id": job_id,
            "status": "queued",
            "created_at": now_iso(),
            "updated_at": now_iso(),
            "payload": payload,
            "progress": {
                "stage": "queued",
                "message": "任务已创建，等待后台开始查询。",
                "attempted": 0,
                "matched": 0,
                "failed": 0,
                "no_match": 0,
                "pending": 0,
            },
            "result": None,
            "error": None,
            "cancel_requested": False,
            "continue_requested": False,
        }
        with self._lock:
            if any(item.get("status") in {"queued", "running", "needs_verification", "cancelling"}
                   for item in self._jobs.values()):
                raise RuntimeError("A tail discovery job is already active.")
            self._jobs[job_id] = job
            try:
                self._persist(job)
            except Exception:
                self._jobs.pop(job_id, None)
                raise

        worker = threading.Thread(target=self._run_job, args=(job_id, payload, lease), daemon=True)
        try:
            worker.start()
        except BaseException:
            if lease is not None:
                lease.release()
            raise
        return self.get(job_id)

    def get(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                persisted = self._repository.fetch_tail_discovery_job(job_id)
                if persisted:
                    return self._safe_job(self._normalize_persisted_job(persisted) or persisted)
                raise KeyError(job_id)
            return self._safe_job(job)

    def latest(self) -> dict[str, Any] | None:
        with self._lock:
            main_jobs = [job for job in self._jobs.values() if (job.get("payload") or {}).get("mode") != "recheck"]
            if not main_jobs:
                return self._safe_job(
                    self._normalize_persisted_job(self._repository.latest_tail_discovery_job())
                )
            # Timestamps have one-second precision. A retry/dual submission in
            # the same second must not restore an older completed task and
            # unlock the UI while the new parent is still active.
            _, latest_job = max(enumerate(main_jobs), key=lambda pair: (
                pair[1].get("status") in {"queued", "running", "needs_verification", "cancelling"},
                str(pair[1].get("created_at") or ""), pair[0],
            ))
            return self._safe_job(latest_job)

    def list_recent(self, limit: int = 20) -> list[dict[str, Any]]:
        persisted = [
            self._normalize_persisted_job(item) or item
            for item in self._repository.fetch_tail_discovery_jobs(limit=limit)
        ]
        with self._lock:
            merged = {
                str(item.get("job_id")): item for item in persisted
                if item.get("job_id") and (item.get("payload") or {}).get("mode") != "recheck"
            }
            for job in self._jobs.values():
                if (job.get("payload") or {}).get("mode") != "recheck":
                    merged[str(job.get("job_id"))] = dict(job)
        items = sorted(
            merged.values(),
            key=lambda item: str(item.get("updated_at") or item.get("created_at") or ""),
            reverse=True,
        )[: max(1, min(int(limit), 100))]
        return [self._safe_job(item) for item in items]

    def cancel(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                persisted = self._repository.fetch_tail_discovery_job(job_id)
                if not persisted:
                    raise KeyError(job_id)
                return self._safe_job(self._normalize_persisted_job(persisted) or persisted)
            if job.get("status") in {"finished", "failed", "cancelled", "interrupted", "paused", "partial"}:
                return self._safe_job(job)
            progress = dict(job.get("progress") or {})
            progress["stage"] = "cancelling"
            progress["message"] = "已请求取消；当前目的地结束后会停止。"
            job["cancel_requested"] = True
            job["status"] = "cancelling"
            job["progress"] = progress
            job["updated_at"] = now_iso()
            self._persist(job)
            return self._safe_job(job)

    def continue_after_verification(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                persisted = self._repository.fetch_tail_discovery_job(job_id)
                if not persisted:
                    raise KeyError(job_id)
                raise ValueError("This task is no longer active; please retry the verification candidate.")
            if job.get("status") not in {"running", "needs_verification"}:
                return self._safe_job(job)
            progress = dict(job.get("progress") or {})
            progress["stage"] = "verification_continued"
            progress["message"] = "已收到继续指令，正在恢复携程甩尾查询。"
            job["continue_requested"] = True
            job["status"] = "running"
            job["progress"] = progress
            job["updated_at"] = now_iso()
            self._persist(job)
            return self._safe_job(job)

    def request_skip_cooldown(self, job_id: str, provider: str | None = None) -> dict[str, Any]:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                raise KeyError(job_id)
            if job.get("status") not in {"queued", "running"}:
                return {**self._safe_job(job), "skip_ignored": True, "skip_message": "任务已结束或正在停止，无需跳过冷却。"}
            progress = job.get("progress") or {}
            children = progress.get("children") or (job.get("result") or {}).get("children") or []
            target_provider = str(provider or "").strip()
            if children:
                matching = [c for c in children if not target_provider or c.get("provider") == target_provider]
                cooling_rows = [
                    c for c in matching
                    if c.get("status") == "running"
                    and (c.get("progress") or {}).get("cooling")
                    and (c.get("progress") or {}).get("cooldown_until")
                ]
                if not cooling_rows:
                    return {**self._safe_job(job), "skip_ignored": True, "skip_message": "冷却刚好结束，正在继续查询。"}
                scoped_provider = str(cooling_rows[0].get("provider") or target_provider)
            else:
                if not (progress.get("cooling") and progress.get("cooldown_until")):
                    return {**self._safe_job(job), "skip_ignored": True, "skip_message": "冷却刚好结束，正在继续查询。"}
                scoped_provider = ""
            self._cooldown_skips[job_id] = (time.monotonic() + 3.0, scoped_provider)
            return {**self._safe_job(job), "skip_ignored": False}

    @staticmethod
    def _normalize_persisted_job(job: dict[str, Any] | None) -> dict[str, Any] | None:
        if not job:
            return None
        if job.get("status") in {"queued", "running", "needs_verification", "cancelling"}:
            job = dict(job)
            job["status"] = "interrupted"
            progress = dict(job.get("progress") or {})
            progress["stage"] = "interrupted"
            progress["message"] = "服务曾重启，浏览器已关闭；可继续任务，已完成结果保留。"
            for child in progress.get("children") or []:
                if child.get("status") in {"queued", "running", "needs_verification", "cancelling"}:
                    child["status"] = "interrupted"
            job["progress"] = progress
        if job.get("status") in {"finished", "failed", "cancelled", "interrupted", "paused", "partial"}:
            job = dict(job)
            job = _normalize_terminal_queue_payload(job)
        return sanitize_payload_urls(job)

    def _update(self, job_id: str, **changes: Any) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return
            if job.get("cancel_requested") and changes.get("status") in {"running", "needs_verification"}:
                changes["status"] = "cancelling"
            changes = sanitize_payload_urls(changes)
            job.update(changes)
            job["updated_at"] = now_iso()
            self._persist(job)
            if job.get("status") in self.TERMINAL_STATUSES:
                self._prune_terminal_jobs()

    def _prune_terminal_jobs(self) -> None:
        terminal = [
            (index, item)
            for index, item in enumerate(self._jobs.values())
            if item.get("status") in self.TERMINAL_STATUSES
        ]
        if len(terminal) <= self.MAX_RETAINED_TERMINAL_JOBS:
            return
        terminal.sort(key=lambda pair: (str(pair[1].get("updated_at") or ""), pair[0]), reverse=True)
        for _, stale in terminal[self.MAX_RETAINED_TERMINAL_JOBS:]:
            self._jobs.pop(str(stale.get("job_id")), None)

    def cancel_active(self) -> None:
        with self._lock:
            for job in self._jobs.values():
                if job.get("status") not in self.ACTIVE_STATUSES:
                    continue
                job["cancel_requested"] = True
                job["status"] = "cancelling"
                progress = dict(job.get("progress") or {})
                progress["stage"] = "cancelling"
                progress["message"] = "服务正在关闭，已请求停止后台查询。"
                job["progress"] = progress
                job["updated_at"] = now_iso()
                try:
                    self._persist(job)
                except Exception:
                    LOGGER.warning("failed to persist shutdown cancellation", exc_info=True)

    def _persist(self, job: dict[str, Any]) -> None:
        try:
            self._repository.upsert_tail_discovery_job(job)
        except Exception:
            LOGGER.exception("failed to persist tail discovery job: %s", job.get("job_id"))
            raise

    def _progress_callback(self, job_id: str) -> Callable[[dict[str, Any]], None]:
        def callback(progress: dict[str, Any]) -> None:
            changes: dict[str, Any] = {"progress": progress}
            if progress.get("stage") == "needs_verification":
                changes["status"] = "needs_verification"
            elif progress.get("stage") == "verification_continued":
                changes["status"] = "running"
            elif progress.get("stage") in {"starting", "running"}:
                changes["status"] = "running"
            self._update(job_id, **changes)

        return callback

    def _is_cancel_requested(self, job_id: str) -> bool:
        with self._lock:
            return bool((self._jobs.get(job_id) or {}).get("cancel_requested"))

    def _consume_continue_requested(self, job_id: str) -> bool:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job or not job.get("continue_requested"):
                return False
            job["continue_requested"] = False
            self._persist(job)
            return True

    def _is_skip_cooldown_requested(self, job_id: str, provider: str | None = None) -> bool:
        with self._lock:
            entry = self._cooldown_skips.get(job_id)
            if not entry:
                return False
            expires_at, scoped_provider = entry
            if time.monotonic() >= expires_at:
                self._cooldown_skips.pop(job_id, None)
                return False
            if scoped_provider and provider and scoped_provider != provider:
                return False
            return True

    def _run_job(self, job_id: str, payload: dict[str, Any], lease: ExecutionLease | None = None) -> None:
        self._update(
            job_id,
            status="running",
            started_at=now_iso(),
            progress={
                "stage": "starting",
                "message": "后台查询已启动。",
                "attempted": 0,
                "matched": 0,
                "failed": 0,
                "no_match": 0,
                "pending": 0,
            },
        )
        try:
            runner_payload = dict(payload)
            runner_payload["_job_id"] = job_id
            runner_args = [
                runner_payload,
                self._progress_callback(job_id),
                lambda: self._is_cancel_requested(job_id),
                lambda: self._consume_continue_requested(job_id),
            ]
            runner_kwargs: dict[str, Any] = {}
            try:
                signature = inspect.signature(self._runner)
                parameters = list(signature.parameters.values())
                accepts_varargs = any(item.kind == inspect.Parameter.VAR_POSITIONAL for item in parameters)
                positional = [
                    item for item in parameters
                    if item.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
                ]
                max_args = 4 if accepts_varargs else len(positional)
                has_var_kw = any(item.kind == inspect.Parameter.VAR_KEYWORD for item in parameters)
                if lease is not None and ("lease" in signature.parameters or has_var_kw):
                    runner_kwargs["lease"] = lease
                if "cooldown_skip_checker" in signature.parameters or has_var_kw:
                    runner_kwargs["cooldown_skip_checker"] = lambda provider=None: self._is_skip_cooldown_requested(job_id, provider)
            except Exception:
                max_args = 4
            result = self._runner(*runner_args[:max_args], **runner_kwargs)
            progress = result.get("progress") or result.get("report") or {
                "stage": "finished",
                "message": "任务结束。",
                "attempted": 0,
                "matched": 0,
                "failed": len(result.get("errors") or []),
                "no_match": 0,
                "pending": 0,
            }
            final_status = "cancelled" if result.get("cancelled") else "finished"
            if result.get("stop_reason") and not result.get("cancelled"):
                final_status = "paused"
                progress = {**progress, "stage": "paused",
                            "message": f"任务已停止：{result['stop_reason']}；可继续未完成项。"}
            if final_status != "cancelled" and (
                progress.get("stage") == "needs_verification" or result.get("needs_verification")
            ):
                final_status = "needs_verification"
            if final_status == "cancelled":
                progress = dict(progress)
                progress["stage"] = "cancelled"
                progress["message"] = "任务已取消，已保留取消前完成的结果。"
            if payload.get("provider") == "both" and result.get("terminal_status") in {
                "finished", "failed", "partial", "paused", "cancelled",
            }:
                final_status = result["terminal_status"]
            self._update(
                job_id,
                status=final_status,
                finished_at=None if final_status == "needs_verification" else now_iso(),
                result=result,
                progress=progress,
            )
        except Exception as exc:
            safe_error = sanitize_sensitive_text(exc)
            LOGGER.error("tail discovery job failed: %s: %s", job_id, safe_error)
            self._update(
                job_id,
                status="failed",
                finished_at=now_iso(),
                error=safe_error,
                progress={
                    "stage": "failed",
                    "message": safe_error,
                },
            )
        finally:
            if lease is not None:
                lease.release()
