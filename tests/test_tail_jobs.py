import json
import tempfile
import threading
import time
import unittest
from pathlib import Path

from core.data_storage import PriceRepository
from tail.tail_jobs import TailDiscoveryJobManager


class TailJobManagerTests(unittest.TestCase):
    def test_cancel_marks_running_job(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repo = PriceRepository(Path(tmp_dir) / "jobs.db")
            repo.initialize()
            release = threading.Event()

            def runner(payload, progress_callback=None, cancel_checker=None):
                self.assertTrue(cancel_checker is not None)
                release.wait(timeout=2)
                return {
                    "running": False,
                    "saved": 0,
                    "errors": [],
                    "cancelled": bool(cancel_checker and cancel_checker()),
                    "progress": {"stage": "finished", "message": "done"},
                }

            manager = TailDiscoveryJobManager(runner, repo)
            job = manager.submit({"origin": "BJS"})
            cancelled = manager.cancel(job["job_id"])
            release.set()
            for _ in range(60):
                current = manager.get(job["job_id"])
                if current["status"] in {"finished", "cancelled", "failed"} and (current.get("result") is not None or current["status"] == "failed"):
                    break
                time.sleep(0.05)

            self.assertIn(cancelled["status"], {"cancelling", "cancelled", "finished"})
            persisted = repo.fetch_tail_discovery_job(job["job_id"])
            self.assertIsNotNone(persisted)

    def test_recent_jobs_are_persisted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repo = PriceRepository(Path(tmp_dir) / "jobs.db")
            repo.initialize()

            def runner(payload, progress_callback=None, cancel_checker=None):
                return {"running": False, "saved": 0, "errors": []}

            manager = TailDiscoveryJobManager(runner, repo)
            job = manager.submit({"origin": "BJS"})
            for _ in range(60):
                current = manager.get(job["job_id"])
                if current["status"] in {"finished", "cancelled", "failed"} and (current.get("result") is not None or current["status"] == "failed"):
                    break
                time.sleep(0.05)
            recent = manager.list_recent(limit=5)

            self.assertTrue(any(item["job_id"] == job["job_id"] for item in recent))

    def test_needs_verification_result_is_not_marked_finished(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repo = PriceRepository(Path(tmp_dir) / "jobs.db")
            repo.initialize()

            def runner(payload, progress_callback=None, cancel_checker=None):
                return {
                    "running": False,
                    "saved": 0,
                    "errors": ["verification detected"],
                    "progress": {"stage": "needs_verification", "message": "verify"},
                }

            manager = TailDiscoveryJobManager(runner, repo)
            job = manager.submit({"origin": "BJS"})
            for _ in range(60):
                current = manager.get(job["job_id"])
                if current["status"] == "needs_verification" and current.get("result") is not None:
                    break
                time.sleep(0.05)

            current = manager.get(job["job_id"])
            self.assertEqual(current["status"], "needs_verification")
            self.assertIsNone(current.get("finished_at"))

    def test_running_progress_clears_stale_needs_verification_status(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repo = PriceRepository(Path(tmp_dir) / "jobs.db")
            repo.initialize()
            manager = TailDiscoveryJobManager(lambda payload: {}, repo)
            job = {
                "job_id": "job1",
                "status": "needs_verification",
                "created_at": "2026-05-18T00:00:00Z",
                "updated_at": "2026-05-18T00:00:00Z",
                "payload": {},
                "progress": {},
                "result": None,
                "error": None,
            }
            manager._jobs[job["job_id"]] = job
            callback = manager._progress_callback(job["job_id"])
            callback({"stage": "running", "message": "cooldown"})

            current = manager.get(job["job_id"])
            self.assertEqual(current["status"], "running")
            self.assertEqual(current["progress"]["message"], "cooldown")

    def test_persisted_needs_verification_is_interrupted_after_restart(self) -> None:
        job = TailDiscoveryJobManager._normalize_persisted_job(
            {
                "job_id": "job1",
                "status": "needs_verification",
                "progress": {"stage": "needs_verification", "message": "verify"},
            }
        )

        self.assertEqual(job["status"], "interrupted")
        self.assertEqual(job["progress"]["stage"], "interrupted")
        self.assertIn("可继续任务", job["progress"]["message"])

    def test_terminal_persisted_job_resets_running_queue_items(self) -> None:
        job = TailDiscoveryJobManager._normalize_persisted_job(
            {
                "job_id": "job1",
                "status": "cancelled",
                "progress": {
                    "queue_items": [
                        {"destination": "BKK", "status": "running"},
                        {"destination": "SIN", "status": "matched"},
                    ],
                    "queue": {
                        "items": [
                            {"destination": "KUL", "status": "running"},
                            {"destination": "HKT", "status": "no_match"},
                        ],
                        "counts": {"running": 1, "no_match": 1},
                    },
                    "diagnostics": {
                        "items": [
                            {"code": "failed", "label": "failed"},
                        ],
                    },
                },
            }
        )

        self.assertEqual(job["progress"]["queue_items"][0]["status"], "cancelled_before_query")
        self.assertEqual(job["progress"]["queue"]["items"][0]["status"], "cancelled_before_query")
        self.assertEqual(job["progress"]["queue"]["running"], 0)
        self.assertEqual(job["progress"]["queue"]["cancelled_before_query"], 1)
        self.assertEqual(job["progress"]["queue"]["no_match"], 1)
        self.assertNotIn("counts", job["progress"]["diagnostics"])

    def test_in_memory_job_responses_are_sanitized_like_persisted_jobs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repo = PriceRepository(Path(tmp_dir) / "jobs.db")
            repo.initialize()

            def runner(payload, progress_callback=None, cancel_checker=None):
                return {
                    "running": False,
                    "result": {
                        "message": "https://x.test/callback?token=RESULT_SECRET",
                        "token": "DIRECT_SECRET",
                    },
                    "progress": {"stage": "finished", "message": "password=PROGRESS_SECRET"},
                    "errors": [],
                }

            manager = TailDiscoveryJobManager(runner, repo)
            submitted = manager.submit({
                "origin": "BJS",
                "callback": "https://x.test/?token=PAYLOAD_SECRET",
            })
            for _ in range(60):
                current = manager.get(submitted["job_id"])
                if current["status"] in {"finished", "failed", "cancelled"} and (current.get("result") is not None or current["status"] == "failed"):
                    break
                time.sleep(0.05)

            rendered = json.dumps(manager.list_recent(limit=5))
            self.assertNotIn("RESULT_SECRET", rendered)
            self.assertNotIn("DIRECT_SECRET", rendered)
            self.assertNotIn("PROGRESS_SECRET", rendered)
            self.assertNotIn("PAYLOAD_SECRET", rendered)

    def test_skip_cooldown_requires_cooling_and_scopes_batch_provider(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repo = PriceRepository(Path(tmp_dir) / "jobs.db")
            repo.initialize()
            release = threading.Event()

            def runner(payload, progress_callback=None, cancel_checker=None):
                release.wait(timeout=3)
                return {"running": False, "saved": 0, "errors": []}

            manager = TailDiscoveryJobManager(runner, repo)
            try:
                job = manager.submit({"origin": "BJS"})
                job_id = job["job_id"]
                ignored = manager.request_skip_cooldown(job_id)
                self.assertTrue(ignored["skip_ignored"])
                self.assertFalse(manager._is_skip_cooldown_requested(job_id))

                manager._update(job_id, status="running", progress={
                    "cooling": True, "cooldown_until": "2099-01-01T00:01:00+00:00",
                })
                skipped = manager.request_skip_cooldown(job_id)
                self.assertFalse(skipped["skip_ignored"])
                self.assertTrue(manager._is_skip_cooldown_requested(job_id))
                self.assertTrue(manager._is_skip_cooldown_requested(job_id, "ctrip"))

                manager._jobs[job_id]["progress"] = {
                    "children": [
                        {"provider": "ctrip", "status": "running", "progress": {"cooling": True, "cooldown_until": "2099-01-01T00:01:00+00:00"}},
                        {"provider": "feizhu", "status": "running", "progress": {"cooling": False}},
                    ],
                }
                manager._cooldown_skips.clear()
                ignored_provider = manager.request_skip_cooldown(job_id, provider="feizhu")
                self.assertTrue(ignored_provider["skip_ignored"])
                self.assertFalse(manager._is_skip_cooldown_requested(job_id, "feizhu"))
                manager.request_skip_cooldown(job_id, provider="ctrip")
                self.assertTrue(manager._is_skip_cooldown_requested(job_id, "ctrip"))
                self.assertFalse(manager._is_skip_cooldown_requested(job_id, "feizhu"))
                self.assertNotIn("skip_cooldown_until", manager.get(job_id))

                with self.assertRaises(KeyError):
                    manager.request_skip_cooldown("missing-job")
                manager._update(job_id, status="cancelled")
                self.assertTrue(manager.request_skip_cooldown(job_id)["skip_ignored"])
            finally:
                release.set()
                for _ in range(60):
                    current = manager.get(job_id)
                    if current["status"] in {"finished", "failed", "cancelled"} and (current.get("result") is not None or current["status"] == "failed"):
                        break
                    time.sleep(0.02)

    def test_runner_cooldown_skip_checker_forwards_provider_scope(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repo = PriceRepository(Path(tmp_dir) / "jobs.db")
            repo.initialize()
            ready = threading.Event()
            done = threading.Event()
            observed = {}

            def runner(payload, progress_callback=None, cancel_checker=None, verification_continue_checker=None,
                       *, cooldown_skip_checker=None):
                self.assertIsNotNone(cooldown_skip_checker)
                progress_callback({"stage": "running", "cooling": True, "cooldown_until": "2099-01-01T00:01:00+00:00",
                                   "children": [{"provider": "ctrip", "status": "running",
                                                 "progress": {"cooling": True, "cooldown_until": "2099-01-01T00:01:00+00:00"}}]})
                ready.set()
                done.wait(timeout=3)
                observed["ctrip"] = cooldown_skip_checker("ctrip")
                observed["feizhu"] = cooldown_skip_checker("feizhu")
                return {"running": False, "saved": 0, "errors": [], "progress": {"stage": "finished"}}

            manager = TailDiscoveryJobManager(runner, repo)
            job = manager.submit({"origin": "BJS", "provider": "both"})
            job_id = job["job_id"]
            self.assertTrue(ready.wait(timeout=3))
            try:
                manager.request_skip_cooldown(job_id, provider="ctrip")
            finally:
                done.set()
            for _ in range(60):
                current = manager.get(job_id)
                if current["status"] in {"finished", "failed", "cancelled"} and (current.get("result") is not None or current["status"] == "failed"):
                    break
                time.sleep(0.02)
            self.assertEqual({"ctrip": True, "feizhu": False}, observed)

    def test_recheck_jobs_never_become_latest_or_recent_main_tasks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repo = PriceRepository(Path(tmp_dir) / "jobs.db")
            repo.initialize()

            def runner(payload, progress_callback=None, cancel_checker=None):
                return {"running": False, "saved": 1, "errors": [], "progress": {"stage": "finished"}}

            manager = TailDiscoveryJobManager(runner, repo)

            def settle(job_id):
                for _ in range(60):
                    current = manager.get(job_id)
                    if current["status"] in {"finished", "failed", "cancelled"} and current.get("result") is not None:
                        return
                    time.sleep(0.02)
                self.fail(f"job {job_id} did not settle")

            main_job = manager.submit({"origin": "BJS", "mode": "explore"})
            settle(main_job["job_id"])
            recheck_job = manager.submit({"origin": "BJS", "mode": "recheck", "source_result_id": 1})
            settle(recheck_job["job_id"])

            self.assertEqual(main_job["job_id"], manager.latest()["job_id"])
            self.assertEqual([main_job["job_id"]], [j["job_id"] for j in manager.list_recent(limit=10)])
            self.assertEqual(recheck_job["job_id"], manager.get(recheck_job["job_id"])["job_id"])

            with manager._lock:
                manager._jobs.clear()
            self.assertEqual(main_job["job_id"], manager.latest()["job_id"])
            self.assertEqual([main_job["job_id"]], [j["job_id"] for j in manager.list_recent(limit=10)])


if __name__ == "__main__":
    unittest.main()
