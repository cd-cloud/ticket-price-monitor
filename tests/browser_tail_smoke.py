"""Optional offline browser smoke: system Chrome, mocked API, no provider traffic.
Usage: python tests/browser_tail_smoke.py --output-dir /absolute/path
"""
from __future__ import annotations
import argparse
import asyncio
import json
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from fastapi.testclient import TestClient
from playwright.async_api import async_playwright
from web.web_ui import create_app
from core.data_storage import PriceRepository
from tail.tail_quotes import annotate_quote, apply_baselines
from tail.tail_discovery_service import validate_tail_results_for_run
from test_tail_improvements import quote, known_terms
from test_web_ui_validation import write_config


async def run(output: Path):
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        config = root / "config.json"
        write_config(config)
        client = TestClient(create_app(str(config)))
        repo = PriceRepository(root / "runtime" / "test.db")
        repo.initialize()
        ids = []
        for index, destination in enumerate(["CAN", "SZX", "KMG", "XMN"]):
            item = quote(destination, price=700 + 20 * index, provider="ctrip")
            item["raw_payload"]["quote_terms"] = known_terms()
            item, = validate_tail_results_for_run([item], origin="BJS", transfer="SHA", departure_date=item["departure_date"], preferred_airlines=[], cabin="economy")[0]
            annotate_quote(item)
            apply_baselines([item], {"price": 1000, "observed_at": item["observed_at"], "quote_terms": known_terms()})
            ids.append(repo.insert_tail_discovery_result(item))
        old = quote("CAN", price=500, time="02:00", flight="CA1002", provider="ctrip")
        old["observed_at"] = "2020-01-01T00:00:00+00:00"
        old["raw_payload"]["recheck_outcome"] = {"status": "inconclusive"}
        annotate_quote(old)
        repo.insert_tail_discovery_result(old)
        repo.upsert_tail_discovery_job({"job_id": "offline-demo", "status": "paused", "payload": {"origin":"BJS", "transfer":"SHA", "departure_date":"2027-06-20", "provider":"ctrip"},
            "progress": {"message": "已达到城市查询预算，可继续未完成项。", "attempted": 4, "matched": 4, "saved":4,
                "candidate_policy": {"ranking": "contextual_history_v1", "provider_calls": {"used": 4, "limit": 20},
                    "next_candidates": [{"destination": "CAN", "reasons": ["近期有条件相近的有效联程证据", "耗时采用历史估计"]}]}}})
        with repo.connect() as conn:
            conn.execute("INSERT INTO tail_candidate_checkpoints (job_id,destination,fingerprint,status,attempt,result_ids,updated_at) VALUES (?,?,?,?,?,?,?)",
                         ("offline-demo", "CAN", "test", "matched", "{}", json.dumps(ids), repo.now_iso()))
        actions = []
        live = {"status":"running", "offline":False, "quote_error":False, "recheck_error":False}
        recheck = {"job_id":"recheck-mock", "status":"running", "polls":0, "rows":[]}
        dual = {"status":"running", "payload":None, "rows":None}
        schedules = []
        def dual_job():
            return {"job_id":"dual-demo", "status":dual["status"], "payload":dual["payload"],
                "progress":{"saved":5, "message":"模拟双平台进度；已完成结果分别保留", "children":[
                    {"job_id":"dual-c", "provider":"ctrip", "status":"finished", "saved":4,
                     "payload":{**(dual["payload"] or {}),"provider":"ctrip","search_scope":"candidates"},
                     "progress":{"message":"已查询候选城市"}},
                    {"job_id":"dual-f", "provider":"feizhu", "status":"running" if dual["status"] == "running" else "failed", "saved":1,
                     "payload":{**(dual["payload"] or {}),"provider":"feizhu","search_scope":"open"},
                     "error":None if dual["status"] == "running" else "模拟平台暂时不可用，已保存结果保留",
                     "progress":{"message":"已返回开放发现报价"}},
                ]}}
        def public_schedule(item):
            payload = item["payload"]
            return {"schedule_id": item["schedule_id"], "enabled": item["enabled"],
                "interval_days": item["interval_days"], "run_time": item["run_time"],
                "next_run_at": item["next_run_at"], "last_run_at": item.get("last_run_at"),
                "last_job_id": item.get("last_job_id"), "last_error": item.get("last_error"),
                "created_at": item.get("created_at"), "updated_at": item.get("updated_at"),
                "route": {"origin": payload.get("origin"), "transfer": payload.get("transfer"),
                    "departure_date": payload.get("departure_date"), "provider": payload.get("provider"),
                    "search_scope": payload.get("search_scope"), "candidates": len(payload.get("candidates") or [])},
                "last_job_status": item.get("last_job_status"), "last_job_saved": item.get("last_job_saved")}
        live_reads = []
        async with async_playwright() as p:
            browser = await p.chromium.launch(channel="chrome", headless=True)
            context = await browser.new_context(viewport={"width": 1280, "height": 1000})
            async def route_request(route):
                from urllib.parse import urlsplit, parse_qs
                url = urlsplit(route.request.url)
                # Every URL is intercepted, including any accidentally introduced third-party request.
                assert url.hostname == "127.0.0.1", f"Unexpected external request: {url.hostname}"
                if route.request.method == "DELETE" and url.path.startswith("/api/tail-discovery/schedules/"):
                    schedule_id = url.path.rsplit("/", 1)[-1]
                    schedules[:] = [item for item in schedules if item["schedule_id"] != schedule_id]
                    return await route.fulfill(status=200, json={"deleted": True, "schedule_id": schedule_id})
                if route.request.method == "POST":
                    actions.append((url.path, route.request.post_data))
                    submitted = json.loads(route.request.post_data or "{}")
                    if url.path == "/api/tail-discovery/schedules":
                        payload = submitted.get("payload") or {}
                        item = {"schedule_id": f"schedule-{len(schedules) + 1}", "enabled": True,
                            "payload": payload, "interval_days": submitted.get("interval_days", 1),
                            "run_time": submitted.get("run_time", "09:00"), "next_run_at": "2027-06-21T01:00:00Z",
                            "last_run_at": None, "last_job_id": None, "last_error": None,
                            "created_at": "2026-11-18T00:00:00Z", "updated_at": "2026-11-18T00:00:00Z"}
                        schedules.append(item)
                        return await route.fulfill(status=200, json=public_schedule(item))
                    if url.path.startswith("/api/tail-discovery/schedules/") and url.path.endswith("/enabled"):
                        schedule_id = url.path.split("/")[-2]
                        item = next(item for item in schedules if item["schedule_id"] == schedule_id)
                        item["enabled"] = bool(submitted.get("enabled"))
                        return await route.fulfill(status=200, json=public_schedule(item))
                    if live["recheck_error"] and url.path.endswith("/recheck"):
                        return await route.fulfill(status=503, json={"detail":"模拟复核失败，请稍后重试"})
                    if url.path.startswith("/api/tail-discovery/results/") and url.path.endswith("/recheck"):
                        source_rows = client.get("/api/tail-discovery/results?job_id=offline-demo").json()["results"]
                        target_id = int(url.path.rstrip("/").split("/")[-2])
                        target = next((r for r in source_rows if r["id"] == target_id), source_rows[0])
                        fresh_row = {**target, "id": max(r["id"] for r in source_rows) + 100,
                                     "price": float(target["price"]) - 25,
                                     "observed_at": "2027-06-01T00:00:00+00:00"}
                        recheck.update(status="running", polls=0, rows=[fresh_row])
                        return await route.fulfill(status=200, json={"job_id": recheck["job_id"], "status": "running"})
                    if url.path == "/api/tail-discovery/run" and submitted.get("provider") == "both":
                        dual["payload"] = submitted
                        existing = client.get("/api/tail-discovery/results?job_id=offline-demo").json()["results"]
                        extra = {**existing[0], "id":999, "provider":"feizhu", "price":650,
                                 "quote_terms":{"price_basis":"per_person"}, "baselines":{}, "savings_amount":None}
                        dual["rows"] = [*existing, extra]
                        return await route.fulfill(status=200, json=dual_job())
                    return await route.fulfill(status=200, json={"job_id": "ui-action", "status": "finished"})
                if url.path == "/api/tail-discovery/jobs/dual-demo":
                    return await route.fulfill(status=200, json=dual_job())
                if url.path == "/api/tail-discovery/jobs/ui-action":
                    return await route.fulfill(status=200, json={"job_id": "ui-action", "status": "finished"})
                if url.path == f"/api/tail-discovery/jobs/{recheck['job_id']}":
                    recheck["polls"] += 1
                    if recheck["polls"] >= 2:
                        recheck["status"] = "finished"
                    return await route.fulfill(status=200, json={"job_id": recheck["job_id"], "status": recheck["status"],
                                                                 "payload": {"provider": "ctrip", "mode": "recheck"}})
                if url.path == "/api/tail-discovery/jobs/live":
                    live_reads.append(dict(live))
                    if live["offline"]:
                        return await route.fulfill(status=503, json={"detail":"offline test"})
                    return await route.fulfill(status=200, json={
                        "job_id":"live", "status":live["status"],
                        "payload":{"origin":"BJS","transfer":"SHA","departure_date":"2027-06-20"},
                        "progress":{"saved":4,"attempted":1,"total":5,"message":"模拟查询中"}})
                if url.path == "/api/tail-discovery/schedules":
                    return await route.fulfill(status=200, json={"schedules": [public_schedule(item) for item in schedules]})
                if url.path == "/api/tail-discovery/results":
                    job_id = parse_qs(url.query).get("job_id", [""])[0]
                    if job_id == "dual-demo":
                        return await route.fulfill(status=200, json={"results":dual["rows"],"has_more":False,"next_offset":5})
                    if job_id == "ui-action":
                        return await route.fulfill(status=200, json={"results":[], "has_more":False,"next_offset":0})
                    if job_id == recheck["job_id"]:
                        return await route.fulfill(status=200, json={"results":recheck["rows"],"has_more":False,"next_offset":len(recheck["rows"])})
                    if job_id == "live":
                        if live["quote_error"]:
                            return await route.fulfill(status=503, json={"detail":"quote service offline"})
                        response = client.get("/api/tail-discovery/results?job_id=offline-demo")
                        return await route.fulfill(status=200, json=response.json())
                response = client.get(url.path + ("?" + url.query if url.query else ""))
                await route.fulfill(status=response.status_code, content_type=response.headers.get("content-type", "text/plain"), body=response.content)
            await context.route("**/*", route_request)
            page = await context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            await page.goto("http://127.0.0.1:8765/")
            await page.wait_for_function("document.querySelectorAll('.tail-result-card').length === 4")
            await page.evaluate("import('/static/app/workspace.js').then(m => m.setWorkspaceTab('tail', {persist:false}))")
            await page.locator("button[data-workspace-tab='insights']").click()
            await page.wait_for_function("document.querySelector('#logBox').textContent !== '加载中...'")
            assert (await page.locator("#logBox").inner_text()).strip()
            await page.evaluate("import('/static/app/workspace.js').then(m => m.setWorkspaceTab('tail', {persist:false}))")
            await page.wait_for_function("document.querySelector('#tailQueryEditor').open === true && document.querySelector('#tailOriginInput').value === 'BJS'")
            assert not await page.locator("#tailResultFilters").evaluate("el => el.open")
            assert not await page.locator("#tailTaskContextDetails").evaluate("el => el.open")
            assert await page.locator("button[data-tail-action='explore']").is_hidden()
            assert "2027-06-20" in await page.locator("#tailResultIdentity").inner_text()
            assert "已停止，可继续" in await page.locator("#tailTaskContextSummary").inner_text()
            assert "买到" in await page.locator(".tail-option-card").first.text_content()
            assert "只坐" in await page.locator(".tail-option-card").first.text_content()
            assert "2027-06-20" in await page.locator(".tail-option-card .tail-option-date").first.inner_text()
            assert await page.locator(".tail-decision-difference").count() == 0
            assert "航段已核对" in await page.locator(".tail-option-card").first.text_content()
            assert "ghost" in await page.locator("button[data-tail-action='resume']").get_attribute("class")
            assert await page.locator("button[data-tail-action='resume']").inner_text() == "继续此任务"
            assert "primary" in await page.locator("#tailRunBtn").get_attribute("class")
            assert await page.locator("#tailRunBtn").inner_text() == "继续此任务"
            assert await page.locator("#tailJobSummary .tail-task-action-note").is_hidden()
            assert await page.locator("#tailDraftNotice").is_hidden()
            assert await page.locator("#tailLoadTaskBtn").is_hidden(), "load-task button hidden when form already matches task"
            assert await page.locator("#tailQueryEditor").evaluate("el => el.open")
            await page.locator("#tailProviderSelect").select_option("both")
            assert await page.locator("#tailRunBtn").inner_text() == "使用新条件查询"
            assert await page.locator("#tailLoadTaskBtn").is_visible(), "load-task button appears when form differs"
            await page.locator("#tailLoadTaskBtn").click()
            assert await page.locator("#tailOriginInput").input_value() == "BJS"
            assert await page.locator("#tailTransferInput").input_value() == "SHA"
            assert await page.locator("#tailDateInput").input_value() == "2027-06-20"
            assert await page.locator("#tailProviderSelect").input_value() == "ctrip"
            assert await page.locator("#tailLoadTaskBtn").is_hidden()
            assert "primary" in await page.locator("#tailRunBtn").get_attribute("class")
            assert await page.locator("#tailRunBtn").inner_text() == "继续此任务"
            await page.locator("#tailProviderSelect").select_option("both")
            assert await page.locator("#tailRunBtn").inner_text() == "使用新条件查询"
            await page.evaluate("document.querySelector('#tailQueryEditor').open=false")
            assert await page.locator("#tailDiscoveryPanel").get_attribute("data-has-results") == "true"
            assert await page.locator("#tailDiscoveryPanel .panel-head").evaluate("el => getComputedStyle(el).marginBottom") == "8px"
            assert await page.locator("#tailJobSummary").get_attribute("data-active") == "false"
            await page.evaluate("""async () => {
                const {tailState} = await import('/static/app/store.js');
                const {renderTailJobProgress} = await import('/static/app/tail_jobs.js');
                tailState.job.selected = {...tailState.job.selected, status:'finished'};
                renderTailJobProgress(tailState.job.selected);
            }""")
            assert "ghost" in await page.locator("#tailViewResultsBtn").get_attribute("class")
            assert await page.locator("#tailViewResultsBtn").inner_text() == "查看方案 ↓"
            await page.evaluate("""async () => {
                const {tailState} = await import('/static/app/store.js');
                const {renderTailJobProgress} = await import('/static/app/tail_jobs.js');
                tailState.job.selected = {...tailState.job.selected, status:'paused'};
                renderTailJobProgress(tailState.job.selected);
            }""")
            assert "ghost" in await page.locator("#tailViewResultsBtn").get_attribute("class")
            assert "ghost" in await page.locator("button[data-tail-action='resume']").get_attribute("class")
            assert await page.locator("#tailJobSummary button.primary").count() == 0
            await page.locator("#tailViewResultsBtn").click()
            assert await page.locator("#tailResultsHeading").evaluate("el => el === document.activeElement")
            assert await page.locator(".tail-option-card").count() == 4
            assert await page.locator(".tail-overview-item").count() == 0
            cards_top = await page.locator(".tail-option-card").first.evaluate("el => el.getBoundingClientRect().top")
            assert cards_top < 900, f"flat option cards start too low: {cards_top}"
            assert await page.locator("#tailProviderSelect").input_value() == "both"
            assert not await page.locator("#tailSearchSettings").get_attribute("open")
            assert not await page.locator("#tailFilters").get_attribute("open")
            assert await page.locator("#tailAdvancedBudgets").count() == 0
            assert await page.locator("#tailProviderQuickFilter").is_hidden()
            assert await page.evaluate("import('/static/app/tail_form.js').then(m => m.buildTailQueryPayload().max_provider_calls)") == 20
            await page.screenshot(path=str(output / "tail-desktop.png"), full_page=True)
            subnav_box_current = await page.locator(".tail-subnav").bounding_box()
            await page.locator(".tail-option-card .tail-details > summary").first.click()
            assert await page.locator(".tail-option-card .tail-details").first.evaluate("el => el.open")
            await page.evaluate("import('/static/app/tail_jobs.js').then(m => m.fetchTailResults())")
            assert await page.locator(".tail-option-card .tail-details").first.evaluate("el => el.open")
            await page.locator("[data-tail-view='history']").click()
            await page.wait_for_function("document.querySelectorAll('.tail-result-card').length === 5")
            await page.wait_for_function("document.querySelectorAll('#tailHistoryPanel .tail-history-job').length >= 1")
            assert await page.evaluate("getComputedStyle(document.documentElement).scrollbarGutter.includes('stable')")
            history_text = await page.locator("#tailHistoryPanel").inner_text()
            assert "北京" in history_text and "上海" in history_text
            assert "部分完成 · 保存 4 条" in history_text
            assert "实际查询" in history_text or "个尾段城市" in history_text
            assert "最低 ¥" in history_text
            assert "尾段：" not in history_text
            assert await page.locator("#tailAllHistoryHeading").is_visible()
            assert "全部历史报价" in await page.locator("#tailAllHistoryHeading").inner_text()
            assert await page.locator(".tail-history-sort").is_visible()
            assert await page.locator('[data-history-sort="date"]').get_attribute("aria-pressed") == "true"
            await page.locator('[data-history-sort="origin"]').click()
            assert await page.locator('[data-history-sort="origin"]').get_attribute("aria-pressed") == "true"
            assert await page.locator('[data-history-sort="date"]').get_attribute("aria-pressed") == "false"
            assert await page.locator("#tailTaskContextDetails").is_hidden()
            assert await page.locator("#tailDiscoveryForm").is_hidden()
            assert await page.locator("#tailJobSummary").is_hidden()
            subnav_box_history = await page.locator(".tail-subnav").bounding_box()
            assert abs(subnav_box_history["x"] - subnav_box_current["x"]) < 2
            assert abs(subnav_box_history["height"] - subnav_box_current["height"]) < 2
            await page.locator(".tail-history-job > summary").first.click()
            await page.wait_for_function("document.querySelector('.tail-history-job-results .tail-option-card')")
            assert await page.locator(".tail-history-job-results .tail-option-card").count() == 4
            history_body = await page.locator(".tail-history-job-body").first.inner_text()
            assert "查询条件" in history_body and "出发日期" in history_body and "尾段城市" in history_body
            await page.locator(".tail-history-job > summary").first.click()
            assert await page.locator("#tailResults .tail-option-card").count() >= 2
            assert await page.locator("#tailResults .tail-history-route-block").count() >= 1
            assert "2027-06-20" in await page.locator("#tailResults .tail-history-route-title").first.inner_text()
            assert await page.locator("#tailResultIdentity").is_hidden()
            assert not await page.locator("#tailResults .tail-stale-group").evaluate("el => el.open")
            await page.locator("#tailResultFilters > summary").click()
            await page.locator("#tailTrustInput").select_option("stale")
            assert not errors, errors
            assert await page.locator("#tailResults .tail-stale-group").evaluate("el => el.open")
            assert await page.locator("#tailResults .tail-stale-group .tail-result-card").count() == 1
            assert await page.locator("#tailResults .tail-stale-group .tail-result-card").first.is_visible()
            assert await page.locator("#tailResults .tail-result-card").count() == 1
            await page.locator("#tailClearFiltersBtn").click()
            await page.locator("[data-tail-view='current']").click()
            await page.wait_for_function("document.querySelectorAll('.tail-result-card').length === 4")
            await page.locator("#tailMaxPriceInput").fill("1")
            assert await page.get_by_text("已有报价，但被列表筛选隐藏了", exact=True).count() == 1
            await page.locator("#tailClearFiltersBtn").click()
            # Changes to route or airline must not silently overwrite custom cities.
            await page.evaluate("document.querySelector('#tailQueryEditor').open = true")
            await page.locator("#tailProviderSelect").select_option("ctrip")
            await page.locator("#tailSearchSettings > summary").click()
            await page.locator(".tail-candidate-box > summary").click()
            await page.locator("[data-candidates='none']").click()
            await page.locator("#tailCandidateSearch").fill("CAN")
            await page.locator("[data-candidates='all']").click()
            assert await page.evaluate("import('/static/app/tail_form.js').then(m => m.selectedTailCandidates().join(','))") == "CAN"
            await page.locator("#tailOriginInput").fill("BJS")
            await page.locator("#tailTransferInput").fill("SHA")
            await page.locator("#tailDateInput").fill("2027-06-20")
            await page.locator("#tailDateInput").blur()
            assert await page.evaluate("import('/static/app/tail_form.js').then(m => m.selectedTailCandidates().join(','))") == "CAN"
            assert await page.locator("#tailDraftNotice").is_hidden()
            await page.locator("#tailDateInput").fill("2027-06-21")
            assert "条件已修改" in await page.locator("#tailDraftNotice").inner_text()
            assert "2027-06-20" in await page.locator("#tailResultIdentity").inner_text()
            assert "2027-06-21" not in await page.locator("#tailResultIdentity").inner_text()
            assert await page.locator("#tailRunBtn").inner_text() == "使用新条件查询"
            assert len(actions) == 0, "editing conditions must not start a query"
            await page.locator("#tailDateInput").fill("2027-06-20")
            assert await page.locator("#tailDraftNotice").is_hidden()
            assert await page.locator("#tailRunBtn").inner_text() == "继续此任务"
            await page.reload()
            await page.wait_for_function("document.querySelector('#tailRunBtn')?.disabled === false")
            await page.evaluate("import('/static/app/workspace.js').then(m => m.setWorkspaceTab('tail', {persist:false}))")
            assert "BJS" in await page.locator("#tailOriginInput").input_value()
            assert await page.evaluate("import('/static/app/tail_form.js').then(m => m.selectedTailCandidates().join(','))") == "CAN"
            await page.wait_for_function("document.querySelector('#tailQueryEditor').open === true")
            await page.evaluate("document.querySelector('#tailQueryEditor').open = true")
            await page.locator("#tailProviderSelect").select_option("feizhu")
            await page.locator("#tailSearchSettings > summary").click()
            await page.locator("#tailSearchScopeInput").select_option("open")
            assert await page.locator("#tailOpenScopeNotice").is_visible()
            assert not await page.locator("#tailDiscoveryForm .tail-candidates").is_visible()
            await page.evaluate("document.querySelector('#tailFilters').open = true")
            for hidden_id in ("#tailQueryMaxPriceInput", "#tailDepartureTimeStartInput", "#tailDepartureTimeEndInput",
                              "#tailAirlineInput", "#tailFilterScopeInput"):
                assert await page.locator(hidden_id).is_hidden(), f"{hidden_id} must be hidden"
            for visible_id in ("#tailPassengersInput", "#tailCabinSelect", "#tailAirlineSelect"):
                assert await page.locator(visible_id).is_visible(), f"{visible_id} must be visible"
            await page.locator("#tailAirlineSelect").select_option("MU")
            assert await page.locator("#tailAirlineInput").input_value() == "MU"
            assert "东方航空" in await page.locator("#tailFilterSummary").inner_text()
            await page.locator("#tailAirlineSelect").select_option("")
            await page.locator("#tailProviderSelect").select_option("both")
            await page.evaluate("document.querySelector('.tail-candidate-box').open=false")
            for width in (1280, 390, 320):
                await page.set_viewport_size({"width":width,"height":900})
                await page.evaluate("new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
                assert await page.locator(".tail-options-grid").evaluate("el => getComputedStyle(el).gridTemplateColumns.split(' ').length === 1")
                assert await page.locator("#tailFilters > summary").evaluate("el => getComputedStyle(el, '::after').backgroundImage !== 'none'")
                assert await page.locator(".tail-settings-grid").first.evaluate("el => getComputedStyle(el).gridTemplateColumns.split(' ').length === (innerWidth >= 961 ? 3 : 1)")
                if width <= 640:
                    assert await page.locator(".tail-run-actions").evaluate("el => getComputedStyle(el).position === 'static'")
                    assert await page.locator("#tailFilters > summary").evaluate("el => getComputedStyle(el).flexWrap === 'wrap'")
                overflow = await page.evaluate("""() => ({
                    overflow: document.documentElement.scrollWidth > innerWidth + 1,
                    elements: [...document.querySelectorAll('#tailDiscoveryPanel *')].map(el => ({
                        tag: el.tagName, cls: String(el.className), right: el.getBoundingClientRect().right,
                        width: el.getBoundingClientRect().width,
                    })).filter(el => el.right > innerWidth + 1).slice(0, 12),
                })""")
                assert not overflow["overflow"], f"expanded settings overflow {width}: {overflow['elements']}"
                await page.screenshot(path=str(output / f"tail-settings-expanded-{width}.png"), full_page=True)
            assert len(actions) == 0, "expanding settings must not start a query"
            await page.set_viewport_size({"width":1280,"height":900})
            await page.locator("#tailProviderSelect").select_option("feizhu")
            await page.locator("#tailSearchScopeInput").select_option("open")
            await page.locator("#tailRunBtn").click()
            await page.wait_for_function("document.querySelector('#tailRunBtn').disabled === false")
            submitted = [json.loads(body) for path, body in actions if path == "/api/tail-discovery/run"]
            assert submitted[-1]["search_scope"] == "open"
            assert submitted[-1]["candidates"] == []
            assert submitted[-1]["max_candidates"] == 0
            assert submitted[-1]["target_results"] == 0
            assert submitted[-1]["filter_scope"] == "first_leg"
            assert submitted[-1]["max_price"] is None
            assert submitted[-1]["departure_time_start"] == ""
            assert submitted[-1]["max_baseline_queries"] == 0
            assert submitted[-1]["max_provider_calls"] == 20
            await page.evaluate("document.querySelector('#tailQueryEditor').open = true")
            await page.locator("#tailSearchScopeInput").select_option("hybrid")
            assert await page.locator("#tailHybridScopeNotice").is_visible()
            await page.locator("#tailRunBtn").click()
            await page.wait_for_function("document.querySelector('#tailRunBtn').disabled === false")
            submitted = [json.loads(body) for path, body in actions if path == "/api/tail-discovery/run"]
            assert submitted[-1]["search_scope"] == "hybrid"
            assert submitted[-1]["max_followup_candidates"] == 5
            assert submitted[-1]["max_provider_calls"] == 20
            # Exercise real browser lifecycle without platform traffic.
            await page.evaluate("import('/static/app/tail_jobs.js').then(m => m.startTailJobPolling({job_id:'live',status:'running',payload:{origin:'BJS',transfer:'SHA'}}))")
            await page.wait_for_function("document.querySelectorAll('.tail-result-card').length === 4")
            assert await page.locator("#tailRunBtn").is_disabled()
            assert await page.locator("#tailQueryFields").evaluate("el => el.disabled")
            assert await page.locator("#tailOriginInput").is_disabled()
            assert await page.locator("#tailQueryEditor").evaluate("el => el.open"), "starting query must not auto-collapse editor"
            await page.evaluate("import('/static/app/store.js').then(m => { m.tailState.form.touched = false; })")
            await page.locator("#tailQueryEditor > summary").click()
            assert not await page.locator("#tailQueryEditor").evaluate("el => el.open")
            assert not await page.evaluate("import('/static/app/store.js').then(m => m.tailState.form.touched)"), "toggling disclosure must not mark form edited"
            await page.evaluate("import('/static/app/tail_jobs.js').then(m => m.fetchTailResults({background:true}))")
            assert not await page.locator("#tailQueryEditor").evaluate("el => el.open"), "background refresh must not reopen user-collapsed editor"
            await page.locator("#tailQueryEditor > summary").click()
            assert await page.locator("#tailQueryEditor").evaluate("el => el.open")
            assert not await page.evaluate("import('/static/app/store.js').then(m => m.tailState.form.touched)")
            live["offline"] = True
            await page.evaluate("import('/static/app/tail_jobs.js').then(m => m.pollTailDiscoveryJob('live',true))")
            await page.wait_for_function("document.querySelector('#tailConnectionStatus').textContent.includes('连接中断')")
            assert await page.evaluate("import('/static/app/store.js').then(m => m.tailState.job.activeId)") == "live"
            assert await page.locator("#tailRunBtn").is_disabled()
            assert await page.locator(".tail-result-card").count() == 4
            live.update(offline=False, quote_error=True)
            await page.evaluate("import('/static/app/tail_jobs.js').then(m => m.pollTailDiscoveryJob('live',true))")
            await page.wait_for_function("document.querySelector('#tailListError').hidden === false")
            assert await page.evaluate("import('/static/app/store.js').then(m => m.tailState.job.activeId)") == "live"
            assert await page.locator("#tailRunBtn").is_disabled()
            await page.locator("[data-tail-view='history']").click()
            await page.wait_for_function("document.querySelectorAll('.tail-result-card').length === 5")
            assert await page.locator("#tailJobSummary").is_hidden()
            assert await page.locator("#tailDiscoveryForm").is_hidden()
            live["quote_error"] = False
            await page.locator("[data-tail-view='current']").click()
            await page.wait_for_function("document.querySelectorAll('.tail-result-card').length === 4")
            assert await page.locator("#tailJobSummary").is_visible()
            assert await page.locator("#tailActiveRunBanner").is_hidden()
            await page.locator("#tailTaskContextDetails > summary").click()
            await page.locator("#tailJobPicker").select_option("offline-demo")
            await page.wait_for_function("import('/static/app/store.js').then(m => m.tailState.job.selected?.job_id === 'offline-demo')")
            await page.wait_for_function("document.querySelectorAll('.tail-result-card').length === 4")
            assert await page.locator("#tailActiveRunBanner").is_visible()
            banner_text = await page.locator("#tailActiveRunBanner").inner_text()
            assert "后台正在查询" in banner_text and "下方为另一任务的报价" in banner_text, banner_text
            selected_card = await page.locator("#tailJobSummary").inner_text()
            assert "已停止，可继续" in selected_card and "继续此任务" in selected_card, selected_card
            assert "当前结果：北京 (BJS) → 上海 (SHA)" in await page.locator("#tailResultIdentity").inner_text()
            live["quote_error"] = False
            await page.locator("#tailActiveRunBanner [data-tail-action='select-active']").click()
            await page.wait_for_function("import('/static/app/store.js').then(m => m.tailState.job.selectedId === 'live' && m.tailState.job.selected?.job_id === 'live')")
            assert await page.locator("#tailActiveRunBanner").is_hidden()
            running_card = await page.locator("#tailJobSummary").inner_text()
            assert "北京 (BJS) → 上海 (SHA)" in running_card and "尾段城市" in running_card, running_card
            await page.locator("#tailJobPicker").select_option("offline-demo")
            await page.wait_for_function("import('/static/app/store.js').then(m => m.tailState.job.selected?.job_id === 'offline-demo')")
            await page.locator("#tailTaskContextDetails > summary").click()
            live.update(quote_error=False, status="finished")
            await page.evaluate("import('/static/app/tail_jobs.js').then(m => m.pollTailDiscoveryJob('live',true))")
            await page.wait_for_function("document.querySelector('#tailRunBtn').disabled === false && document.querySelector('#tailListError').hidden")
            assert await page.evaluate("import('/static/app/store.js').then(m => m.tailState.job.activeId)") == ""
            assert await page.locator("#tailConnectionStatus").is_hidden()
            # Restore a useful fixture view for visual checks, without provider calls.
            await page.locator("#tailTaskContextDetails > summary").click()
            await page.locator("#tailJobPicker").select_option("offline-demo")
            await page.wait_for_function("document.querySelectorAll('.tail-result-card').length === 4")
            await page.evaluate("document.querySelector('#tailQueryEditor').open=true; document.querySelector('#tailSearchSettings').open=false; document.querySelector('#tailFilters').open=false")
            await page.locator("#tailProviderSelect").select_option("ctrip")
            assert await page.locator("#tailSearchScopeInput").input_value() == "candidates"
            await page.evaluate("""() => {
                document.querySelector('#tailQueryEditor').open=false;
                document.querySelector('#tailTaskContextDetails').open=false;
                document.querySelector('#tailResultFilters').open=false;
                document.querySelectorAll('#tailResults details').forEach(el => el.open=false);
            }""")
            for width in (1280, 390, 320):
                # A fresh page also verifies the persisted, result-first landing
                # state without depending on earlier disclosure interactions.
                preview = await context.new_page()
                preview.on("pageerror", lambda error: errors.append(str(error)))
                await preview.set_viewport_size({"width":width,"height":900})
                await preview.goto("http://127.0.0.1:8765/")
                await preview.evaluate("import('/static/app/workspace.js').then(m => m.setWorkspaceTab('tail', {persist:false}))")
                await preview.wait_for_function("document.querySelectorAll('.tail-result-card').length === 4 && document.querySelector('#tailQueryEditor').open && document.querySelector('#tailOriginInput').value === 'BJS'")
                await preview.evaluate("document.fonts.ready")
                await preview.evaluate("new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
                await preview.screenshot(path=str(output / f"tail-{width}.png"), full_page=True)
                assert not await preview.evaluate("document.documentElement.scrollWidth > innerWidth + 1"), f"overflow {width}"
                if width <= 640:
                    navigation = preview.locator("#workspaceTabSelect")
                    assert await navigation.is_visible()
                    assert await navigation.locator("option").count() == 7
                    assert await navigation.input_value() == "tail"
                    assert "甩尾发现 · 4" in await navigation.locator("option:checked").inner_text()
                    assert not await preview.locator("[data-workspace-tab='experiments']").is_visible()
                    await navigation.select_option("experiments")
                    assert await preview.locator("body").get_attribute("data-workspace") == "experiments"
                    assert await preview.locator("#airchinaExperimentPanel").is_visible()
                    assert await navigation.input_value() == "experiments"
                    await navigation.select_option("tail")
                    assert await preview.locator("#tailDiscoveryPanel").is_visible()
                    assert await navigation.input_value() == "tail"
                    assert await preview.locator(".tail-result-tools").evaluate("el => getComputedStyle(el).position === 'static'")
                    assert await preview.locator(".tail-quote-inline").first.evaluate("el => getComputedStyle(el).display === 'grid' && getComputedStyle(el).gridTemplateColumns.split(' ').length === 1")
                    assert await preview.locator(".tail-option-card").first.evaluate("""el => {
                        const legs = el.querySelector('.tail-option-legs-summary').getBoundingClientRect();
                        const quotes = el.querySelector('.tail-option-quotes').getBoundingClientRect();
                        return quotes.top >= legs.bottom - 1;
                    }""")
                    await preview.evaluate("document.querySelector('#tailQueryEditor').open = true")
                    assert await preview.locator(".tail-basic-grid").evaluate("el => getComputedStyle(el).gridTemplateColumns.split(' ').length === 1")
                    assert await preview.locator("#tailRunBtn").inner_text() == "继续此任务"
                    assert "沿用该任务已完成的进度" in await preview.locator("#tailRunHint").inner_text()
                    await preview.evaluate("document.querySelector('#tailQueryEditor').open = false")
                await preview.locator("#tailResultFilterSummary").click()
                await preview.locator("#tailMaxPriceInput").fill("800")
                assert "1 项" in await preview.locator("#tailResultFilterSummary").inner_text()
                assert not await preview.evaluate("document.documentElement.scrollWidth > innerWidth + 1"), f"filter overflow {width}"
                await preview.locator("#tailClearFiltersBtn").click()
                await preview.locator("#tailResultFilterSummary").click()
                await preview.locator("#tailTaskContextDetails > summary").click()
                assert await preview.locator("#tailJobPicker").is_visible()
                assert not await preview.evaluate("document.documentElement.scrollWidth > innerWidth + 1"), f"context overflow {width}"
                await preview.locator("#tailTaskContextDetails > summary").click()
                await preview.locator("#tailViewResultsBtn").click()
                assert await preview.locator("#tailResultsHeading").evaluate("el => el === document.activeElement")
                # Read-only refresh must not jump back to the form or reopen settings.
                await preview.evaluate("document.querySelector('#tailQueryEditor').open = false")
                before = await preview.locator(".tail-option-card").first.evaluate("el => el.getBoundingClientRect().top")
                await preview.evaluate("import('/static/app/tail_jobs.js').then(m => m.fetchTailResults({background:true}))")
                after = await preview.locator(".tail-option-card").first.evaluate("el => el.getBoundingClientRect().top")
                assert abs(before-after) < 3
                assert not await preview.locator("#tailQueryEditor").evaluate("el => el.open")
                await preview.close()
            # Keyboard users can reach settings and all visible controls retain names.
            assert await page.locator("#tailOriginInput").evaluate("el => el.labels.length") > 0
            assert await page.locator("#tailJobPicker").evaluate("el => el.labels.length") > 0
            # Hidden settings expand on native validity errors rather than
            # trapping focus in a closed details element.
            await page.set_viewport_size({"width":1280,"height":900})
            await page.evaluate("document.querySelector('#tailQueryEditor').open = true")
            await page.evaluate("document.querySelector('#tailPassengersInput').value='0'")
            await page.locator("#tailRunBtn").click()
            assert await page.locator("#tailFilters").evaluate("el => el.open")
            assert len(actions) == 2, "invalid input must not dispatch a query"
            await page.evaluate("document.querySelector('#tailPassengersInput').value='1'")
            assert await page.locator(".tail-result-card").count() > 0, await page.locator("#tailResults").inner_text()
            cards_before_recheck = await page.locator(".tail-option-card").count()
            await page.locator("button[data-tail-action='recheck']").first.click()
            await page.wait_for_function("document.body.innerText.includes('复核中…')")
            assert await page.locator(".tail-option-card").count() == cards_before_recheck
            assert await page.locator("#tailRunBtn").is_enabled()
            await page.wait_for_function("document.querySelector('#completionToast')?.textContent.includes('复核完成')", timeout=10000)
            assert any(path.endswith("/recheck") for path, _ in actions)
            assert await page.locator(".tail-option-card").count() == cards_before_recheck
            assert await page.evaluate("import('/static/app/store.js').then(m => m.tailState.job.selectedId)") == "offline-demo"
            assert await page.evaluate("import('/static/app/store.js').then(m => m.tailState.job.activeId)") == ""
            assert await page.locator("#tailRunBtn").is_enabled()
            assert await page.locator("#tailActionError").is_hidden()
            await page.evaluate("document.querySelector('#tailTaskContextDetails').open = true")
            await page.locator("#tailJobPicker").select_option("offline-demo")
            await page.wait_for_function("document.querySelectorAll('.tail-result-card').length === 4")
            live["recheck_error"] = True
            await page.locator("button[data-tail-action='recheck']").first.click()
            await page.wait_for_function("document.querySelector('#completionToast')?.textContent.includes('模拟复核失败')")
            assert await page.locator("#completionToast").is_visible()
            assert "模拟复核失败" in await page.locator("#tailActionError").inner_text()
            assert await page.locator("#tailRunBtn").is_enabled()
            live["recheck_error"] = False
            await page.evaluate("document.querySelector('#tailTaskContextDetails').open = true")
            await page.locator("#tailJobPicker").select_option("offline-demo")
            await page.wait_for_function("document.querySelectorAll('.tail-result-card').length === 4")
            await page.locator("button[data-tail-action='resume']").click()
            await page.wait_for_function("document.querySelector('#tailRunBtn').disabled === false")
            assert any(path.endswith("/restart") and json.loads(body)["mode"] == "resume" for path, body in actions)
            # One user action creates one dual-provider parent, not competing POSTs.
            await page.evaluate("document.querySelector('#tailQueryEditor').open = true")
            await page.locator("#tailProviderSelect").select_option("both")
            await page.locator("#tailSearchSettings > summary").click()
            assert await page.locator("#tailFeizhuScopeInput").is_visible()
            assert await page.locator("#tailFeizhuScopeInput").evaluate("el => el.closest('details').id") == "tailSearchSettings"
            await page.locator("#tailFeizhuScopeInput").select_option("hybrid")
            assert await page.evaluate("import('/static/app/tail_form.js').then(m => m.buildTailQueryPayload().max_followup_candidates)") == 5
            await page.locator("#tailFeizhuScopeInput").select_option("open")
            await page.locator("#tailRunBtn").click()
            await page.wait_for_function("document.querySelectorAll('.tail-result-card').length === 5 && document.querySelectorAll('.tail-provider-progress-card').length === 2")
            assert len(actions) == 6, "dual search must use exactly one POST"
            assert dual["payload"]["provider"] == "both"
            assert dual["payload"]["feizhu_search_scope"] == "open"
            assert dual["payload"]["candidates"] == ["CAN"]
            assert dual["payload"]["search_scope"] == "candidates"
            assert await page.locator("#tailRunBtn").is_disabled()
            assert await page.locator("#tailRunBtn").inner_text() == "查询进行中"
            assert await page.locator(".tail-option-card").count() == 4
            assert await page.locator(".tail-overview-item").count() == 0
            assert await page.locator(".tail-result-card").count() == 5
            shared = page.locator(".tail-option-card.has-multiple-providers")
            assert await shared.count() == 1
            assert "只坐" in await shared.locator(".tail-option-ride").inner_text()
            assert await shared.locator(".tail-result-card").count() == 2
            assert await shared.locator(".tail-result-card[data-provider='ctrip']").count() == 1
            assert await shared.locator(".tail-result-card[data-provider='feizhu']").count() == 1
            single = page.locator(".tail-option-card:not(.has-multiple-providers)")
            assert await single.count() == 3
            assert "按完整行程比较" not in await page.locator("#tailResults").inner_text()
            quick = page.locator("#tailProviderQuickFilter")
            assert await quick.is_visible()
            assert "全部 5" in await quick.inner_text()
            await quick.locator("[data-tail-provider='feizhu']").click()
            assert await page.locator(".tail-result-card").count() == 1
            assert await page.locator("#tailResultProviderFilter").input_value() == "feizhu"
            assert await quick.locator("[data-tail-provider='feizhu']").get_attribute("aria-pressed") == "true"
            await quick.locator("[data-tail-provider='']").click()
            assert await page.locator(".tail-result-card").count() == 5
            assert await page.locator("#tailResultProviderFilter").input_value() == ""
            assert len(actions) == 6, "local provider filters must not query a platform"
            assert await page.locator(".tail-provider-progress-card").evaluate_all("els => els.every(el => !el.open)")
            await page.locator(".tail-provider-progress-card").first.locator("summary").click()
            assert await page.locator(".tail-provider-progress-card").first.evaluate("el => el.open")
            dual["status"] = "partial"
            await page.evaluate("import('/static/app/tail_jobs.js').then(m => m.pollTailDiscoveryJob('dual-demo',true))")
            await page.wait_for_function("!document.querySelector('#tailRunBtn').disabled")
            assert "携程 + 飞猪" in await page.locator("#tailResultIdentity").inner_text()
            assert "部分平台未完成" in await page.locator("#tailJobSummary").inner_text()
            assert await page.get_by_role("button", name="重试飞猪", exact=True).is_visible()
            assert await page.locator("#tailJobSummary .tail-job-head button.primary").count() == 1
            assert "primary" in await page.locator("button[data-tail-action='retry-failed']").get_attribute("class")
            assert await page.locator("button[data-tail-action='resume']").count() == 0
            assert await page.locator(".tail-provider-progress-card").first.evaluate("el => el.open")
            assert await page.locator(".tail-provider-progress-card").nth(1).locator("summary .tail-warning").is_visible()
            await page.locator(".tail-provider-progress-card").first.locator("summary").click()
            await page.locator("#tailResultFilterSummary").click()
            await page.locator("#tailProviderQuickFilter [data-tail-provider='feizhu']").click()
            assert await page.locator(".tail-result-card").count() == 1
            card_text = await page.locator(".tail-result-card").inner_text()
            assert "比直飞" not in card_text and "无法判断能省多少" not in card_text and "可比价差" not in card_text
            await page.locator("#tailClearFiltersBtn").click()
            assert await page.locator(".tail-result-card").count() == 5
            await page.locator("#tailResultFilterSummary").click()
            await page.evaluate("document.querySelector('#tailTaskContextDetails').open=false")
            await page.evaluate("document.querySelector('#tailQueryEditor').open = true")
            await page.locator("#tailScheduleSettings > summary").click()
            run_actions_before = sum(1 for path, _ in actions if path == "/api/tail-discovery/run")
            await page.locator("#tailScheduleIntervalInput").select_option("2")
            await page.locator("#tailScheduleTimeInput").fill("09:30")
            await page.locator("#tailScheduleSaveBtn").click()
            await page.wait_for_function("document.querySelectorAll('.tail-schedule-item').length === 1")
            assert "每 2 天 09:30" in await page.locator("#tailScheduleList").inner_text()
            assert "1 个计划" in await page.locator("#tailScheduleSummary").inner_text()
            assert sum(1 for path, _ in actions if path == "/api/tail-discovery/run") == run_actions_before
            await page.locator("[data-tail-schedule-action='toggle']").click()
            await page.wait_for_function("document.querySelector('.tail-schedule-item')?.classList.contains('disabled')")
            await page.locator("[data-tail-schedule-action='delete']").click()
            await page.locator("#appConfirmDialog [data-confirm-ok]").click()
            await page.wait_for_function("document.querySelectorAll('.tail-schedule-item').length === 0")
            await page.evaluate("document.querySelector('#tailQueryEditor').open=false")
            for width in (1280, 390, 320):
                await page.set_viewport_size({"width":width,"height":900})
                await page.evaluate("document.activeElement?.blur(); window.scrollTo(0,0)")
                await page.evaluate("new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
                await page.locator(".tail-result-tools").evaluate("el => el.scrollIntoView()")
                await page.evaluate("window.scrollBy(0, 500)")
                await page.evaluate("new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
                toolbar_top = await page.locator(".tail-result-tools").evaluate("el => el.getBoundingClientRect().top")
                if width > 640:
                    nav_bottom = await page.locator("#workspaceTabs").evaluate("el => el.getBoundingClientRect().bottom")
                    assert abs(toolbar_top - nav_bottom) < 3, f"toolbar top {width}: {toolbar_top} vs nav bottom {nav_bottom}"
                    assert toolbar_top < 90, f"toolbar sticks too low: {toolbar_top}"
                else:
                    assert await page.locator(".tail-result-tools").evaluate("el => getComputedStyle(el).position === 'static'")
                assert not await page.evaluate("document.documentElement.scrollWidth > innerWidth + 1"), f"dual overflow {width}"
                await page.screenshot(path=str(output / f"tail-dual-{width}.png"), full_page=True)
            await page.evaluate("""async () => {
                const {tailState} = await import('/static/app/store.js');
                const {renderTailResults} = await import('/static/app/tail_results.js');
                const {updateTailBusyControls} = await import('/static/app/tail_jobs.js');
                tailState.results.view = 'current'; tailState.job.selectedId = ''; tailState.job.selected = null;
                tailState.results.items = []; tailState.results.loaded = true;
                renderTailResults([]); updateTailBusyControls();
            }""")
            assert await page.locator("#tailSummary").inner_text() == "尚未开始查询"
            assert await page.locator(".tail-empty-state strong").inner_text() == "先选择我要乘坐的行程"
            assert await page.locator("#tailRunBtn").inner_text() == "开始查询"
            assert "primary" in await page.locator("#tailRunBtn").get_attribute("class")
            assert not errors, errors
            await browser.close()
        client.close()
    print(json.dumps({"ok": True, "viewports": [1280,390,320], "actions": len(actions)}, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-dir", required=True)
    args = parser.parse_args()
    asyncio.run(run(Path(args.output_dir).resolve()))
