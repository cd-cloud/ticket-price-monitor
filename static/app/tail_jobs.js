import { airportCodeDisplayText } from "../airport_ui.js";
import { fetchApi } from "./api.js";
import { tailState } from "./store.js";
import { ACTIVE_TAIL_JOB_STATUSES, AIRPORT_SUGGESTIONS, cabinLabel, formatCurrencyAmount, escapeHtml, notifyComplete } from "./common.js";
import { formatQueryTime, providerLabel } from "./dashboard.js";
import { tailConditionLabel, updateTailRunAction, updateTailResultContext, fetchTailSchedules, clearTailResultFilters, tailPlaceLabel, fetchTailCandidates, loadSelectedTailJobConditions } from "./tail_form.js";
import { tailQuoteFresh, renderTailOptionList, resetTailResultDisclosure, syncTailWorkspaceChrome, renderTailResults, tailResultConfidenceScore } from "./tail_results.js";
import { updateWorkspaceTabs } from "./workspace.js";
import { loginErrorActionHtml, renderLoginGuideBanner } from "./browser_profiles.js";
export function replaceTailMarkup(container, html) {
  if (container.innerHTML === html) return;
  const details = container.querySelectorAll?.("details[data-disclosure]") || [];
  for (const el of details) tailState.results.disclosureState.set(el.dataset.disclosure, el.open);
  const anchors = [...(container.querySelectorAll?.("[data-stable-key]") || [])];
  const anchor = anchors.find(el => el.getBoundingClientRect().bottom > 80);
  const anchorKey = anchor?.dataset.stableKey;
  const anchorTop = anchor?.getBoundingClientRect().top;
  const focusKey = container.contains?.(document.activeElement) ? document.activeElement?.dataset.focusKey : null;
  container.innerHTML = html;
  for (const el of container.querySelectorAll?.("details[data-disclosure]") || []) {
    if (tailState.results.disclosureState.has(el.dataset.disclosure)) el.open = tailState.results.disclosureState.get(el.dataset.disclosure);
  }
  if (focusKey) {
    [...container.querySelectorAll("[data-focus-key]")].find(el => el.dataset.focusKey === focusKey)?.focus({preventScroll:true});
  }
  if (anchorKey && anchorTop < window.innerHeight) {
    const replacement = [...container.querySelectorAll("[data-stable-key]")].find(el => el.dataset.stableKey === anchorKey);
    if (replacement) window.scrollBy(0, replacement.getBoundingClientRect().top - anchorTop);
  }
}


export async function tailGetJson(url) {
  const response = await fetchApi(url, {timeoutMs: 15000});
  const data = await response.json();
  if (!response.ok) {
    const error = new Error(data.detail || "读取失败");
    error.status = response.status;
    throw error;
  }
  return data;
}

export async function tailPostJob(url, options = {}) {
  // Disable competing actions before dispatch, not after the response arrives.
  tailState.connection.submitting = true;
  updateTailBusyControls();
  try {
    const response = await fetchApi(url, {method:"POST", ...options, timeoutMs: 20000});
    const data = await response.json();
    if (!response.ok) {
      const error = new Error(data.detail || "任务操作失败");
      error.authoritative = true;
      throw error;
    }
    return data;
  } catch (error) {
    if (!error.authoritative) {
      tailState.connection.unknown = true;
      document.getElementById("tailConnectionStatus").hidden = false;
      document.getElementById("tailConnectionStatus").textContent = "提交响应中断，正在确认后台是否已接受任务；不会自动重复提交。";
      setTimeout(() => initializeTailWorkspace().catch(() => {}), 3500);
    }
    throw error;
  } finally {
    tailState.connection.submitting = false;
    updateTailBusyControls();
  }
}


export function tailBusy() {
  return Boolean(tailState.job.activeId) || tailState.connection.unknown || tailState.connection.submitting;
}


export function updateTailBusyControls() {
  const busy = tailBusy();
  const booting = Boolean(tailState.connection.booting);
  document.getElementById("tailRunBtn").disabled = busy || booting;
  document.getElementById("tailQueryFields").disabled = busy;
  const loadTask = document.getElementById("tailLoadTaskBtn");
  if (loadTask) loadTask.disabled = busy;
  updateTailRunAction();
  document.querySelectorAll("#tailResults [data-tail-action='recheck'], #tailJobSummary [data-tail-action], #tailActiveRunBanner [data-tail-action]").forEach(button => {
    const action = button.dataset.tailAction;
    if (action === "select-active" || action === "continue") {
      button.disabled = false;
    } else if (action === "skip-cooldown") {
      button.disabled = Boolean(tailState.connection.unknown || tailState.connection.submitting);
    } else if (action === "cancel") {
      button.disabled = tailState.connection.unknown || tailState.connection.submitting;
    } else if (action === "recheck") {
      button.disabled = busy || Boolean(tailState.results.recheckingIds?.size);
    } else {
      button.disabled = busy;
    }
  });
}


export function renderTailJobPicker() {
  const select = document.getElementById("tailJobPicker");
  const raw = tailState.job.selected && !tailState.job.items.some(job => job.job_id === tailState.job.selected.job_id)
    ? [tailState.job.selected, ...tailState.job.items] : tailState.job.items;
  const activeStatuses = [...ACTIVE_TAIL_JOB_STATUSES, "cancelling"];
  const isActive = job => activeStatuses.includes(job.status);
  const filtered = raw.filter(job => isActive(job) || job.payload?.mode !== "recheck" || job.job_id === tailState.job.selectedId);
  const jobs = [...filtered.filter(isActive), ...filtered.filter(job => !isActive(job))];
  const titles = jobs.map(job => {
    const p = job.payload || {};
    const shortOrigin = String(tailPlaceLabel(p.origin || "任务")).replace(/\s*\([A-Z0-9_]+\)$/, "");
    const shortTransfer = String(tailPlaceLabel(p.transfer || "?")).replace(/\s*\([A-Z0-9_]+\)$/, "");
    const dateShort = (p.departure_date || "").slice(5) || "日期未定";
    const saved = Number(job.progress?.saved ?? job.result?.saved ?? 0) || 0;
    const d = job.created_at ? new Date(job.created_at) : null;
    const stamp = d && !Number.isNaN(d.getTime())
      ? `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}:${String(d.getSeconds()).padStart(2, "0")}`
      : String(job.job_id).slice(0, 6);
    const activeMark = isActive(job) ? "● " : "";
    return `${activeMark}${shortOrigin} → ${shortTransfer}（${dateShort}）· 已存 ${saved} 条 · ${stamp} 提交 · ${tailJobStatusLabel(job.status)}`;
  });
  const counts = new Map();
  for (const t of titles) counts.set(t, (counts.get(t) || 0) + 1);
  const html = jobs.length ? jobs.map((job, index) => {
    const title = counts.get(titles[index]) > 1 ? `${titles[index]} #${String(job.job_id).slice(0, 4)}` : titles[index];
    return `<option value="${escapeHtml(job.job_id)}">${escapeHtml(title)}</option>`;
  }).join("") : '<option value="">尚无任务</option>';
  if (select.innerHTML !== html) select.innerHTML = html;
  select.value = tailState.job.selectedId;
}


export async function selectTailJob(jobId) {
  tailState.job.selectedId = jobId;
  renderTailActiveRunBanner();
  if (tailState.job.activeId && tailState.job.selected?.job_id === tailState.job.activeId && jobId !== tailState.job.activeId) {
    renderTailActiveRunBanner();
  }
  tailState.results.request++; // Invalidate stale result requests immediately.
  tailState.results.loaded = false;
  tailState.results.items = [];
  tailState.results.offset = 0;
  tailState.results.hasMore = false;
  tailState.job.selected = null;
  updateTailPagination();
  renderTailResults([]);
  if (jobId) {
    const job = await tailGetJson(`/api/tail-discovery/jobs/${encodeURIComponent(jobId)}`);
    if (tailState.job.selectedId !== jobId) return;
    tailState.job.selected = job;
    renderTailJobProgress(job);
    renderTailActiveRunBanner();
    updateTailBusyControls();
    if (tailState.results.view === "history") {
      setTailResultView("current");
      return;
    }
  } else {
    tailState.job.selected = null;
    renderTailActiveRunBanner();
    updateTailBusyControls();
  }
  await fetchTailResults();
}


export function setTailResultView(view) {
  tailState.results.view = view === "history" ? "history" : "current";
  if (typeof showTailError === "function") showTailError("");
  document.getElementById("tailConnectionStatus")?.toggleAttribute("hidden", !tailState.connection.unknown);
  if (tailState.job.selected) renderTailJobProgress(tailState.job.selected);
  renderTailActiveRunBanner();
  tailState.results.loaded = false;
  tailState.results.offset = 0;
  tailState.results.items = [];
  document.querySelectorAll("[data-tail-view]").forEach(button => {
    button.setAttribute("aria-pressed", String(button.dataset.tailView === tailState.results.view));
  });
  const taskContext = document.getElementById("tailTaskContextDetails");
  if (taskContext) taskContext.hidden = tailState.results.view === "history";
  const jobPickerLabel = document.getElementById("tailJobPickerLabel");
  if (jobPickerLabel) jobPickerLabel.hidden = tailState.results.view === "history";
  const resultsHeading = document.getElementById("tailResultsHeading");
  if (resultsHeading) {
    resultsHeading.textContent = "航班方案";
    resultsHeading.hidden = tailState.results.view === "history";
  }
  const historyPanel = document.getElementById("tailHistoryPanel");
  if (historyPanel) {
    historyPanel.hidden = tailState.results.view !== "history";
    if (tailState.results.view !== "history") historyPanel.innerHTML = "";
    else historyPanel.innerHTML = '<div class="tail-history-head"><h3>按任务查看</h3><p class="muted">正在读取历史任务…</p></div>';
  }
  const allHistoryHeading = document.getElementById("tailAllHistoryHeading");
  if (allHistoryHeading) allHistoryHeading.hidden = tailState.results.view !== "history";
  const panel = document.getElementById("tailDiscoveryPanel");
  if (panel) panel.dataset.resultView = tailState.results.view;
  if (typeof syncTailWorkspaceChrome === "function") syncTailWorkspaceChrome();
  document.getElementById("tailResultScopeNote").textContent = tailState.results.view === "history"
    ? "先按历史任务查看查过的路线和结果概况；下方仍可浏览全部已保存报价。"
    : "仅所选任务的已保存报价（含继续任务的此前结果）；更新列表不重新查价。";
  if (tailState.results.view === "history") {
    fetchTailHistoryJobs().catch(() => {
      const historyList = document.getElementById("tailHistoryPanel");
      if (historyList && tailState.results.view === "history" && !historyList.querySelector(".tail-history-job")) {
        historyList.innerHTML = '<div class="tail-history-head"><h3>按任务查看</h3><p class="muted">历史任务读取失败，请稍后刷新重试。</p></div>';
      }
    });
  }
  renderTailResults([]);
  fetchTailResults().catch(() => {});
}


export function updateTailPagination() {
  document.getElementById("tailLoadMoreBtn").hidden = !tailState.results.hasMore;
  document.getElementById("tailPageNote").textContent = tailState.results.hasMore
    ? `已加载 ${tailState.results.items.length} 条，尚有更多。筛选和排序仅作用于已加载报价。`
    : tailState.results.items.length ? `已加载 ${tailState.results.items.length} 条保存报价；不代表平台全量库存。` : "";
}


export async function initializeTailWorkspace() {
  // Hold new submissions until the server confirms whether a job is already running,
  // but present a calm loading state instead of a disconnect warning on first load.
  tailState.connection.booting = true;
  tailState.connection.unknown = false;
  updateTailBusyControls();
  try {
    if (!tailState.form.candidatesLoaded) await fetchTailCandidates();
    await fetchTailSchedules().catch(() => {});
    await fetchTailJobs();
    await resumeLatestTailJob();
    tailState.connection.booting = false;
    tailState.connection.unknown = false;
    updateTailBusyControls();
  }
  catch {
    tailState.connection.booting = false;
    tailState.connection.unknown = true;
    updateTailBusyControls();
    document.getElementById("tailConnectionStatus").hidden = false;
    document.getElementById("tailConnectionStatus").textContent = "暂时无法确认后台任务，正在重连；不会重复发起查询。";
    setTimeout(() => initializeTailWorkspace().catch(error => showTailError(error.message)), 10000);
  }
}

export function pollTailDiscoveryJob(jobId, immediate = false) {
  if (!jobId || tailState.job.activeId !== jobId) return;
  const seq = ++tailState.job.pollSeq;
  if (tailState.job.activeTimer) { clearTimeout(tailState.job.activeTimer); tailState.job.activeTimer = null; }
  tailState.job.activeTimer = setTimeout(async () => {
    const current = () => tailState.job.activeId === jobId && tailState.job.pollSeq === seq;
    let job;
    try {
      job = await tailGetJson(`/api/tail-discovery/jobs/${encodeURIComponent(jobId)}`);
      if (!current()) return;
    } catch (error) {
      if (!current()) return;
      tailState.job.pollFailures++;
      tailState.connection.unknown = true;
      const status = document.getElementById("tailConnectionStatus");
      status.hidden = false;
      status.textContent = "连接中断，后台状态待确认。已保留结果，正在自动重连；请勿重复搜索。";
      if (error.status === 404) {
        // A missing job is authoritative, unlike an offline/timeout response.
        tailState.job.activeId = ""; tailState.job.activeSnapshot = null; tailState.connection.unknown = false;
        tailState.job.pollSeq++;
        status.textContent = "后台已找不到此任务。现有结果已保留，请更新列表或重新搜索。";
        updateTailCancelButton(null);
        renderTailActiveRunBanner();
      }
      updateTailBusyControls();
      if (current()) pollTailDiscoveryJob(jobId);
      return;
    }
    tailState.job.pollFailures = 0; tailState.connection.unknown = false;
    document.getElementById("tailConnectionStatus").hidden = true;
    const done = ![...ACTIVE_TAIL_JOB_STATUSES, "cancelling"].includes(job.status);
    tailState.job.activeSnapshot = done ? null : job;
    if (done) { tailState.job.activeId = ""; tailState.job.pollSeq++; }
    if (tailState.job.selectedId === jobId) {
      tailState.job.selected = job;
      renderTailJobProgress(job);
    }
    renderTailActiveRunBanner();
    updateTailCancelButton(done ? null : job);
    updateTailBusyControls();
    if (job.status === "failed") showTailError(job.error || "查询受阻，已完成结果已保留。");
    // Quote failures do not alter a known running job's status.
    if (tailState.results.view === "current" && tailState.job.selectedId === jobId) {
      await fetchTailResults({background:true}).catch(() => {});
    }
    if (tailState.job.activeId === jobId || done) await fetchTailJobs().catch(() => {});
    if (!done && current()) pollTailDiscoveryJob(jobId);
  }, immediate ? 0 : Math.min(30000, 3500 * 2 ** Math.min(tailState.job.pollFailures, 3)));
}

export function tailRouteHeadline(payload = {}) {
  const route = payload.origin && payload.transfer
    ? `${tailPlaceLabel(payload.origin)} → ${tailPlaceLabel(payload.transfer)}`
    : "路线未记录";
  return [route, payload.departure_date || "日期未记录", payload.provider ? providerLabel(payload.provider) : ""]
    .filter(Boolean).join(" · ");
}

export function tailJobCounterText(job) {
  const progress = job?.progress || job?.result?.progress || {};
  const attempts = progress.attempts || job?.result?.report?.attempts || [];
  const queue = progress.queue?.items || job?.result?.queue?.items || [];
  const attempted = progress.attempted ?? attempts.length;
  const total = progress.total ?? progress.queue?.total ?? queue.length;
  const saved = progress.saved ?? job?.result?.saved ?? 0;
  const scope = job?.payload?.search_scope || (job?.result?.candidate_policy || progress.candidate_policy || {}).search_scope;
  if (scope === "open") return `已保存 ${saved} 条报价 · 开放发现`;
  if (scope === "hybrid") return `已完成 ${attempted} 个查询单元 · 保存 ${saved} 条报价`;
  return `已查 ${attempted}${total ? ` / ${total}` : ""} 个尾段城市 · 保存 ${saved} 条报价`;
}

function activeTailJobSnapshot() {
  const activeId = tailState.job.activeId;
  if (!activeId) return null;
  const candidates = [
    tailState.job.activeSnapshot,
    tailState.job.selected?.job_id === activeId ? tailState.job.selected : null,
    ...(tailState.job.items || []).filter(item => item.job_id === activeId),
  ].filter(Boolean);
  const live = candidates.find(item => [...ACTIVE_TAIL_JOB_STATUSES, "cancelling"].includes(item.status));
  if (!live) return null;
  if (tailState.job.activeSnapshot?.job_id === activeId && live !== tailState.job.activeSnapshot) {
    return {...live, progress: tailState.job.activeSnapshot.progress || live.progress};
  }
  return live;
}

export function renderTailActiveRunBanner() {
  const banner = document.getElementById("tailActiveRunBanner");
  if (!banner) return;
  const job = activeTailJobSnapshot();
  const elsewhere = tailState.results.view === "history"
    || (Boolean(tailState.job.selectedId) && tailState.job.selectedId !== job?.job_id);
  if (!job || !elsewhere) {
    banner.hidden = true;
    banner.innerHTML = "";
    return;
  }
  const id = escapeHtml(job.job_id);
  const stopping = job.status === "cancelling" || tailState.connection.unknown || tailState.connection.submitting;
  banner.hidden = false;
  replaceTailMarkup(banner, `
    <span class="tail-active-dot" aria-hidden="true"></span>
    <div class="tail-active-run-info">
      <strong>后台正在查询：${escapeHtml(tailRouteHeadline(job.payload))}</strong>
      <span>${escapeHtml(tailJobCounterText(job))}${tailState.results.view === "history" ? " · 当前在历史方案页" : " · 下方为另一任务的报价"}</span>
    </div>
    <div class="tail-active-run-actions">
      <button type="button" class="primary compact" data-tail-action="select-active" data-job-id="${id}">回到此任务</button>
      <button type="button" class="ghost compact danger" data-tail-action="cancel" data-job-id="${id}" ${stopping ? "disabled" : ""}>停止</button>
    </div>
  `);
}

export function tailActiveContext() {
  return "";
}

export function renderTailJobProgress(job) {
  const container = document.getElementById("tailJobSummary");
  if (!container) return;
  if (!job) { container.hidden = true; return; }
  if (job.payload?.provider === "both") {
    renderTailBatchProgress(job, container);
    updateTailResultContext();
    return;
  }
  const progress = job.progress || job.result?.progress || {};
  const queue = progress.queue?.items || job.result?.queue?.items || [];
  const attempts = progress.attempts || job.result?.report?.attempts || [];
  const byCity = new Map(attempts.map(item => [item.destination, item]));
  const items = queue.length ? queue.map(item => ({...item, ...(byCity.get(item.destination) || {})})) : attempts;
  const attempted = progress.attempted ?? attempts.length;
  const total = progress.total ?? progress.queue?.total ?? items.length;
  const saved = progress.saved ?? job.result?.saved ?? 0;
  const policy = job.result?.candidate_policy || progress.candidate_policy || {};
  const scope = job.payload?.search_scope || policy.search_scope;
  const active = [...ACTIVE_TAIL_JOB_STATUSES, "cancelling"].includes(job.status);
  if (container.dataset) container.dataset.active = String(active);
  const running = items.find(item => ["running", "started"].includes(item.status));
  const pending = items.filter(item => ["pending", "cancelled_before_query", "running"].includes(item.status)).length;
  const failed = items.filter(item => ["failed", "retryable_failed"].includes(item.status)).length || progress.failed || 0;
  const id = escapeHtml(job.job_id);
  const action = (value, label, primary = false) => `<button type="button" class="${primary ? "primary" : "ghost"} compact"
    data-tail-action="${value}" data-job-id="${id}" data-focus-key="${id}-${value}" ${tailBusy() && value !== "continue" ? "disabled" : ""}>${label}</button>`;
  let actions = "", primaryAction = "";
  if (job.status === "needs_verification") primaryAction = action("continue", "已在浏览器完成验证，继续", true);
  else if (!active) {
    if (pending || job.status === "paused" || job.status === "interrupted" || job.status === "cancelled") primaryAction = action("resume", "继续此任务", true);
    if (failed) {
      if (!primaryAction) primaryAction = action("retry-failed", "重试失败城市", true);
      else actions += action("retry-failed", "重试失败城市");
    }
    if (saved) actions += action("refresh", "重新查价");
    actions += action("explore", "重新查询此任务");
  }
  const p = job.payload || {};
  const condition = tailConditionLabel(p);
  const counter = scope === "open" ? `已保存 ${saved} 条报价 · 开放取样，非全量`
    : scope === "hybrid" ? `已完成 ${attempted} 个查询单元 · 保存 ${saved} 条报价 · 非全量`
      : `已查 ${attempted}${total ? ` / ${total}` : ""} 个尾段城市 · 保存 ${saved} 条报价`;
  const cityShort = code => String(tailPlaceLabel(code) || code || "").replace(/\s*\([A-Z0-9_]+\)$/, "");
  const rideRoute = p.origin && p.transfer ? `${cityShort(p.origin)} → ${cityShort(p.transfer)}` : "目标航段";
  const runningText = running
    ? running.destination === "__OPEN__"
      ? `正在开放发现尾段城市（买到更远城市，只坐 ${rideRoute}）`
      : `正在尝试尾段城市：${tailPlaceLabel(running.destination)}（买到${cityShort(running.destination)}，只坐 ${rideRoute}）`
    : "";
  const progressPct = !scope && total > 0 ? Math.min(100, Math.round((attempted / total) * 100))
    : scope === "candidates" && total > 0 ? Math.min(100, Math.round((attempted / total) * 100)) : 0;
  const cooling = Boolean(active && progress.cooling && progress.cooldown_until);
  const cooldownHtml = cooling ? `
    <div class="tail-cooldown-box">
      <div class="tail-cooldown-row">
        <span>批次间防限流冷却中 · 剩余 <strong id="tailCooldownCountdown" data-until="${escapeHtml(progress.cooldown_until)}">--:--</strong></span>
        <button type="button" class="ghost compact" data-tail-action="skip-cooldown" data-job-id="${id}" data-provider="${escapeHtml(job.payload?.provider || "")}">跳过等待，继续查</button>
      </div>
      <small>已完成的结果已保存在下方，不会重复查询已完成城市；也可随时停止。</small>
    </div>` : "";
  container.hidden = false;
  replaceTailMarkup(container, `
    <div class="tail-job-head">
      <div class="tail-job-title">
        <span class="tail-job-badge ${active ? "is-running" : ""}">${escapeHtml(tailJobStatusLabel(job.status))}</span>
        <strong>${escapeHtml(tailRouteHeadline(p))}</strong>
      </div>
      <span class="tail-job-counter" role="status">${escapeHtml(counter)}</span>
      ${primaryAction ? `<div class="tail-job-actions">${primaryAction}</div>` : ""}
    </div>
    ${progressPct > 0 && active ? `<div class="tail-job-progress-track" aria-hidden="true"><span style="width:${progressPct}%"></span></div>` : ""}
    ${primaryAction && job.status !== "needs_verification" ? '<p class="tail-task-action-note">沿用此任务的原条件，保留已完成结果；不会使用正在编辑的新条件。</p>' : ""}
    ${cooldownHtml || (runningText ? `<p class="tail-job-current-step">${escapeHtml(runningText)}</p>` : "")}
    ${job.status !== "finished" && (!cooling || job.error) ? `<p class="tail-job-message">${escapeHtml(job.error || (!cooling ? progress.message : "") || "等待后台更新进度")}${loginErrorActionHtml(job.error, job.payload?.provider || "ctrip")}</p>` : ""}
    ${job.status === "needs_verification" ? '<p class="tail-warning">请在已打开的查询浏览器中人工完成验证，再点击继续。本页不会自动绕过验证。</p>' : ""}
    <details data-disclosure="job-${id}"><summary data-focus-key="job-details-${id}">任务详情与操作${failed ? ` · ${failed} 项待重试` : ""}</summary>
      <p class="muted">${escapeHtml(condition)}</p>
      ${job.status === "finished" ? `<p class="tail-job-message">${escapeHtml(progress.message || "任务已完成；已保存报价仍需复核。")}</p>` : ""}
      ${actions ? `<div class="tail-job-actions">${actions}</div><p class="muted">以上操作使用此任务的原条件，不使用正在编辑的新条件。</p>` : ""}
      <details data-disclosure="cities-${id}"><summary>城市进度与检索依据</summary>
        ${renderTailPriorities(policy)}
        <div class="tail-job-candidates">${items.map(renderTailJobCandidate).join("") || '<p class="muted">暂无城市明细。</p>'}</div>
      </details>
    </details>`);
  updateTailResultContext();
  renderLoginGuideBanner();
  syncCooldownTimer();
}

export function syncCooldownTimer() {
  if (tailState.job.cooldownTimer) {
    clearInterval(tailState.job.cooldownTimer);
    tailState.job.cooldownTimer = null;
  }
  const update = () => {
    const node = typeof document !== "undefined" ? document.getElementById("tailCooldownCountdown") : null;
    if (!node) return false;
    const untilMs = Date.parse(node.dataset?.until || "");
    if (!Number.isFinite(untilMs)) return false;
    const remaining = Math.max(0, Math.ceil((untilMs - Date.now()) / 1000));
    const mm = String(Math.floor(remaining / 60)).padStart(2, "0");
    const ss = String(remaining % 60).padStart(2, "0");
    node.textContent = `${mm}:${ss}`;
    return remaining > 0;
  };
  if (!update()) return;
  const timer = setInterval(() => {
    if (!update() && tailState.job.cooldownTimer === timer) {
      clearInterval(timer);
      tailState.job.cooldownTimer = null;
    }
  }, 1000);
  timer?.unref?.();
  tailState.job.cooldownTimer = timer;
}

export async function startInlineTailRecheck(resultId) {
  const id = String(resultId || "").trim();
  if (!id || tailState.results.recheckingIds.has(id)) return;
  tailState.results.recheckingIds.add(id);
  renderTailResults(tailState.results.items);
  try {
    const response = await fetchApi(`/api/tail-discovery/results/${encodeURIComponent(id)}/recheck`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: "{}", timeoutMs: 20000,
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "复核启动失败，请稍后重试");
    if (!data.job_id) throw new Error("复核任务未返回任务编号");
    let job = data;
    const isActive = value => [...ACTIVE_TAIL_JOB_STATUSES, "cancelling", "queued"].includes(String(value || ""));
    for (let i = 0; i < 80 && isActive(job.status) && job.status !== "needs_verification"; i++) {
      await new Promise(resolve => setTimeout(resolve, i === 0 ? 500 : 1500));
      job = await tailGetJson(`/api/tail-discovery/jobs/${encodeURIComponent(data.job_id)}`);
    }
    await fetchTailResults({ background: true }).catch(() => {});
    if (job.status === "needs_verification") {
      showTailError("复核触发平台人机验证，请先在打开的浏览器中完成验证后重新复核");
      return;
    }
    if (isActive(job.status)) {
      notifyComplete("复核仍在后台继续，完成后可刷新页面查看最新报价", { kind: "warning", durationMs: 4800 });
      return;
    }
    const fresh = await tailGetJson(`/api/tail-discovery/results?job_id=${encodeURIComponent(data.job_id)}&limit=50`).catch(() => ({ results: [] }));
    const freshQuotes = Array.isArray(fresh.results) ? fresh.results : [];
    if (freshQuotes.length) {
      const freshIds = new Set(freshQuotes.map(item => String(item.id)));
      const originalIndex = tailState.results.items.findIndex(item => String(item.id) === id);
      const next = tailState.results.items.filter(item => String(item.id) !== id && !freshIds.has(String(item.id)));
      const insertAt = originalIndex >= 0 ? Math.min(originalIndex, next.length) : next.length;
      next.splice(insertAt, 0, ...freshQuotes);
      tailState.results.items = next;
      renderTailResults(tailState.results.items);
    }
    const outcome = tailState.results.items.find(item => String(item.id) === id)?.recheck_outcome?.status;
    if (freshQuotes.length || outcome === "found") {
      notifyComplete("复核完成，已原位更新报价");
    } else if (outcome === "inconclusive") {
      notifyComplete("本次复核未能确认原行程，原记录已保留并标注", { kind: "warning", durationMs: 4200 });
    } else {
      notifyComplete("复核未返回新报价，原记录已保留并标记价格过期", { kind: "warning", durationMs: 4200 });
    }
  } catch (error) {
    showTailError(error.message || "复核失败，请稍后重试");
  } finally {
    tailState.results.recheckingIds.delete(id);
    renderTailResults(tailState.results.items);
  }
}

export function renderTailPriorities(policy, inline = false) {
  if (policy.ranking !== "contextual_history_v1") return "";
  const pending = policy.next_candidates || [];
  const rows = (pending.length ? pending : (policy.priority_trace || []).slice(-10)).slice(0, 10);
  const calls = policy.provider_calls || {};
  const content = `<p class="muted">${policy.provider_calls_supported === false
    ? "携程浏览器调用数未计量，请使用城市数和运行时间预算。"
    : `本轮平台调用尝试 ${escapeHtml(String(calls.used || 0))} / ${calls.limit ? escapeHtml(String(calls.limit)) : "不限"}，含初始基准、开放/定向搜索及同航班补查；不代表平台扣费次数。`}每批更新排序，保留新城市探索机会。</p>
    <strong>历史优先级与调用预算（规则估计，非可售保证）</strong>
    <strong>${pending.length ? "待查城市的优先顺序" : "最近已查询城市的决策依据"}</strong>
    <ol>${rows.map(row => `<li><strong>${escapeHtml(airportCodeDisplayText(row.destination))}</strong>：${escapeHtml((row.reasons || []).join("；"))}</li>`).join("")}</ol>
    ${!rows.length ? '<p class="muted">暂无定向候选；开放查询未返回不代表无航线。</p>' : ""}`;
  if (inline) return `<section class="tail-priority-details">${content}</section>`;
  return `<details class="tail-priority-details" data-disclosure="priorities">
    <summary>历史优先级与调用预算（规则估计，非可售保证）</summary>${content}</details>`;
}

export function renderTailBatchProgress(job, container) {
  const progress = job.progress || job.result?.progress || {};
  const children = job.result?.children || progress.children || [];
  const active = [...ACTIVE_TAIL_JOB_STATUSES, "cancelling"].includes(job.status);
  if (container.dataset) container.dataset.active = String(active);
  const id = escapeHtml(job.job_id);
  const action = (value, label, primary = false) => `<button type="button" class="${primary ? "primary" : "ghost"} compact" data-tail-action="${value}"
    data-job-id="${id}" data-focus-key="${id}-${value}" ${tailBusy() && value !== "continue" ? "disabled" : ""}>${label}</button>`;
  let actions = "", primaryAction = "";
  if (job.status === "needs_verification") primaryAction = action("continue", "已完成携程人工验证，继续", true);
  const failedProviders = children.filter(child => child.status === "failed");
  const hasPending = job.status !== "finished" && (["paused", "interrupted", "cancelled"].includes(job.status)
    || children.some(child => ["paused", "interrupted", "cancelled"].includes(child.status)
      || (child.progress?.queue?.items || []).some(item => ["pending", "cancelled_before_query"].includes(item.status))
    )
  );
  if (!active) {
    if (failedProviders.length) {
      const label = failedProviders.length === 1 ? `重试${escapeHtml(providerLabel(failedProviders[0].provider))}` : "重试失败平台";
      primaryAction = action("retry-failed", label, true);
    }
    if (hasPending) {
      if (primaryAction) actions += action("resume", "继续未查项");
      else primaryAction = action("resume", "继续未查项", true);
    }
  }
  const recoveryNote = failedProviders.length && hasPending
    ? "重试只运行失败平台；继续只处理未查项。均沿用原条件并保留已存结果。"
    : failedProviders.length ? "只重试失败平台，沿用原任务条件并保留已存结果。"
      : "沿用原任务条件，继续未查项；已存结果保留。";
  const coolingChild = children.find(child => child.status === "running" && child.progress?.cooling && child.progress?.cooldown_until);
  container.hidden = false;
  replaceTailMarkup(container, `
    <div class="tail-job-head">
      <div class="tail-job-title">
        <span class="tail-job-badge ${active ? "is-running" : ""}">${escapeHtml(tailJobStatusLabel(job.status))}</span>
        <strong>${escapeHtml(tailRouteHeadline(job.payload))}</strong>
      </div>
      <span class="tail-job-counter" role="status">已保存 ${escapeHtml(String(progress.saved ?? job.result?.saved ?? 0))} 条报价</span>
      ${primaryAction ? `<div class="tail-job-actions">${primaryAction}</div>` : ""}</div>
    ${primaryAction && job.status !== "needs_verification" ? `<p class="tail-task-action-note">${recoveryNote}</p>` : ""}
    <p class="tail-job-message">${escapeHtml(job.error || progress.message || (active ? "正在创建携程与飞猪子任务…" : "双平台查询已结束"))}${loginErrorActionHtml(job.error, "ctrip")}</p>
    ${coolingChild ? `<div class="tail-cooldown-box"><div class="tail-cooldown-row"><span>${escapeHtml(providerLabel(coolingChild.provider))} 批次间冷却中 · 剩余 <strong id="tailCooldownCountdown" data-until="${escapeHtml(coolingChild.progress.cooldown_until)}">--:--</strong>（其他平台结果可先查看）</span><button type="button" class="ghost compact" data-tail-action="skip-cooldown" data-job-id="${id}" data-provider="${escapeHtml(coolingChild.provider || "")}">跳过等待，继续查</button></div></div>` : ""}
    <div class="tail-provider-progress">${children.map(child => {
      const p = child.payload || {}, cp = child.progress || {};
      const scope = p.search_scope === "open" ? "开放发现 · 非全量" : p.search_scope === "hybrid" ? "开放 + 定向补查 · 非全量" : "候选城市查询";
      const statusLabel = cp.cooling && child.status === "running" ? "冷却等待中" : tailJobStatusLabel(child.status);
      return `<details class="tail-provider-progress-card" data-disclosure="child-${escapeHtml(child.job_id)}">
        <summary><strong>${escapeHtml(providerLabel(child.provider))} · ${escapeHtml(statusLabel)}</strong>
          <span>${escapeHtml(scope)} · 已保存 ${escapeHtml(String(child.saved || 0))} 条${child.reused ? " · 保留此前结果" : ""}</span>
          ${child.error ? `<span class="tail-warning">${escapeHtml(child.error)}${loginErrorActionHtml(child.error, child.provider || "ctrip")}</span>` : ""}</summary>
        <div class="tail-provider-progress-body">
          ${child.error ? "" : `<p class="muted">${escapeHtml(cp.message || "等待平台返回进度")}</p>`}
          <p>运行时间上限：${escapeHtml(String(p.max_minutes || "不限"))} 分钟；${p.provider === "feizhu"
            ? `本轮调用上限：${escapeHtml(String(p.max_provider_calls || "不限"))}`
            : `本轮城市上限：${escapeHtml(String(p.max_candidates || "不限"))}`}</p>
          ${renderTailPriorities(cp.candidate_policy || {}, true)}
          <div class="tail-job-candidates">${(cp.queue?.items || cp.attempts || []).map(renderTailJobCandidate).join("")}</div>
        </div></details>`;
    }).join("")}</div>
    ${job.status === "needs_verification" ? '<p class="tail-warning">请在携程浏览器中人工完成验证。飞猪无需等待；此按钮不会绕过平台验证。</p>' : ""}
    ${actions ? `<div class="tail-job-actions">${actions}</div>` : ""}
    ${!active ? `<details data-disclosure="job-${id}"><summary>任务操作</summary>
      <div class="tail-job-actions">${action("refresh", "重新查价")}${action("explore", "重新查询两个平台")}</div>
      <p class="muted">使用原任务条件，预算按平台分别计算；不会使用上方尚未提交的新条件。</p></details>` : ""}`);
  renderLoginGuideBanner();
  syncCooldownTimer();
}

export function renderTailJobCandidate(item) {
  const destination = String(item.destination || "").toUpperCase();
  const status = String(item.status || "pending");
  const label = tailAttemptStatusLabel(status);
  const price = item.price || item.last_price;
  const detail = price ? formatCurrencyAmount(item.currency || "CNY", price) : tailAttemptPhaseLabel(item.phase || item.last_phase || "");
  return `
    <div class="tail-job-candidate">
      <span>${escapeHtml(destination === "__OPEN__" ? "开放目的地查询" : airportCodeDisplayText(destination))}</span>
      <strong class="tail-job-state ${escapeHtml(status)}">${escapeHtml(label)}</strong>
      <small>${escapeHtml(detail || "")}</small>
    </div>
  `;
}

export function tailJobStatusLabel(status) {
  return {
    queued: "排队中",
    running: "查询中",
    needs_verification: "等待人工验证",
    finished: "已完成",
    failed: "失败",
    cancelled: "已取消",
    interrupted: "已中断",
    paused: "已停止，可继续",
    partial: "部分平台未完成",
    cancelling: "正在取消",
  }[status] || status || "-";
}

export function tailAttemptStatusLabel(status) {
  return {
    matched: "已命中",
    saved: "已保存",
    no_match: "未命中",
    failed: "失败",
    retryable_failed: "可重试",
    validation_failed: "校验失败",
    recheck_inconclusive: "复核无法确认（可重试）",
    provider_call_budget: "达到平台调用预算",
    cache_skipped: "缓存跳过",
    running: "查询中",
    pending: "等待中",
    started: "已开始",
  }[status] || status || "-";
}

export function tailAttemptPhaseLabel(phase) {
  return {
    no_transfer_match: "未找到指定中转",
    no_via_transfer: "有航班但不经过中转点",
    route_absent: "确认无航班",
    airline_filtered: "航司筛选不匹配",
    parse_incomplete: "结果加载或解析不完整",
    search_incomplete: "搜索覆盖不完整，可重试；不代表无航线",
    search_inconclusive: "本次未发现，覆盖未确认，可重试",
    date_mismatch: "结果日期与请求不一致",
    date_unconfirmed: "结果日期证据不足，可重试",
    negative_cache: "近期无结果缓存",
    price_filtered: "超出价格上限",
    departure_time_filtered: "不在起飞时间范围",
    query_failed: "查询失败",
    opening_results: "打开结果页",
    parsing_network: "解析航班",
    matched: "已找到路线",
    batch_started: "本批次已开始",
    running: "查询中",
  }[phase] || phase || "";
}

export function updateTailCancelButton(job) {
  const button = document.getElementById("tailCancelBtn");
  if (!button) return;
  const active = Boolean(job?.job_id) && [...ACTIVE_TAIL_JOB_STATUSES, "cancelling"].includes(job.status);
  button.hidden = !active;
  button.disabled = !active || job.status === "cancelling";
  const p = job?.payload || {};
  const route = p.origin && p.transfer ? `（${tailPlaceLabel(p.origin)} → ${tailPlaceLabel(p.transfer)}）` : "";
  button.textContent = job?.status === "cancelling" ? "正在停止…" : `停止查询${route}`;
}

export async function fetchTailResults({append = false, background = false} = {}) {
  if (!document.getElementById("tailResults")) return;
  const requestId = ++tailState.results.request;
  const view = tailState.results.view, jobId = tailState.job.selectedId;
  if (view === "current" && !jobId) {
    tailState.results.loaded = true; tailState.results.items = []; tailState.results.hasMore = false;
    renderTailResults([]); updateTailPagination(); return;
  }
  document.getElementById("tailLoadMoreBtn").disabled = true;
  try {
    let offset = append ? tailState.results.offset : 0, rows = [], more = false;
    // Preserve the amount already loaded when refreshing during a running task.
    const target = !append && background ? Math.max(200, tailState.results.offset) : offset + 200;
    do {
      const params = new URLSearchParams({limit:"200", offset:String(offset)});
      if (view === "current") params.set("job_id", jobId);
      const data = await tailGetJson(`/api/tail-discovery/results?${params}`);
      if (requestId !== tailState.results.request) return;
      const batch = data.results || [];
      rows.push(...batch);
      offset = data.next_offset ?? offset + batch.length;
      more = Boolean(data.has_more) && batch.length > 0;
    } while (!append && more && offset < target);
    if (requestId !== tailState.results.request || view !== tailState.results.view || jobId !== tailState.job.selectedId) return;
    const combined = append ? [...tailState.results.items, ...rows] : rows;
    tailState.results.items = [...new Map(combined.map(row => [row.id, row])).values()];
    tailState.results.offset = offset; tailState.results.hasMore = more; tailState.results.loaded = true;
    const listError = document.getElementById("tailListError");
    if (listError) listError.hidden = true;
    updateTailDateFilter(tailState.results.items);
    renderTailResults(tailState.results.items);
    updateTailPagination();
  } catch (error) {
    if (requestId === tailState.results.request) {
      const listError = document.getElementById("tailListError");
      if (listError) {
        listError.hidden = false;
        listError.textContent = "报价列表更新失败，已保留现有结果。可点“刷新已存结果”重试。";
      }
    }
    throw error;
  } finally {
    if (requestId === tailState.results.request) document.getElementById("tailLoadMoreBtn").disabled = false;
  }
}

export async function fetchTailJobs() {
  const data = await tailGetJson("/api/tail-discovery/jobs?limit=20");
  tailState.job.items = data.jobs || [];
  if (!tailState.job.selectedId && tailState.job.items.length) {
    tailState.job.selected = tailState.job.items[0];
    tailState.job.selectedId = tailState.job.selected.job_id;
  }
  renderTailJobPicker();
  if (tailState.results.view === "history") fetchTailHistoryJobs().catch(() => {});
  updateWorkspaceTabs();
}

export async function fetchTailHistoryJobs() {
  const data = await tailGetJson("/api/tail-discovery/jobs?limit=100");
  tailState.job.historyItems = data.jobs || [];
  renderTailHistoryJobs();
}

export function tailHistoryEffectiveCandidates(job) {
  const sources = [job.result?.effective_candidates, job.progress?.effective_candidates, job.result?.progress?.effective_candidates];
  for (const source of sources) {
    if (Array.isArray(source)) return source.length;
    const value = Number(source);
    if (Number.isFinite(value) && value > 0) return value;
  }
  return null;
}

export function tailHistoryScopeLabel(job) {
  const payload = job.payload || {};
  const scope = payload.search_scope || "candidates";
  if (scope === "open") return "开放目的地发现";
  const effective = tailHistoryEffectiveCandidates(job);
  const fallback = Array.isArray(payload.candidates) ? payload.candidates.length : 0;
  if (scope === "hybrid") return effective ? `开放发现 + 实际补查 ${effective} 个城市` : `开放发现 + ${fallback} 个种子城市`;
  return effective ? `实际查询 ${effective} 个城市` : `${fallback} 个尾段城市`;
}

export function tailHistorySavedCount(job) {
  return job.result?.saved ?? job.progress?.saved ?? 0;
}

export function tailHistoryResultState(job) {
  const status = String(job.status || "");
  const saved = tailHistorySavedCount(job);
  if (["cancelled", "cancelling"].includes(status)) {
    return saved ? { label: `已取消 · 保存 ${saved} 条`, tone: "neutral" } : { label: "已取消 · 未保存报价", tone: "neutral" };
  }
  if (["failed", "needs_verification"].includes(status)) {
    return saved ? { label: `待人工验证 · 保存 ${saved} 条`, tone: "alert" } : { label: "待人工验证", tone: "alert" };
  }
  if (status === "finished") {
    return saved ? { label: `有报价 · 保存 ${saved} 条`, tone: "good" } : { label: "无报价", tone: "quiet" };
  }
  if (["queued", "running"].includes(status) && !saved) return { label: "查询中 · 暂无保存报价", tone: "warn" };
  if (saved) return { label: `部分完成 · 保存 ${saved} 条`, tone: "warn" };
  return { label: "无报价", tone: "quiet" };
}

export function tailHistoryCityName(code) {
  const entries = typeof AIRPORT_SUGGESTIONS === "undefined" ? [] : AIRPORT_SUGGESTIONS;
  const entry = entries.find(item => item.code === String(code || "").toUpperCase());
  return entry ? entry.city : String(code || "");
}

export function tailHistoryDestinationPreview(payload) {
  const scope = payload.search_scope || "candidates";
  if (scope === "open") return "开放目的地发现";
  const cities = (Array.isArray(payload.candidates) ? payload.candidates : []).map(tailHistoryCityName).filter(Boolean);
  if (!cities.length) return scope === "hybrid" ? "开放目的地发现" : "未记录尾段城市";
  const preview = cities.slice(0, 3).join(" / ") + (cities.length > 3 ? ` +${cities.length - 3}` : "");
  return scope === "hybrid" ? `开放发现 + ${preview}` : preview;
}

export function tailHistoryConditionsSnapshot(payload) {
  const scope = payload.search_scope || "candidates";
  const scopeText = { candidates: "指定城市", open: "开放发现（非全量）", hybrid: "开放发现 + 定向补查" }[scope] || scope;
  const feizhuText = payload.provider === "both"
    ? `；飞猪：${({ candidates: "同城市查询", open: "开放发现（非全量）", hybrid: "开放 + 定向补查" })[payload.feizhu_search_scope || "open"] || "开放发现"}`
    : "";
  const items = [
    ["路线", payload.origin && payload.transfer ? `${tailPlaceLabel(payload.origin)} → ${tailPlaceLabel(payload.transfer)}` : "未记录"],
    ["出发日期", payload.departure_date || "未记录"],
    ["平台", payload.provider ? providerLabel(payload.provider) : "未记录"],
    ["检索范围", `${scopeText}${feizhuText}`],
    ["尾段城市", tailHistoryDestinationPreview(payload)],
  ];
  if (payload.cabin) items.push(["舱位", cabinLabel(payload.cabin)]);
  if (payload.passengers) items.push(["人数", `${payload.passengers} 人`]);
  if (Object.hasOwn(payload, "max_price")) items.push(["价格上限", payload.max_price ? `¥${payload.max_price}` : "不限"]);
  return `<dl class="tail-history-conditions">${items.map(([term, value]) => `<div><dt>${escapeHtml(term)}</dt><dd>${escapeHtml(String(value))}</dd></div>`).join("")}</dl>`;
}

export function tailHistorySortKey(job, field) {
  const payload = job.payload || {};
  if (field === "origin") return tailPlaceLabel(payload.origin) || "";
  if (field === "transfer") return tailPlaceLabel(payload.transfer) || "";
  return payload.departure_date || "9999-12-31";
}

export function sortTailHistoryJobs(jobs) {
  const field = tailState.results.historySort || "date";
  const fields = field === "origin" ? ["origin", "transfer", "date"]
    : field === "transfer" ? ["transfer", "origin", "date"]
      : ["date", "origin", "transfer"];
  const collator = new Intl.Collator("zh-Hans-CN", { numeric: true });
  return [...jobs].sort((a, b) => {
    for (const key of fields) {
      const diff = collator.compare(tailHistorySortKey(a, key), tailHistorySortKey(b, key));
      if (diff) return diff;
    }
    return 0;
  });
}

export function renderTailHistoryJobs() {
  const panel = document.getElementById("tailHistoryPanel");
  if (!panel) return;
  const jobs = tailState.job.historyItems || [];
  if (!jobs.length) {
    panel.innerHTML = '<div class="tail-history-head"><h3>按任务查看</h3></div><p class="muted tail-history-empty">暂无历史任务。</p>';
    return;
  }
  const sort = tailState.results.historySort || "date";
  const sortButton = (value, label) => `<button type="button" data-history-sort="${value}" aria-pressed="${sort === value}">${label}</button>`;
  panel.innerHTML = `<div class="tail-history-head"><h3>按任务查看</h3>
      <div class="tail-history-sort" role="group" aria-label="历史记录排序">${sortButton("date", "出发日期")}${sortButton("origin", "出发地")}${sortButton("transfer", "到达地")}</div>
    </div>
    <div class="tail-history-list">${groupTailHistoryJobs(sortTailHistoryJobs(jobs)).map(renderTailHistoryGroup).join("")}</div>`;
}

export function tailHistoryPriceText(value) {
  const minPrice = Number(value);
  return Number.isFinite(minPrice) && minPrice > 0
    ? `最低 ¥${Number.isInteger(minPrice) ? minPrice : minPrice.toFixed(2)}` : "暂无最低价";
}

export function tailHistoryGroupKey(job) {
  const payload = job.payload || {};
  return [payload.origin || "", payload.transfer || "", payload.departure_date || ""].join("|");
}

export function groupTailHistoryJobs(jobs) {
  const groups = new Map();
  for (const job of jobs) {
    const key = tailHistoryGroupKey(job);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(job);
  }
  return [...groups.values()];
}

export function tailHistoryGroupState(jobs) {
  const totalSaved = jobs.reduce((sum, job) => sum + tailHistorySavedCount(job), 0);
  const hasMinPrice = jobs.some(job => Number(job.min_price) > 0);
  if (totalSaved > 0) return { label: hasMinPrice ? `有报价 · 共保存 ${totalSaved} 条` : `已保存 ${totalSaved} 条`, tone: "good" };
  if (jobs.some(job => ["failed", "needs_verification"].includes(String(job.status)))) return { label: "待人工验证", tone: "alert" };
  if (jobs.some(job => ["queued", "running"].includes(String(job.status)))) return { label: "查询中", tone: "warn" };
  if (jobs.every(job => ["cancelled", "cancelling"].includes(String(job.status)))) return { label: "已取消 · 未保存报价", tone: "neutral" };
  return { label: "无报价", tone: "quiet" };
}

export function renderTailHistoryGroup(jobs) {
  if (jobs.length === 1) return renderTailHistoryJob(jobs[0]);
  const payload = jobs[0].payload || {};
  const route = `${tailPlaceLabel(payload.origin)} → ${tailPlaceLabel(payload.transfer)}`;
  const state = tailHistoryGroupState(jobs);
  const prices = jobs.map(job => Number(job.min_price)).filter(value => Number.isFinite(value) && value > 0);
  const totalSaved = jobs.reduce((sum, job) => sum + tailHistorySavedCount(job), 0);
  const priceText = prices.length
    ? tailHistoryPriceText(Math.min(...prices))
    : (totalSaved > 0 ? `共保存 ${totalSaved} 条 · 展开查看` : "暂无最低价");
  const latest = jobs.reduce((a, b) => (String(a.updated_at || a.created_at || "") >= String(b.updated_at || b.created_at || "") ? a : b));
  return `<details class="tail-history-group" data-disclosure="history-group-${escapeHtml(tailHistoryGroupKey(jobs[0]))}">
    <summary class="tail-history-job-summary">
      <span class="tail-history-route"><strong>${escapeHtml(route)}</strong><small>${jobs.length} 次查询</small></span>
      <span class="tail-history-price"><strong>${escapeHtml(payload.departure_date || "日期未记录")}</strong><small>${escapeHtml(priceText)}</small></span>
      <span class="tail-history-status"><strong class="tail-history-state ${escapeHtml(state.tone)}">${escapeHtml(state.label)}</strong><small>最近：${escapeHtml(tailJobStatusLabel(String(latest.status || "")))}</small></span>
    </summary>
    <div class="tail-history-group-body">${jobs.map(renderTailHistoryJob).join("")}</div>
  </details>`;
}

export function renderTailHistoryJob(job) {
  const payload = job.payload || {};
  const progress = job.progress || {};
  const status = String(job.status || "unknown");
  const attempted = progress.attempted ?? job.result?.progress?.attempted ?? 0;
  const total = progress.total ?? job.result?.progress?.total ?? (Array.isArray(payload.candidates) ? payload.candidates.length : 0);
  const message = job.error || progress.message || (Array.isArray(job.result?.errors) ? job.result.errors[0] : "") || "";
  const route = `${tailPlaceLabel(payload.origin)} → ${tailPlaceLabel(payload.transfer)}`;
  const state = tailHistoryResultState(job);
  const savedCount = tailHistorySavedCount(job);
  const priceText = Number(job.min_price) > 0
    ? tailHistoryPriceText(job.min_price)
    : (savedCount > 0 ? `已保存 ${savedCount} 条 · 展开查看` : "暂无最低价");
  return `<details class="tail-history-job" data-disclosure="history-job-${escapeHtml(job.job_id)}" data-job-id="${escapeHtml(job.job_id)}">
    <summary class="tail-history-job-summary">
      <span class="tail-history-route"><strong>${escapeHtml(route)}</strong><small>${escapeHtml(tailJobStatusLabel(status))} · ${escapeHtml(tailHistoryScopeLabel(job))}</small></span>
      <span class="tail-history-price"><strong>${escapeHtml(payload.departure_date || "日期未记录")}</strong><small>${escapeHtml(priceText)}</small></span>
      <span class="tail-history-status"><strong class="tail-history-state ${escapeHtml(state.tone)}">${escapeHtml(state.label)}</strong><small>已查 ${escapeHtml(String(attempted))}${total ? ` / ${escapeHtml(String(total))}` : ""}</small></span>
    </summary>
    <div class="tail-history-job-body">
      ${message ? `<p class="tail-history-message">${escapeHtml(message)}</p>` : ""}
      <div class="tail-history-snapshot"><h4>查询条件</h4>${tailHistoryConditionsSnapshot(payload)}</div>
      <div class="tail-history-actions"><button type="button" class="ghost compact" data-history-select-job="${escapeHtml(job.job_id)}">查看此任务</button></div>
      <div class="tail-history-job-results" aria-live="polite"></div>
    </div>
  </details>`;
}

export async function loadTailHistoryJobResults(details) {
  if (!details || details.dataset.loaded === "true") return;
  const jobId = details.dataset.jobId;
  const target = details.querySelector(".tail-history-job-results");
  if (!jobId || !target) return;
  details.dataset.loaded = "true";
  target.innerHTML = '<p class="muted">正在读取该次查询的报价…</p>';
  try {
    const data = await tailGetJson(`/api/tail-discovery/results?job_id=${encodeURIComponent(jobId)}&limit=200&offset=0`);
    const rows = data.results || [];
    if (!rows.length) {
      target.innerHTML = '<p class="muted">该任务未保存符合条件的报价。</p>';
      return;
    }
    const state = rows.every(item => !tailQuoteFresh(item)) ? "stale" : "";
    target.innerHTML = renderTailOptionList(rows, state);
  } catch (error) {
    details.dataset.loaded = "";
    target.innerHTML = `<p class="tail-warning">历史报价读取失败：${escapeHtml(error.message)}</p>`;
  }
}

export function showTailError(message) {
  const el = document.getElementById("tailActionError");
  if (el) { el.textContent = message; el.hidden = !message; }
  if (message) notifyComplete(message, {kind: "warning", durationMs: 5200});
}

export function startTailJobPolling(job, immediate = true) {
  tailState.connection.submitting = false;
  tailState.job.activeId = job.job_id || "";
  tailState.job.activeSnapshot = tailState.job.activeId ? job : null;
  tailState.job.selectedId = tailState.job.activeId;
  tailState.job.selected = job;
  tailState.job.pollFailures = 0;
  tailState.connection.unknown = false;
  document.getElementById("tailConnectionStatus").hidden = true;
  renderTailJobPicker();
  renderTailJobProgress(job);
  renderTailActiveRunBanner();
  updateTailCancelButton(job);
  updateTailBusyControls();
  resetTailResultDisclosure();
  clearTailResultFilters();
  setTailResultView("current");
  pollTailDiscoveryJob(tailState.job.activeId, immediate);
}

export async function handleTailJobAction(action, jobId) {
  if (!jobId) return;
  const restart = ["resume", "refresh", "explore"].includes(action);
  const data = await tailPostJob(`/api/tail-discovery/jobs/${encodeURIComponent(jobId)}/${restart ? "restart" : action}`, {
    headers:{"Content-Type":"application/json"},
    ...(restart ? {body:JSON.stringify({mode:action})} : {}),
  });
  if (action !== "cancel") startTailJobPolling(data);
  else {
    const stillRunning = [...ACTIVE_TAIL_JOB_STATUSES, "cancelling"].includes(data.status);
    tailState.job.activeSnapshot = stillRunning ? data : null;
    if (!stillRunning) tailState.job.activeId = "";
    if (tailState.job.selectedId === data.job_id) {
      tailState.job.selected = data;
      renderTailJobProgress(data);
    }
    renderTailActiveRunBanner();
    updateTailCancelButton(stillRunning ? data : null);
  }
  fetchTailJobs().catch(() => {});
}

export async function resumeLatestTailJob() {
  const data = await tailGetJson("/api/tail-discovery/jobs/latest");
  const job = data.job;
  tailState.connection.unknown = false;
  document.getElementById("tailConnectionStatus").hidden = true;
  if (job && [...ACTIVE_TAIL_JOB_STATUSES, "cancelling"].includes(job.status)) startTailJobPolling(job);
  else {
    updateTailBusyControls();
    if (tailState.job.selected) renderTailJobProgress(tailState.job.selected);
    await fetchTailResults().catch(() => {});
    // Keep the search form open and aligned with restored task conditions so the
    // collapsed summary never disagrees with the result route below.
    const originInput = document.getElementById("tailOriginInput");
    if (!tailState.form.touched && originInput && !String(originInput.value || "").trim() && tailState.job.selected?.payload?.origin) {
      loadSelectedTailJobConditions({ openEditor: false });
    }
  }
}

export function updateTailDateFilter(results) {
  const select = document.getElementById("tailDateFilter");
  if (!select) return;
  const previous = select.value;
  const dates = Array.from(new Set((results || []).map((item) => item.departure_date).filter(Boolean))).sort();
  if (previous && !dates.includes(previous)) dates.push(previous);
  select.innerHTML = '<option value="">全部日期</option>' + dates
    .map((date) => `<option value="${escapeHtml(date)}">${escapeHtml(date)}</option>`)
    .join("");
  select.value = previous;
}

export function compareTailResults(left, right) {
  if (left.currency !== right.currency) return String(left.currency || "CNY").localeCompare(String(right.currency || "CNY"));
  const sortMode = document.getElementById("tailSortSelect")?.value || "price";
  if (sortMode === "time") {
    return String(right.observed_at || "").localeCompare(String(left.observed_at || ""));
  }
  if (sortMode === "confidence") {
    return tailResultConfidenceScore(right) - tailResultConfidenceScore(left)
      || Number(left.price || 0) - Number(right.price || 0);
  }
  return Number(left.price || 0) - Number(right.price || 0);
}
