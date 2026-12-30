import { airportCodeDisplayText, airportShortLabel } from "../airport_ui.js";
import { responseErrorMessage, fetchApi } from "./api.js";
import { dashboardState, workspaceState, tailState } from "./store.js";
import { STATUS_LABELS, ACTIVE_TAIL_JOB_STATUSES, cabinLabel, formatCurrencyAmount, transferPolicyLabel, cleanDisplayText, escapeHtml, notifyComplete, renderSessionHints, closeActiveConfirm } from "./common.js";
import { syncProviderCapabilities } from "./route_form.js";
import { updateTailFormSummary, updateTailSearchScope } from "./tail_form.js";
import { updateWorkspaceTabs } from "./workspace.js";
import { renderLoginGuideBanner, loginErrorActionHtml, airchinaIssueKind, fetchBrowserProfiles } from "./browser_profiles.js";
export function formatQueryTime(value) {
  if (!value) return "-";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat("zh-CN", {
    timeZone: "Asia/Shanghai",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(date).replace(/\//g, "-");
}

export function formatQueryDate(value) {
  if (!value) return "-";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value).slice(0, 10) || value;
  return new Intl.DateTimeFormat("zh-CN", {
    timeZone: "Asia/Shanghai",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(date).replace(/\//g, "-");
}

export function providerLabel(value) {
  const labels = {
    ctrip: "携程",
    feizhu: "飞猪",
    both: "携程 + 飞猪",
    priceline: "Priceline",
    airchina: "国航",
  };
  const key = String(value || "").trim().toLowerCase();
  return labels[key] || value || "-";
}

export function formatTimeUntil(value) {
  if (!value) return "-";
  const target = new Date(value);
  if (Number.isNaN(target.getTime())) return "-";
  const diffMs = target.getTime() - Date.now();
  if (diffMs <= 0) return "等待执行";
  const totalMinutes = Math.ceil(diffMs / 60000);
  const hours = Math.floor(totalMinutes / 60);
  const minutes = totalMinutes % 60;
  if (hours <= 0) return `${minutes} 分钟后`;
  if (minutes === 0) return `${hours} 小时后`;
  return `${hours} 小时 ${minutes} 分钟后`;
}

export function formatAutoQueryStatus(item) {
  if (item.is_expired) {
    return '<span class="auto-badge off">已停用（日期已过）</span>';
  }
  if (!item.auto_query_enabled) {
    return '<span class="auto-badge off">未开启</span>';
  }
  return `
    <div class="auto-status">
      <span class="auto-badge on">12h 自动</span>
      <span>${formatTimeUntil(item.auto_query_next_run_at)}</span>
      <small>${formatQueryTime(item.auto_query_next_run_at)}</small>
    </div>
  `;
}

export function taskMatchesView(task) {
  if (dashboardState.activeTaskView === "expired") return Boolean(task.is_expired);
  if (dashboardState.activeTaskView === "auto") return Boolean(task.auto_query_enabled) && !task.is_expired;
  if (dashboardState.activeTaskView === "multi_city") return task.route_type === "multi_city";
  if (dashboardState.activeTaskView === "unqueried") return !task.latest_price && !task.stale_latest_price && !task.is_expired;
  return true;
}

export function taskFlightSummary(task) {
  if (task.route_type === "multi_city") {
    const segmentCount = task.segment_count || task.multi_city_segments?.length || 0;
    return `${segmentCount || "-"} 段行程`;
  }
  const parts = [
    task.lowest_flight_no || "",
    task.lowest_departure_time ? `${task.lowest_departure_time} 起飞` : "",
  ].filter(Boolean);
  return parts.join(" · ") || "-";
}

export function routeCodeDisplay(origin, destination) {
  return `${airportCodeDisplayText(origin)} → ${airportCodeDisplayText(destination)}`;
}

export function compactAirportLabel(code) {
  if (typeof airportShortLabel === "function") return airportShortLabel(code);
  return airportCodeDisplayText(code);
}

export function compactRouteCodeDisplay(origin, destination) {
  return `${compactAirportLabel(origin)} → ${compactAirportLabel(destination)}`;
}

export function multiCityChainLabel(segments, labelFn) {
  const codes = [];
  for (const segment of segments) {
    const origin = labelFn(segment.origin);
    const destination = labelFn(segment.destination);
    if (!codes.length) codes.push(origin, destination);
    else {
      if (codes[codes.length - 1] !== origin) codes.push(origin);
      codes.push(destination);
    }
  }
  return codes.join(" → ");
}

export function taskRouteDisplay(task) {
  if (task.route_type === "multi_city") {
    const segments = task.multi_city_segments || task.segments || [];
    if (segments.length) return multiCityChainLabel(segments, compactAirportLabel);
    return task.itinerary_summary || task.route_display || "-";
  }
  return compactRouteCodeDisplay(task.origin, task.destination);
}

export function taskRouteFullDisplay(task) {
  if (task.route_type === "multi_city") {
    const segments = task.multi_city_segments || task.segments || [];
    if (segments.length) return multiCityChainLabel(segments, airportCodeDisplayText);
    return task.itinerary_summary || task.route_display || "-";
  }
  return routeCodeDisplay(task.origin, task.destination);
}

export function detailButton(task) {
  const hasDetails = (task.lowest_flight_details || task.flight_details || []).length || task.lowest_flight_no || task.lowest_departure_time || task.latest_price || task.stale_latest_price;
  if (!hasDetails) return '<span class="muted">暂无详情</span>';
  return `
    <button class="ghost compact" type="button" data-task-action="show-detail" data-key="${escapeHtml(task.route_key)}" data-provider="${escapeHtml(task.provider)}">
      查看详情
    </button>
  `;
}

export function formatFlightDetails(task) {
  const details = task.lowest_flight_details || task.flight_details || [];
  if (!details.length) return "";
  const rows = details.map((detail, index) => {
    const segmentOrigin = detail.origin || detail.departure_airport || "";
    const segmentDestination = detail.destination || detail.arrival_airport || "";
    let segmentName = segmentOrigin && segmentDestination
      ? `${segmentOrigin} → ${segmentDestination}`
      : `第 ${detail.segment_index || index + 1} 段`;
    const flightNo = detail.flight_no || "待解析";
    if (segmentOrigin && segmentDestination) {
      segmentName = `${airportCodeDisplayText(segmentOrigin)} → ${airportCodeDisplayText(segmentDestination)}`;
    }
    const airline = detail.airline || "-";
    const cabin = cabinLabel(detail.cabin || task.cabin);
    const departure = detail.departure_time || "-";
    const arrival = detail.arrival_time || "-";
    const departureAirport = airportCodeDisplayText(detail.departure_airport || "-");
    const arrivalAirport = airportCodeDisplayText(detail.arrival_airport || "-");
    const date = detail.departure_date || task.departure_date || "-";
    const aircraft = detail.aircraft ? `<span>${escapeHtml(detail.aircraft)}</span>` : "";
    return `
      <div class="flight-detail-row">
        <div class="flight-detail-index">${escapeHtml(detail.segment_index || index + 1)}</div>
        <div>
          <strong>${escapeHtml(segmentName)}</strong>
          <p>${escapeHtml(date)} · ${escapeHtml(airline)} · ${escapeHtml(flightNo)} · ${escapeHtml(cabin)} ${aircraft}</p>
          <p>${escapeHtml(departure)} ${escapeHtml(departureAirport)} → ${escapeHtml(arrival)} ${escapeHtml(arrivalAirport)}</p>
        </div>
      </div>
    `;
  }).join("");

  return `
    <details class="flight-details">
      <summary>展开每段航班详情</summary>
      <div class="flight-detail-list">${rows}</div>
    </details>
  `;
}

export function formatBestFlight(task) {
  if (task.route_type === "multi_city") {
    const segmentCount = task.segment_count || task.multi_city_segments?.length || 0;
    const summary = taskRouteDisplay(task);
    return `
      <div class="flight-chip">
        <div class="flight-chip-top">${escapeHtml(segmentCount)} 段行程 | 携程多程总价</div>
        <div class="flight-chip-bottom">${escapeHtml(summary)}</div>
        ${formatFlightDetails(task)}
      </div>
    `;
  }
  if (!task.lowest_flight_no && !task.lowest_departure_time) return "-";
  const flightNo = task.lowest_flight_no || "-";
  const departure = task.lowest_departure_time ? `${task.lowest_departure_time} 起飞` : "-";
  const departureAirport = airportCodeDisplayText(task.lowest_departure_airport || "-");
  const arrivalTime = task.lowest_arrival_time || "-";
  const arrivalAirport = airportCodeDisplayText(task.lowest_arrival_airport || "");
  return `
    <div class="flight-chip">
      <div class="flight-chip-top">${escapeHtml(flightNo)} | ${escapeHtml(departure)}</div>
      <div class="flight-chip-bottom">${escapeHtml(departureAirport)} → ${escapeHtml(arrivalTime)} ${escapeHtml(arrivalAirport)}</div>
      ${formatFlightDetails(task)}
    </div>
  `;
}

export function hideTaskDetailDrawer(drawer) {
  const returnFocus = drawer.returnFocus;
  drawer.hidden = true;
  if (returnFocus?.isConnected && !returnFocus.closest?.("[hidden]")) returnFocus.focus({ preventScroll: true });
  drawer.returnFocus = null;
}

export function ensureTaskDetailDrawer() {
  if (document.getElementById("taskDetailDrawer")) return;
  const drawer = document.createElement("aside");
  drawer.id = "taskDetailDrawer";
  drawer.className = "task-detail-drawer";
  drawer.hidden = true;
  drawer.innerHTML = `
    <div class="drawer-backdrop" data-drawer-close></div>
    <section class="drawer-panel" role="dialog" aria-modal="true" aria-labelledby="drawerTitle">
      <div class="drawer-head">
        <h2 id="drawerTitle">航线详情</h2>
        <button class="ghost compact drawer-close-btn" type="button" data-drawer-close>关闭</button>
      </div>
      <div id="drawerBody" class="drawer-body"></div>
    </section>
  `;
  drawer.addEventListener("click", (event) => {
    if (event.target.closest("[data-drawer-close]")) hideTaskDetailDrawer(drawer);
  });
  drawer.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      event.preventDefault();
      hideTaskDetailDrawer(drawer);
      return;
    }
    if (event.key !== "Tab") return;
    const controls = Array.from(drawer.querySelectorAll(
      "button:not([disabled]), a[href], summary, input:not([disabled]), select:not([disabled])",
    )).filter((element) => element.getClientRects().length > 0);
    if (!controls.length) {
      event.preventDefault();
      return;
    }
    const first = controls[0];
    const last = controls[controls.length - 1];
    if (event.shiftKey && (document.activeElement === first || !drawer.contains(document.activeElement))) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  });
  document.body.appendChild(drawer);
}

function renderHistoryShellHtml(chartInner, axisInner, tableInner) {
  return `<div class="history-chart-wrap">${chartInner}</div><div class="history-chart-axis">${axisInner || "<span></span><span class=\"history-axis-mid\"></span><span></span>"}</div><div class="history-table-wrap">${tableInner}</div>`;
}

function renderHistoryLoadingHtml() {
  const rows = [0, 1, 2].map(() => '<tr class="history-skeleton-tr"><td><span class="sk-cell w-md"></span></td><td><span class="sk-cell w-sm"></span></td><td><span class="sk-cell w-sm"></span></td></tr>').join("");
  return renderHistoryShellHtml(
    '<div class="history-chart-skeleton" aria-hidden="true"></div>',
    '<span><i class="sk-bar-i"></i></span><span class="history-axis-mid"><i class="sk-bar-i"></i></span><span><i class="sk-bar-i"></i></span>',
    `<table class="history-table history-table-skeleton"><thead><tr><th>查询时间</th><th>价格</th><th>航班</th></tr></thead><tbody>${rows}</tbody></table>`,
  );
}

function renderHistoryEmptyHtml() {
  return renderHistoryShellHtml(
    '<div class="history-chart-placeholder" aria-hidden="true"></div>',
    "",
    '<table class="history-table"><thead><tr><th>查询时间</th><th>价格</th><th>航班</th></tr></thead><tbody><tr><td colspan="3" class="muted history-empty-cell">暂无历史价格快照。</td></tr></tbody></table>',
  );
}

function renderHistoryErrorHtml() {
  return renderHistoryShellHtml(
    '<div class="history-chart-placeholder" aria-hidden="true"></div>',
    "",
    '<table class="history-table"><thead><tr><th>查询时间</th><th>价格</th><th>航班</th></tr></thead><tbody><tr><td colspan="3" class="history-error-cell"><span class="task-error-note">请稍后重新打开详情或刷新本地数据重试。</span></td></tr></tbody></table>',
  );
}

export function renderPriceHistorySparkline(points, targetPrice = null) {
  const valid = (points || []).filter((item) => (
    item && item.in_scope !== false && item.price !== null && item.price !== undefined && item.price !== "" && Number.isFinite(Number(item.price))
  ));
  if (!valid.length) return renderHistoryEmptyHtml();
  const hasTarget = targetPrice !== null && targetPrice !== undefined && targetPrice !== "" && Number.isFinite(Number(targetPrice));
  const numericTarget = hasTarget ? Number(targetPrice) : null;
  const prices = valid.map((item) => Number(item.price));
  const minVal = Math.min(...prices, ...(hasTarget ? [numericTarget] : []));
  const maxVal = Math.max(...prices, ...(hasTarget ? [numericTarget] : []));
  const span = maxVal - minVal;
  const width = 460;
  const height = 148;
  const padX = 46;
  const padRight = 14;
  const padY = 16;
  const innerW = width - padX - padRight;
  const innerH = height - padY * 2;
  const coords = valid.map((item, idx) => {
    const x = valid.length === 1 ? padX + innerW / 2 : padX + (idx / (valid.length - 1)) * innerW;
    const y = span === 0 ? padY + innerH / 2 : padY + innerH - ((Number(item.price) - minVal) / span) * innerH;
    return { x: Number(x.toFixed(1)), y: Number(y.toFixed(1)), item };
  });
  const formatTick = (val) => (span > 0 && span < 10 ? Number(val.toFixed(1)) : Math.round(val));
  const tickValues = span === 0 ? [minVal] : [maxVal, minVal + span / 2, minVal];
  const yTicks = tickValues.map((val) => {
    const ty = Number((padY + innerH - ((val - minVal) / Math.max(span, 1)) * innerH).toFixed(1));
    return `<line x1="${padX}" y1="${ty}" x2="${width - padRight}" y2="${ty}" class="history-grid-line" />
      <text x="${padX - 6}" y="${ty + 3}" text-anchor="end" class="history-y-label">${formatTick(val)}</text>`;
  }).join("");
  const polyline = coords.map((pt) => `${pt.x},${pt.y}`).join(" ");
  const dots = coords.map((pt) => `
    <circle cx="${pt.x}" cy="${pt.y}" r="3.5" class="history-chart-dot">
      <title>${escapeHtml(formatQueryTime(pt.item.observed_at))} · ${escapeHtml(formatCurrencyAmount(pt.item.currency || "CNY", pt.item.price))}</title>
    </circle>
  `).join("");
  let targetLine = "";
  if (hasTarget) {
    const ty = Number((padY + innerH - ((numericTarget - minVal) / Math.max(span, 1)) * innerH).toFixed(1));
    targetLine = `<line x1="${padX}" y1="${ty}" x2="${width - padRight}" y2="${ty}" class="history-target-line" />`;
  }
  const currency = valid[valid.length - 1].currency || "CNY";
  const showScopeCol = new Set(valid.map((item) => item.price_scope_label || "")).size > 1;
  const recentRows = valid.slice(-10).reverse().map((item) => `
    <tr>
      <td>${escapeHtml(formatQueryTime(item.observed_at))}</td>
      <td><strong>${escapeHtml(formatCurrencyAmount(item.currency || currency, item.price))}</strong></td>
      ${showScopeCol ? `<td>${escapeHtml(item.price_scope_label || "-")}</td>` : ""}
      <td>${escapeHtml([item.flight_no, item.departure_time].filter(Boolean).join(" ") || "-")}</td>
    </tr>
  `).join("");
  return `
    <div class="history-chart-wrap">
      <svg class="history-chart" width="460" height="148" viewBox="0 0 ${width} ${height}" role="img" aria-label="价格历史趋势图">
        ${yTicks}
        ${targetLine}
        ${coords.length > 1 ? `<polyline fill="none" class="history-chart-line" points="${polyline}" />` : ""}
        ${dots}
      </svg>
    </div>
    <div class="history-chart-axis">
      <span>${escapeHtml(formatQueryDate(valid[0].observed_at))}</span>
      <span>区间 ${escapeHtml(formatCurrencyAmount(currency, Math.min(...prices)))} – ${escapeHtml(formatCurrencyAmount(currency, Math.max(...prices)))}${hasTarget ? ` · 目标 ≤ ${escapeHtml(formatCurrencyAmount(currency, numericTarget))}` : ""}</span>
      <span>${escapeHtml(formatQueryDate(valid[valid.length - 1].observed_at))}</span>
    </div>
    <div class="history-table-wrap">
      <table class="history-table">
        <thead><tr><th>查询时间</th><th>价格</th>${showScopeCol ? "<th>口径</th>" : ""}<th>航班</th></tr></thead>
        <tbody>${recentRows}</tbody>
      </table>
    </div>
  `;
}

export let taskDetailRequestId = 0;

export function taskTransferDisplay(task) {
  if (!task) return transferPolicyLabel("any");
  if (task.provider === "airchina") {
    if (task.transfer_scope_note) return String(task.transfer_scope_note);
    return transferPolicyLabel(task.effective_transfer_policy || "direct_only");
  }
  return transferPolicyLabel(task.transfer_policy || "any");
}

const REDUNDANT_DIRECT_COVERAGE_RE = /^仅\s*\S+\s*–\s*\S+\s*直飞$/;

function taskTransferShortAndCoverage(task) {
  const isAirchina = task?.provider === "airchina";
  const transferTitle = isAirchina ? String(task?.transfer_scope_note || "").trim() : "";
  const transferText = isAirchina ? "仅直飞" : taskTransferDisplay(task);
  const coverageNote = String(task?.coverage_note || "").trim();
  const coverageNotes = coverageNote && !REDUNDANT_DIRECT_COVERAGE_RE.test(coverageNote)
    ? [coverageNote]
    : [];
  return { transferText, transferTitle, coverageNotes };
}

export function isTaskTargetHit(task) {
  if (!task || !task.target_price_hit || task.date_snapshot_mismatch) return false;
  if (task.quote_terms?.tax_included === false || task.price_kind === "starting_fare") return false;
  if (task.provider === "airchina") {
    const kind = task.price_kind ?? task.quote_terms?.price_kind;
    if (kind === "starting_fare") return false;
    return task.quote_terms?.tax_included === true;
  }
  return true;
}

export function showTaskDetail(routeKey, provider) {
  ensureTaskDetailDrawer();
  const drawer = document.getElementById("taskDetailDrawer");
  const task = (dashboardState.data.tasks || []).find((item) => item.route_key === routeKey && item.provider === provider);
  if (!drawer || !task) return;

  const title = taskRouteFullDisplay(task);
  const isTaxExcluded = task.quote_terms?.tax_included === false || task.provider === "airchina";
  const hasStalePrice = !task.latest_price && Boolean(task.stale_latest_price);
  const price = task.latest_price
    ? `${formatCurrencyAmount(task.currency, task.latest_price)}${isTaxExcluded ? "（不含税起价）" : ""}`
    : hasStalePrice
      ? `${formatCurrencyAmount(task.currency, task.stale_latest_price)}${isTaxExcluded ? "（不含税起价）" : ""}`
      : "暂无价格";
  const priceLabel = task.legacy_reference ? "旧记录（航司未核实）"
    : task.date_snapshot_mismatch ? "改期前参考"
    : hasStalePrice ? "上次报价（最近查询失败）" : "最新价格";
  const queryLabel = hasStalePrice && task.stale_last_query_time ? "上次报价时间" : "最近查询";
  const queryTime = formatQueryTime(hasStalePrice ? (task.stale_last_query_time || task.last_query_time) : task.last_query_time);
  const { transferText, transferTitle, coverageNotes } = taskTransferShortAndCoverage(task);
  const metaParts = [cabinLabel(task.cabin), transferText];
  if (task.passengers !== null && task.passengers !== undefined && task.passengers !== "") metaParts.push(`${task.passengers} 人`);
  if (task.preferred_airlines?.length) metaParts.push(task.preferred_airlines.join(", "));
  metaParts.push(...coverageNotes);
  const metaTitleAttr = transferTitle ? ` title="${escapeHtml(transferTitle)}"` : "";
  const targetMeta = task.target_price != null
    ? ` · 目标价 ${formatCurrencyAmount(task.target_currency || "CNY", task.target_price)}${task.target_currency_mismatch
      ? "（币种不同，未换算）"
      : (isTaskTargetHit(task) && !task.last_error
        ? "（已达标）"
        : (task.target_price_reference_below ? "（参考低于目标，未含税费）" : ""))}`
    : "";
  const taxScopeTitleText = task.target_price_scope_note
    ? (String(task.target_price_scope_note).includes("不含税起价口径，机建燃油另计")
      ? String(task.target_price_scope_note)
      : `${task.target_price_scope_note}（不含税起价口径，机建燃油另计）`)
    : "不含税起价口径，机建燃油另计";
  const taxScopeNotice = isTaxExcluded
    ? `<p class="tax-scope-banner" title="${escapeHtml(taxScopeTitleText)}">价格口径：每成人不含税直飞起价（机建燃油另计，不与含税平台自动比价）。</p>`
    : "";
  const errorNotice = task.last_error
    ? `<p class="task-error-banner" role="alert">最近查询失败：${escapeHtml(task.last_error)}</p>`
    : "";
  const details = formatFlightDetails(task);
  const scopeChangedHint = task.price_scope_changed
    ? '<div class="detail-scope-change"><span class="muted stale-price-hint">口径已变，不比较涨跌</span></div>'
    : "";
  const historyLoadingHtml = renderHistoryLoadingHtml();

  if (typeof closeActiveConfirm === "function") closeActiveConfirm();
  if (drawer.hidden) drawer.returnFocus = document.activeElement;
  document.getElementById("drawerTitle").textContent = cleanDisplayText(title);
  document.getElementById("drawerBody").innerHTML = `
    ${errorNotice}
    ${taxScopeNotice}
    <div class="detail-kpis">
      <div><span>${escapeHtml(priceLabel)}</span><strong>${escapeHtml(price)}</strong></div>
      <div><span>${escapeHtml(queryLabel)}</span><strong>${escapeHtml(queryTime)}</strong></div>
      <div><span>平台</span><strong>${escapeHtml(providerLabel(task.provider))}</strong></div>
    </div>
    ${scopeChangedHint}
    <div class="detail-meta">
      <p${metaTitleAttr}>${escapeHtml(metaParts.join(" · "))}${escapeHtml(targetMeta)}</p>
      <p>${escapeHtml(task.itinerary_summary || taskDateText(task))}</p>
    </div>
    <section class="detail-history-section">
      <div class="detail-section-head">
        <h3>历史价格走势</h3>
        <span id="drawerHistorySummary" class="muted">正在加载历史记录…</span>
      </div>
      <div id="drawerHistoryBody" class="detail-history-body">${historyLoadingHtml}</div>
    </section>
    ${details}
  `;
  drawer.hidden = false;
  drawer.querySelector("button[data-drawer-close]").focus({ preventScroll: true });

  const reqId = ++taskDetailRequestId;
  fetchApi(`/api/routes/${encodeURIComponent(routeKey)}/history?provider=${encodeURIComponent(provider)}&limit=60`, { timeoutMs: 10000 })
    .then(async (response) => {
      if (!response.ok) throw new Error(await responseErrorMessage(response, "历史记录加载失败"));
      return response.json();
    })
    .then((history) => {
      if (reqId !== taskDetailRequestId) return;
      const summaryEl = document.getElementById("drawerHistorySummary");
      const bodyEl = document.getElementById("drawerHistoryBody");
      if (!summaryEl || !bodyEl) return;
      const stats = history.stats || {};
      const historyCurrency = stats.currency || task.currency;
      const excludedCount = Number(stats.excluded_count || 0);
      const currencyNote = stats.mixed_currencies ? `（仅统计 ${historyCurrency} 币种）` : "";
      const summaryText = excludedCount > 0
        ? `统计同口径同出发日 ${Number(stats.count || 0)} 条（已排除 ${excludedCount} 条其他口径/日期）${currencyNote}`
        : stats.count
          ? `共 ${stats.count} 条 · 最低 ${formatCurrencyAmount(historyCurrency, stats.min_price)} · 均价 ${formatCurrencyAmount(historyCurrency, stats.avg_price)}${currencyNote}`
          : "共 0 条";
      summaryEl.textContent = summaryText;
      summaryEl.title = summaryText;
      const matchingTarget = history.target_currency && history.target_currency !== (stats.currency || task.currency)
        ? null
        : history.target_price;
      const scopedPoints = (history.points || []).filter((pt) => pt && pt.in_scope !== false);
      bodyEl.innerHTML = renderPriceHistorySparkline(scopedPoints, matchingTarget);
    })
    .catch((error) => {
      if (reqId !== taskDetailRequestId) return;
      const summaryEl = document.getElementById("drawerHistorySummary");
      const bodyEl = document.getElementById("drawerHistoryBody");
      const summaryMessage = (error && error.message) || "历史记录加载失败";
      if (summaryEl) {
        summaryEl.textContent = "历史价格读取失败";
        summaryEl.title = summaryMessage;
      }
      if (bodyEl) {
        bodyEl.innerHTML = renderHistoryErrorHtml();
      }
    });
}

export function routeLabel(route) {
  return taskRouteDisplay(route);
}

export function statusBadge(status, error) {
  const [label, className] = STATUS_LABELS[status] || STATUS_LABELS.idle;
  return `<span class="status-badge ${className}">${label}</span>`;
}

export function enabledProviderNames() {
  const options = dashboardState.data?.provider_options;
  return Array.isArray(options) ? new Set(options) : null;
}

export function syncRouteProviderPills(extraDisabledProviders = [], checkedSet = null) {
  const container = document.getElementById("providerCheckboxes");
  if (!container) return;
  if (typeof container.querySelectorAll === "function") {
    for (const el of container.querySelectorAll("[data-disabled-provider-pill]")) {
      if (typeof el.remove === "function") el.remove();
      else el.parentNode?.removeChild?.(el);
    }
  }
  const enabledValues = new Set();
  if (typeof container.querySelectorAll === "function") {
    for (const input of container.querySelectorAll('input[type="checkbox"]')) enabledValues.add(input.value);
  }
  const codes = [...new Set((extraDisabledProviders || []).map(code => String(code || "").trim()).filter(Boolean))]
    .filter(code => !enabledValues.has(code));
  for (const code of codes) {
    const checked = checkedSet ? checkedSet.has(code) : true;
    const wrapper = document.createElement("label");
    wrapper.className = "provider-pill is-provider-off";
    wrapper.dataset.disabledProviderPill = code;
    wrapper.title = `${providerLabel(code)}当前已停用；保留在航线里不会参与查询，取消勾选并保存可移除。`;
    wrapper.innerHTML = `
      <input type="checkbox" name="providers" value="${escapeHtml(code)}"${checked ? " checked" : ""} />
      <span>${escapeHtml(providerLabel(code))}（已停用）</span>
      <small class="provider-reason">保留中</small>
    `;
    container.appendChild(wrapper);
  }
}

export function renderProviderOptions(providers) {
  const container = document.getElementById("providerCheckboxes");
  const filter = document.getElementById("providerFilter");
  const selectedFilter = filter.value;
  const existingInputs = typeof container.querySelectorAll === "function"
    ? Array.from(container.querySelectorAll('input[type="checkbox"]'))
    : [];
  const hadExisting = existingInputs.length > 0;
  const previouslyChecked = new Set(existingInputs.filter((input) => input.checked).map((input) => input.value));
  container.innerHTML = "";
  filter.innerHTML = '<option value="">全部</option>';

  for (const provider of providers) {
    const isChecked = !hadExisting ? provider === "ctrip" : previouslyChecked.has(provider);
    const labelText = provider === "airchina" ? `${providerLabel(provider)}（不含税起价）` : providerLabel(provider);
    const wrapper = document.createElement("label");
    wrapper.className = "provider-pill";
    wrapper.innerHTML = `
      <input type="checkbox" name="providers" value="${escapeHtml(provider)}"${isChecked ? " checked" : ""} />
      <span>${escapeHtml(labelText)}</span>
      <small class="provider-reason" hidden></small>
    `;
    container.appendChild(wrapper);

    const option = document.createElement("option");
    option.value = provider;
    option.textContent = providerLabel(provider);
    filter.appendChild(option);
  }
  filter.value = selectedFilter;
  const prevRouteKey = document.getElementById("previousRouteKey")?.value || "";
  const prevGroupId = document.getElementById("previousGroupId")?.value || "";
  const editingRoutes = (dashboardState.data.routes || []).filter(route =>
    (prevRouteKey && route.route_key === prevRouteKey) || (prevGroupId && route.group_id === prevGroupId));
  const preserved = [...new Set(editingRoutes.flatMap(route => route.providers || []))];
  if (preserved.length) syncRouteProviderPills(preserved, hadExisting ? previouslyChecked : null);
}

export function renderCabinOptions(cabins) {
  const select = document.getElementById("cabinSelect");
  const filter = document.getElementById("cabinFilter");
  const selected = select.value;
  const selectedFilter = filter.value;
  select.innerHTML = "";
  filter.innerHTML = '<option value="">全部</option>';

  for (const cabin of cabins) {
    const option = document.createElement("option");
    option.value = cabin;
    option.textContent = cabinLabel(cabin);
    select.appendChild(option);

    const filterOption = document.createElement("option");
    filterOption.value = cabin;
    filterOption.textContent = cabinLabel(cabin);
    filter.appendChild(filterOption);
  }
  if (selected) select.value = selected;
  else if (cabins.includes("economy")) select.value = "economy";
  filter.value = selectedFilter;
}

export function filteredTasks(tasks) {
  const providerFilter = document.getElementById("providerFilter").value;
  const cabinFilter = document.getElementById("cabinFilter").value;
  const search = document.getElementById("routeSearchInput").value.trim().toLowerCase();
  return tasks.filter((task) => {
    const routeText = taskSearchText(task);
    return taskMatchesView(task) &&
      (!providerFilter || task.provider === providerFilter) &&
      (!cabinFilter || task.cabin === cabinFilter) &&
      (!search || routeText.includes(search));
  });
}

export function taskSearchText(task) {
  const segments = task.route_type === "multi_city" ? (task.multi_city_segments || []) : [];
  const segmentText = segments
    .map((segment) => `${segment.origin} ${segment.destination} ${airportCodeDisplayText(segment.origin)} ${airportCodeDisplayText(segment.destination)}`)
    .join(" ");
  return [
    task.origin,
    task.destination,
    airportCodeDisplayText(task.origin),
    airportCodeDisplayText(task.destination),
    task.route_key,
    task.route_display,
    task.itinerary_summary,
    segmentText,
  ].filter(Boolean).join(" ").toLowerCase();
}

export function renderTaskSummary(tasks) {
  const container = document.getElementById("taskSummary");
  if (!container) return;
  const allTasks = dashboardState.data.tasks || [];
  const queried = tasks.filter((task) => task.latest_price).length;
  const nextRuns = tasks
    .filter((task) => task.auto_query_enabled && task.auto_query_next_run_at)
    .sort((left, right) => new Date(left.auto_query_next_run_at) - new Date(right.auto_query_next_run_at));
  const nextRunText = nextRuns.length
    ? `<span class="summary-inline-item muted">下次自动：${escapeHtml(formatTimeUntil(nextRuns[0].auto_query_next_run_at))}</span>`
    : "";
  const enabledSet = enabledProviderNames();
  const allRoutes = dashboardState.data.routes || [];
  const taskRouteKeys = new Set(allTasks.map(task => task.route_key));
  const disabledOnlyCount = enabledSet
    ? allRoutes.filter(route => route.route_key && !taskRouteKeys.has(route.route_key)
      && (route.providers || []).length && !(route.providers || []).some(p => enabledSet.has(p))).length
    : 0;
  const disabledNote = disabledOnlyCount
    ? `<span class="summary-inline-item muted">另有 ${disabledOnlyCount} 条航线因平台停用未列出</span>`
    : "";
  container.innerHTML = `
    <span class="summary-inline-item"><strong>${queried}</strong> 项有报价</span>
    ${nextRunText}
    ${disabledNote}
  `;
}

export function renderPriceChangePill(task) {
  if (task?.date_snapshot_mismatch || task?.price_scope_changed) return "";
  const direction = task.latest_price_delta_direction;
  const delta = Number(task.latest_price_delta_amount || 0);
  if (!direction) return "";
  if (direction === "new") {
    return '<span class="price-change-pill new">首次记录</span>';
  }
  if (direction === "same") {
    return '<span class="price-change-pill same">持平</span>';
  }
  const sign = delta > 0 ? "+" : "";
  const label = direction === "down" ? "降价" : "涨价";
  return `<span class="price-change-pill ${escapeHtml(direction)}">${label} ${sign}${delta.toFixed(0)}</span>`;
}

export function progressPercent(progress) {
  const total = Number(progress?.total_targets || 0);
  const completed = Number(progress?.completed_targets || 0);
  if (!total) return 0;
  return Math.max(0, Math.min(100, Math.round((completed / total) * 100)));
}

export function renderRunProgressSummary(progress = {}) {
  const container = document.getElementById("runProgressSummary");
  if (!container) return;
  const cancelBtn = document.getElementById("cancelRunBtn");
  if (cancelBtn) {
    cancelBtn.hidden = !progress.running;
    cancelBtn.disabled = !progress.running;
  }
  const current = progress.current_target || {};
  const percent = progressPercent(progress);
  const total = Number(progress.total_targets || 0);
  const completed = Number(progress.completed_targets || 0);
  const recentSuccesses = (progress.recent_successes || []).slice(-4).reverse();
  const recentFailures = (progress.recent_failures || []).slice(-3).reverse();
  const skippedCount = Number(progress.skipped_count || 0);
  const hasActivity = Boolean(
    progress.running || total > 0 || Number(progress.saved || 0) > 0
    || (progress.errors || []).length > 0 || progress.finished_at || skippedCount > 0
  );
  if (!hasActivity) {
    container.innerHTML = "";
    return;
  }
  const skippedText = skippedCount > 0
    ? String(progress.skipped_summary || `跳过 ${skippedCount} 个目标`)
    : "";
  const activeLabel = progress.running
    ? `${providerLabel(current.provider || "")} · ${cleanDisplayText(current.route_display || current.route_key || "正在准备任务")}`
    : progress.cancelled ? "本轮查询已手动中止" : "最近一轮查询记录";
  const currentStage = progress.running
    ? String(progress.current_stage || dashboardState.data?.last_run?.current_stage || "").trim()
    : "";
  const logItems = [
    ...recentSuccesses.map((item) => `
      <div class="progress-log-item">
        <strong>已保存</strong>
        <span>${escapeHtml(cleanDisplayText(item.route_display || item.route_key || "-"))}</span>
        <small>${escapeHtml(providerLabel(item.provider || ""))} · ${escapeHtml(formatCurrencyAmount(item.currency || "CNY", item.price))}${escapeHtml(priceTaxSuffix(item))}</small>
      </div>
    `),
    ...recentFailures.map((item) => `
      <div class="progress-log-item">
        <strong>失败</strong>
        <span>${escapeHtml(cleanDisplayText(item.route_display || item.route_key || "-"))}</span>
        <small>${escapeHtml(item.error || "-")}</small>
      </div>
    `),
  ].join("");
  container.innerHTML = `
    <div class="run-progress-card ${progress.running ? "active" : ""}">
      <div class="progress-head">
        <div>
          <h3>查询进度</h3>
          <p class="muted">${escapeHtml(activeLabel)}</p>
          ${currentStage ? `<p class="muted progress-current-stage">当前阶段：${escapeHtml(currentStage)}</p>` : ""}
        </div>
        <span class="progress-pill${progress.cancelled ? " is-warning" : ""}">${progress.running ? "查询进行中" : progress.cancelled ? "已中止" : "已完成"}</span>
      </div>
      <div class="progress-track"><div class="progress-bar" style="width:${percent}%"></div></div>
      <div class="progress-kpis">
        <div><span>完成进度</span><strong>${completed}/${total || 0}</strong></div>
        <div><span>本轮已保存</span><strong>${Number(progress.saved || 0)}</strong></div>
        <div><span>错误数</span><strong>${(progress.errors || []).length}</strong></div>
        <div><span>${progress.running ? "本轮开始" : "最近结束"}</span><strong>${escapeHtml(formatQueryTime(progress.running ? progress.started_at : (progress.finished_at || progress.started_at)))}</strong></div>
      </div>
      ${skippedText ? `<p class="muted progress-skipped-note">${escapeHtml(skippedText)}</p>` : ""}
      ${logItems ? `<div class="progress-log">${logItems}</div>` : ""}
    </div>
  `;
}

export function priceTaxSuffix(item) {
  if (!item) return "";
  return item.price_kind === "starting_fare" || item.quote_terms?.price_kind === "starting_fare" || item.quote_terms?.tax_included === false || item.provider === "airchina"
    ? "（不含税起价）"
    : "";
}

export function renderResultChangeSummary(feedback = {}) {
  const container = document.getElementById("resultChangeSummary");
  if (!container) return;
  const changes = feedback.changes || {};
  if (!Number(changes.total_saved_pairs || 0)) {
    container.innerHTML = "";
    return;
  }
  const counts = changes.counts || {};
  const incomparableCount = Number(counts.incomparable || 0);
  const topDown = changes.top_down || [];
  const topUp = changes.top_up || [];
  const renderChangeList = (items, emptyText) => {
    const list = (Array.isArray(items) ? items : []).filter((item) => (
      item
      && item.direction !== "incomparable"
      && !item.price_scope_changed
      && !item.date_snapshot_mismatch
      && item.delta_amount !== null
      && item.delta_amount !== undefined
      && item.delta_amount !== ""
      && Number.isFinite(Number(item.delta_amount))
    ));
    if (!list.length) return `<div class="change-item"><span class="muted">${escapeHtml(emptyText)}</span></div>`;
    return list.map((item) => {
      const delta = Number(item.delta_amount);
      const sign = delta > 0 ? "+" : "";
      return `
        <div class="change-item ${escapeHtml(item.direction || "same")}">
          <strong>${escapeHtml(cleanDisplayText(item.route_display || item.route_key || "-"))}</strong>
          <span>${escapeHtml(providerLabel(item.provider || ""))}</span>
          <small>${escapeHtml(formatCurrencyAmount(item.currency, item.previous_price))} → ${escapeHtml(formatCurrencyAmount(item.currency, item.latest_price))}${escapeHtml(priceTaxSuffix(item))} (${sign}${delta.toFixed(0)})</small>
        </div>
      `;
    }).join("");
  };
  container.innerHTML = `
    <div class="change-summary-card">
      <div class="change-head">
        <div>
          <h3>价格涨跌明细</h3>
          ${incomparableCount > 0 ? `<p class="muted change-incomparable-note">不可比 ${incomparableCount} 条（跨口径/改期不比较）</p>` : ""}
        </div>
      </div>
      <div class="change-kpis">
        <div><span>成功保存</span><strong>${Number(changes.total_saved_pairs || 0)}</strong></div>
        <div><span>降价</span><strong>${Number(counts.down || 0)}</strong></div>
        <div><span>涨价</span><strong>${Number(counts.up || 0)}</strong></div>
        <div><span>持平/首次</span><strong>${Number(counts.same || 0) + Number(counts.new || 0)}</strong></div>
      </div>
      <div class="change-columns">
        <div class="change-list">
          <strong>降价较多</strong>
          ${renderChangeList(topDown, "这一轮没有出现明显降价。")}
        </div>
        <div class="change-list">
          <strong>涨价较多</strong>
          ${renderChangeList(topUp, "这一轮没有出现明显涨价。")}
        </div>
      </div>
    </div>
  `;
}

export function ensureTaskViewTabs() {
  if (document.getElementById("taskViewTabs")) return;
  const filters = document.querySelector(".filters");
  if (!filters) return;
  const tabs = document.createElement("div");
  tabs.id = "taskViewTabs";
  tabs.className = "task-view-tabs";
  tabs.innerHTML = `
    <button type="button" data-task-view="all">全部</button>
    <button type="button" data-task-view="auto">自动查询</button>
    <button type="button" data-task-view="expired">已过期</button>
    <button type="button" data-task-view="multi_city">多程</button>
    <button type="button" data-task-view="unqueried">未查询</button>
  `;
  const summary = document.getElementById("taskSummary");
  if (summary && summary.parentNode === filters.parentNode) summary.insertAdjacentElement("afterend", tabs);
  else filters.parentNode.insertBefore(tabs, filters);
  tabs.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-task-view]");
    if (!button) return;
    dashboardState.activeTaskView = button.dataset.taskView;
    renderTasks(dashboardState.data.tasks || []);
  });
}

export function renderExpiredShiftBar(tasks = []) {
  if (typeof document === "undefined") return;
  let bar = document.getElementById("expiredShiftBar");
  if (!bar) {
    const taskSection = typeof document.querySelector === "function" ? document.querySelector(".task-workspace") : null;
    if (!taskSection) return;
    const gateBanner = document.getElementById("airchinaGateBanner");
    const afterGate = Boolean(gateBanner && gateBanner.parentNode === taskSection && typeof gateBanner.insertAdjacentElement === "function");
    if (!afterGate && typeof taskSection.insertBefore !== "function" && typeof taskSection.appendChild !== "function") return;
    bar = document.createElement("div");
    bar.id = "expiredShiftBar";
    bar.className = "expired-shift-bar";
    bar.hidden = true;
    if (afterGate) {
      gateBanner.insertAdjacentElement("afterend", bar);
    } else if (typeof taskSection.insertBefore === "function") {
      taskSection.insertBefore(bar, taskSection.firstChild || taskSection.children?.[0] || null);
    } else {
      taskSection.appendChild(bar);
    }
    bar.addEventListener("click", (event) => {
      const btn = event.target.closest?.("button[data-shift-expired]");
      if (!btn || btn.disabled) return;
      shiftExpiredDates(Number(btn.dataset.shiftExpired), bar).catch(() => {});
    });
  }
  const expiredKeys = new Set(
    (tasks || []).filter((task) => task && task.is_expired)
      .map((task) => task.route_key || `${task.origin || ""}-${task.destination || ""}-${task.departure_date || ""}`),
  );
  const expiredCount = expiredKeys.size;
  bar.hidden = expiredCount === 0;
  if (!expiredCount) { bar.innerHTML = ""; bar.dataset.signature = ""; return; }
  const signature = `expired-${expiredCount}`;
  if (bar.dataset.signature === signature) return;
  bar.dataset.signature = signature;
  bar.innerHTML = `
    <div class="expired-shift-info">
      <strong>${expiredCount} 条监控航线日期已过</strong>
      <span>顺延保持往返/多程间隔；不会自动恢复 12h 自动开关</span>
    </div>
    <div class="expired-shift-actions">
      <button type="button" class="ghost compact" data-shift-expired="7">顺延至 7 天后</button>
      <button type="button" class="primary compact" data-shift-expired="30">顺延至 30 天后</button>
      <button type="button" class="ghost compact" data-shift-expired="60">顺延至 60 天后</button>
    </div>
  `;
}

export async function shiftExpiredDates(days, bar) {
  const buttons = bar ? [...bar.querySelectorAll("button")] : [];
  buttons.forEach((button) => { button.disabled = true; });
  try {
    const response = await fetchApi("/api/routes/shift-expired", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ days }),
    });
    if (!response.ok) throw new Error(await responseErrorMessage(response, "顺延日期失败"));
    const result = await response.json();
    await fetchDashboard();
    notifyComplete(result.shifted ? `已将 ${result.shifted} 条过期航线顺延至 ${result.target_date} 出发；原已开自动的航线请确认自动开关` : "没有需要顺延的过期航线");
  } catch (error) {
    notifyComplete(error?.message || "顺延日期失败", { kind: "warning", durationMs: 4600 });
    buttons.forEach((button) => { button.disabled = false; });
  }
}

export function renderTaskViewTabs(tasks) {
  ensureTaskViewTabs();
  const tabs = document.getElementById("taskViewTabs");
  if (!tabs) return;
  const counts = {
    all: tasks.length,
    auto: tasks.filter((task) => task.auto_query_enabled).length,
    expired: tasks.filter((task) => task.is_expired).length,
    multi_city: tasks.filter((task) => task.route_type === "multi_city").length,
    unqueried: tasks.filter((task) => !task.latest_price && !task.stale_latest_price && !task.is_expired).length,
  };
  tabs.querySelectorAll("button[data-task-view]").forEach((button) => {
    const view = button.dataset.taskView;
    const count = counts[view] || 0;
    const label = button.textContent.replace(/\s+\d+$/, "");
    button.classList.toggle("active", view === dashboardState.activeTaskView);
    button.setAttribute("aria-pressed", String(view === dashboardState.activeTaskView));
    button.textContent = `${label} ${count}`;
    button.hidden = count === 0 && view !== dashboardState.activeTaskView;
  });
}

export function collapseTaskGroups(tasks) {
  const rows = [];
  const groups = new Map();
  for (const task of tasks) {
    if (!task.group_id) {
      rows.push({ type: "task", task });
      continue;
    }
    const key = `${task.group_id}::${task.provider}`;
    if (!groups.has(key)) {
      const group = {
        type: "task_group",
        key,
        group_id: task.group_id,
        provider: task.provider,
        group_label: task.group_label || task.route_display || task.group_id,
        tasks: [],
      };
      groups.set(key, group);
      rows.push(group);
    }
    groups.get(key).tasks.push(task);
  }
  return rows;
}

export function taskComparisonKey(task) {
  const required = ["currency", "passengers", "cabin", "departure_date", "route_type", "transfer_policy"];
  if (required.some((field) => task[field] === null || task[field] === undefined || task[field] === "")) return null;
  if (!Array.isArray(task.preferred_airlines)) return null;
  const terms = task.quote_terms;
  if (!terms || typeof terms !== "object") return null;
  const termFields = ["price_basis", "tax_included", "priced_passengers"];
  if (termFields.some((field) => terms[field] === null || terms[field] === undefined || terms[field] === "" || terms[field] === "unknown")) return null;
  const passengers = Number(task.passengers);
  const pricedPassengers = Number(terms.priced_passengers);
  if (!Number.isInteger(passengers) || !Number.isInteger(pricedPassengers)) return null;
  return [
    String(task.currency).toUpperCase(), passengers, String(task.cabin).toLowerCase(),
    String(task.departure_date), String(task.return_date || ""), String(task.route_type),
    String(task.transfer_policy), task.preferred_airlines.map((item) => String(item).toUpperCase()).sort().join(","),
    String(terms.price_basis), terms.tax_included, pricedPassengers,
  ].join("|");
}

export function summarizeTaskGroup(group) {
  const tasks = group.tasks || [];
  const mismatchCount = tasks.filter((task) => task.date_snapshot_mismatch).length;
  const priced = tasks.filter((task) => {
    if (task.date_snapshot_mismatch || task.legacy_reference) return false;
    if (task.latest_price === null || task.latest_price === undefined || task.latest_price === "") return false;
    return Number.isFinite(Number(task.latest_price));
  });
  const comparisonKeys = priced.map(taskComparisonKey);
  const comparable = priced.length > 0
    && comparisonKeys.every((key) => key !== null)
    && new Set(comparisonKeys).size === 1;
  const best = comparable
    ? priced.reduce((winner, task) => Number(task.latest_price) < Number(winner.latest_price) ? task : winner)
    : null;
  const errors = tasks.filter((task) => task.last_error);
  const expired = tasks.length > 0 && tasks.every((task) => task.is_expired);
  const autoEnabled = tasks.filter((task) => task.auto_query_enabled).length;
  const dates = Array.from(new Set(tasks.map((task) => task.departure_date).filter(Boolean))).sort();
  const origins = Array.from(new Set(tasks.map((task) => task.origin).filter(Boolean))).sort();
  const destinations = Array.from(new Set(tasks.map((task) => task.destination).filter(Boolean))).sort();
  return {
    tasks, priced, best, comparable, comparisonKeys, errors, expired, autoEnabled, mismatchCount,
    dates, origins, destinations,
  };
}

export function groupProviderNames(routes) {
  const providers = [];
  for (const route of routes || []) {
    for (const provider of route.providers || []) {
      if (provider && !providers.includes(provider)) providers.push(provider);
    }
  }
  return providers;
}

export function groupStatusBadge(summary) {
  if (summary.errors.length) return statusBadge("error");
  if (summary.mismatchCount && !summary.priced.length) return '<span class="scope-warn-text stale-date-label">待查新日期</span>';
  if (summary.priced.length && !summary.comparable) return statusBadge("warning");
  if (summary.best) return statusBadge("ok");
  if (summary.expired) return statusBadge("expired");
  if (summary.autoEnabled) return statusBadge("scheduled");
  return statusBadge("idle");
}

export function renderTaxScopePill(task) {
  if (!task) return "";
  if (task.quote_terms?.tax_included === false || (task.provider === "airchina" && task.latest_price)) {
    return '<span class="price-change-pill tax-excluded">不含税起价</span>';
  }
  return "";
}

export function renderAirChinaGateBanner(policy) {
  const banner = document.getElementById("airchinaGateBanner");
  if (!banner) return;
  if (!policy || !policy.paused) {
    banner.hidden = true;
    banner.innerHTML = "";
    return;
  }
  const reasons = {
    needs_verification: "触发人工验证",
    blocked: "访问受限 / 432",
    rate_limited: "服务端限流",
    interrupted: "上次查询异常中断",
  };
  const reasonLabel = reasons[policy.pause_reason] || "需人工检查";
  const waitText = policy.retry_after_seconds ? `（冷却剩余 ${policy.retry_after_seconds} 秒）` : "";
  banner.hidden = false;
  const html = `
    <div>
      <strong>国航查询保护已暂停</strong>
      <span>原因：${escapeHtml(reasonLabel)}${escapeHtml(waitText)}。携程与飞猪不受影响。</span>
    </div>
    <div class="actions">
      ${!policy.retry_after_seconds ? '<button type="button" class="ghost compact" data-airchina-banner-action="open-workspace">打开国航验证窗口</button>' : ""}
      <button type="button" class="secondary compact" data-airchina-banner-action="resume-policy" ${policy.active || policy.retry_after_seconds ? "disabled" : ""}>已人工检查，解除暂停</button>
    </div>
  `;
  if (banner.innerHTML !== html) banner.innerHTML = html;
}

export function renderTargetPricePill(task) {
  if (task.target_price == null) return "";
  const targetText = escapeHtml(formatCurrencyAmount(task.target_currency || "CNY", task.target_price));
  const scopeNote = String(task.target_price_scope_note || "").trim();
  const scopeAttr = scopeNote ? ` title="${escapeHtml(scopeNote)}"` : "";
  if (task.date_snapshot_mismatch) {
    return `<span class="muted target-hint"${scopeAttr}>目标 ${targetText}</span>`;
  }
  if (task.target_currency_mismatch) {
    return `<span class="muted target-hint"${scopeAttr}>目标 ${targetText}（币种不同未换算）</span>`;
  }
  if (task.target_price_reference_below) {
    return `<span class="price-change-pill scope-warn"${scopeAttr}>参考低于目标 · 未含税费</span><span class="muted target-hint">目标 ${targetText}</span>`;
  }
  if (isTaskTargetHit(task) && !task.last_error) {
    return `<span class="price-change-pill target-hit"${scopeAttr}>达标 · 目标 ${targetText}</span>`;
  }
  return `<span class="muted target-hint"${scopeAttr}>目标 ${targetText}</span>`;
}

export function toggleTaskGroupExpanded(groupKey) {
  if (!groupKey) return;
  if (!(dashboardState.expandedTaskGroups instanceof Set)) {
    dashboardState.expandedTaskGroups = new Set();
  }
  if (dashboardState.expandedTaskGroups.has(groupKey)) {
    dashboardState.expandedTaskGroups.delete(groupKey);
  } else {
    dashboardState.expandedTaskGroups.add(groupKey);
  }
  dashboardState.taskRenderSignature = "";
  renderTasks(dashboardState.data.tasks || []);
}

export function taskDateText(task) {
  if (task.route_type === "multi_city") {
    if (task.itinerary_summary) return task.itinerary_summary;
    const segments = task.multi_city_segments || task.segments || [];
    const firstDate = segments[0]?.departure_date || task.departure_date || "";
    const lastDate = segments[segments.length - 1]?.departure_date || task.return_date || "";
    if (firstDate && lastDate && lastDate !== firstDate) return `${firstDate} → ${lastDate}`;
    return firstDate || "-";
  }
  return task.return_date
    ? `${task.departure_date} → ${task.return_date}`
    : (task.departure_date || "-");
}

export function taskTripTypeLabel(task) {
  if (task.route_type === "multi_city") return "多程";
  return task.return_date ? "往返" : "单程";
}

export function renderAirchinaRecoverButton(task) {
  if (!task || task.provider !== "airchina") return "";
  const keyAttr = escapeHtml(task.route_key);
  if ("recovery_mode" in task) {
    const mode = String(task.recovery_mode || "");
    if (mode === "verify_in_session") {
      const label = task.error_kind === "login" ? "处理国航登录并重查" : "处理国航验证并重查";
      return `<button type="button" class="ghost compact airchina-recover-btn airchina-recover-verify" data-task-action="airchina-recover" data-key="${keyAttr}" data-recovery-mode="verify_in_session">${label}</button>`;
    }
    if (mode === "rate_limit_wait") {
      const seconds = Math.max(0, Math.ceil(Number(task.retry_after_seconds) || 0));
      if (seconds > 0) {
        return `<button type="button" class="ghost compact airchina-recover-btn airchina-rate-limit-btn" disabled title="限流冷却中，结束后可一键解除并重查" data-recovery-mode="rate_limit_wait">限流冷却中（${seconds} 秒）</button>`;
      }
      const policy = dashboardState.data?.airchina_query_policy;
      if (policy && policy.paused && policy.pause_reason && policy.pause_reason !== "rate_limited") return "";
      return `<button type="button" class="ghost compact airchina-recover-btn airchina-rate-limit-resume" data-task-action="airchina-resume-retry" data-key="${keyAttr}" title="限流冷却已结束，点击解除本地暂停并立即重查国航">解除限流暂停并重查</button>`;
    }
    return "";
  }
  if (!task.last_error) return "";
  const kind = airchinaIssueKind(task.last_error);
  if (!kind) return "";
  if (kind === "gate") {
    return `<button type="button" class="ghost compact airchina-recover-btn airchina-rate-limit-btn" disabled title="暂停状态解除后可点查询重试">暂停保护中</button>`;
  }
  const label = kind === "login" ? "处理国航登录并重查" : "处理国航验证并重查";
  return `<button type="button" class="ghost compact airchina-recover-btn airchina-recover-${escapeHtml(kind)}" data-task-action="airchina-recover" data-key="${keyAttr}" data-issue-kind="${escapeHtml(kind)}">${label}</button>`;
}

export function renderTaskErrorSnippet(task) {
  if (!task.last_error) return "";
  const full = String(task.last_error);
  const short = full.length > 72 ? `${full.slice(0, 72)}...` : full;
  const isMutedError = task.provider === "airchina" && task.error_kind === "no_flights";
  const className = isMutedError ? "task-error-note task-error-muted" : "task-error-note";
  const actionLink = task.provider === "airchina"
    ? ""
    : loginErrorActionHtml(full, task.provider || "ctrip");
  return `<div class="${className}" title="${escapeHtml(full)}">${escapeHtml(short)}${actionLink}</div>`;
}

function taskRouteHasAirchina(task) {
  if (Array.isArray(task?.providers) && task.providers.includes("airchina")) return true;
  if (task?.provider === "airchina") return true;
  const route = (dashboardState.data?.routes || []).find((item) => item && item.route_key === task?.route_key);
  return Boolean(route && Array.isArray(route.providers) && route.providers.includes("airchina"));
}

export function renderTaskAutoCell(task) {
  if (task.is_expired) return formatAutoQueryStatus(task);
  const enabled = Boolean(task.auto_query_enabled);
  const nextText = enabled && task.auto_query_next_run_at
    ? `<small class="auto-next-time muted" title="${escapeHtml(formatQueryTime(task.auto_query_next_run_at))}">${escapeHtml(formatTimeUntil(task.auto_query_next_run_at))}</small>`
    : "";
  const airchinaNote = taskRouteHasAirchina(task)
    ? "；国航自动查询会打开可见浏览器窗口，触发安全验证会暂停保护"
    : "";
  const title = `开关整条航线的自动查询（该航线含多个平台时一并生效）${airchinaNote}`;
  const ariaLabel = `12小时自动查询（整条航线）${airchinaNote}`;
  return `
    <div class="task-auto-cell">
      <button class="auto-switch${enabled ? " is-on" : ""}" type="button" role="switch" aria-checked="${enabled ? "true" : "false"}" aria-label="${escapeHtml(ariaLabel)}" title="${escapeHtml(title)}" data-task-action="toggle-auto" data-key="${escapeHtml(task.route_key)}" data-enabled="${enabled ? "true" : "false"}">
        <span class="auto-switch-track" aria-hidden="true"><span class="auto-switch-thumb"></span></span>
        <span class="auto-switch-label">12h 自动</span>
      </button>
      ${nextText}
    </div>
  `;
}

function parseSnapshotRawPayload(row) {
  const raw = row?.raw_payload;
  if (!raw) return {};
  if (typeof raw === "object") return raw;
  if (typeof raw === "string") {
    try {
      const parsed = JSON.parse(raw);
      return parsed && typeof parsed === "object" ? parsed : {};
    } catch (_error) {
      return {};
    }
  }
  return {};
}

function sameMiniSparklineScope(task, row) {
  if (!task || !row || task.date_snapshot_mismatch) return false;
  const raw = parseSnapshotRawPayload(row);
  const rowTerms = (row.quote_terms && typeof row.quote_terms === "object")
    ? row.quote_terms
    : ((raw.quote_terms && typeof raw.quote_terms === "object") ? raw.quote_terms : null);
  const rowTaxRaw = rowTerms && rowTerms.tax_included !== undefined
    ? rowTerms.tax_included
    : (row.tax_included !== undefined ? row.tax_included : raw.tax_included);
  const rowTax = rowTaxRaw === true || rowTaxRaw === false ? rowTaxRaw : null;
  const taskTaxRaw = task.quote_terms ? task.quote_terms.tax_included : undefined;
  const taskTax = taskTaxRaw === true || taskTaxRaw === false ? taskTaxRaw : null;
  if (rowTax !== taskTax) return false;

  const rowCurrency = String(row.currency || raw.currency || rowTerms?.currency || "CNY").toUpperCase();
  const taskCurrency = String(task.currency || task.quote_terms?.currency || "CNY").toUpperCase();
  if (rowCurrency !== taskCurrency) return false;

  const rowKind = row.price_kind ?? raw.price_kind ?? rowTerms?.price_kind ?? null;
  const taskKind = task.price_kind ?? (task.provider === "airchina" ? "starting_fare" : task.quote_terms?.price_kind) ?? null;
  const normKind = (kind) => (!kind || kind === "quote") ? "quote" : String(kind);
  if (normKind(rowKind) !== normKind(taskKind)) return false;

  const rowBasis = rowTerms?.price_basis ?? null;
  const taskBasis = task.quote_terms?.price_basis ?? null;
  if (rowBasis && rowBasis !== "unknown" && taskBasis && taskBasis !== "unknown" && rowBasis !== taskBasis) return false;

  const rowDate = row.departure_date || raw.departure_date || null;
  if (rowDate && task.departure_date && String(rowDate) !== String(task.departure_date)) return false;
  return true;
}

export function renderMiniSparkline(task) {
  const rows = (dashboardState.data.snapshots || []).filter((row) => (
    row && row.provider === task.provider && row.route_key === task.route_key
    && row.price !== null && row.price !== undefined && Number.isFinite(Number(row.price))
    && sameMiniSparklineScope(task, row)
  )).sort((a, b) => String(a.observed_at || "").localeCompare(String(b.observed_at || "")));
  if (rows.length < 2) return "";
  const prices = rows.map((row) => Number(row.price));
  const minVal = Math.min(...prices);
  const maxVal = Math.max(...prices);
  const span = maxVal - minVal;
  const points = prices.map((price, idx) => {
    const x = 3 + (idx / (prices.length - 1)) * 90;
    const y = span === 0 ? 14 : 24 - ((price - minVal) / span) * 20;
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  }).join(" ");
  const lastPoint = points.split(" ").pop();
  const [lastX, lastY] = lastPoint.split(",");
  const tone = prices[prices.length - 1] > prices[0] ? "up" : "down";
  return `
    <button type="button" class="sparkline-btn" data-task-action="show-detail" data-key="${escapeHtml(task.route_key)}" data-provider="${escapeHtml(task.provider)}" title="查看历史价格走势（${rows.length} 次记录）" aria-label="查看历史价格走势">
      <svg class="task-sparkline ${tone}" viewBox="0 0 96 28" width="96" height="28" aria-hidden="true">
        <polyline points="${points}" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" />
        <circle cx="${lastX}" cy="${lastY}" r="2.6" fill="currentColor" />
      </svg>
    </button>
  `;
}

export function renderMonitorMetrics(tasks = []) {
  const container = document.getElementById("monitorMetrics");
  if (!container) return;
  const active = (tasks || []).filter((task) => !task.is_expired && !task.date_snapshot_mismatch && !task.legacy_reference);
  if (!tasks.length) {
    container.hidden = true;
    container.innerHTML = "";
    return;
  }
  const routeCount = new Set(active.map((task) => task.route_key)).size || new Set(tasks.map((task) => task.route_key)).size;
  const priced = active.filter((task) => (
    task.latest_price
    && Number.isFinite(Number(task.latest_price))
    && String(task.currency || "CNY").toUpperCase() === "CNY"
    && task.quote_terms?.tax_included === true
  ));
  const lowest = priced.length
    ? priced.reduce((best, task) => Number(task.latest_price) < Number(best.latest_price) ? task : best)
    : null;
  const lowestSub = lowest
    ? `含税口径 · ${escapeHtml(taskRouteDisplay(lowest))}`
    : "含税口径 · 暂无已确认含税报价";
  const downCount = active.filter((task) => task.latest_price_delta_direction === "down" && !task.price_scope_changed).length;
  const hitCount = active.filter((task) => isTaskTargetHit(task)).length;
  const refBelowCount = active.filter((task) => task.target_price_reference_below).length;
  const hitSub = !hitCount
    ? (refBelowCount ? `另有 ${refBelowCount} 项参考低于目标（未含税费）` : "未设或未达目标价")
    : refBelowCount
      ? `已低于设定目标价 · 另有 ${refBelowCount} 项参考低于目标（未含税费）`
      : "已低于设定目标价";
  const autoOnCount = active.filter((task) => task.auto_query_enabled).length;
  container.hidden = false;
  container.innerHTML = `
    <div class="metric-card">
      <span class="metric-label">监控航线</span>
      <strong class="metric-value">${routeCount}</strong>
      <span class="metric-sub">${autoOnCount} 项已开 12h 自动</span>
    </div>
    <div class="metric-card">
      <span class="metric-label">当前最低</span>
      <strong class="metric-value">${lowest ? escapeHtml(formatCurrencyAmount("CNY", lowest.latest_price)) : "—"}</strong>
      <span class="metric-sub">${lowestSub}</span>
    </div>
    <div class="metric-card">
      <span class="metric-label">较上次降价</span>
      <strong class="metric-value">${downCount}</strong>
      <span class="metric-sub">同口径对比上次报价</span>
    </div>
    <div class="metric-card">
      <span class="metric-label">目标价达标</span>
      <strong class="metric-value">${hitCount}</strong>
      <span class="metric-sub">${hitSub}</span>
    </div>
  `;
}

export function renderTaskRow(task) {
  const row = document.createElement("tr");
  row.setAttribute("role", "row");
  row.className = "task-row";
  if (isTaskTargetHit(task)) row.classList.add("target-hit-row");
  if (task.is_expired) row.classList.add("is-expired");
  const { transferText, transferTitle, coverageNotes } = taskTransferShortAndCoverage(task);
  const metaTitleAttr = transferTitle ? ` title="${escapeHtml(transferTitle)}"` : "";
  const metaParts = [];
  const tripTypeLabel = taskTripTypeLabel(task);
  if (tripTypeLabel && tripTypeLabel !== "单程") metaParts.push(tripTypeLabel);
  metaParts.push(cabinLabel(task.cabin), transferText);
  if (task.passengers !== null && task.passengers !== undefined && task.passengers !== "") metaParts.push(`${task.passengers} 人`);
  if (task.preferred_airlines?.length) metaParts.push(task.preferred_airlines.join(", "));
  if (task.group_label) metaParts.push(task.group_label);
  metaParts.push(...coverageNotes);
  const dateText = taskDateText(task);
  const runInProgress = Boolean(dashboardState.data?.run_feedback?.progress?.running || dashboardState.data?.last_run?.running);
  const runDisabled = (task.is_expired || runInProgress) ? "disabled" : "";
  const runTitle = task.is_expired
    ? 'title="行程日期已过，请编辑更新日期"'
    : runInProgress ? 'title="已有查询正在运行，请等待完成后再试"' : "";
  const deleteAction = `<button class="ghost compact danger subtle-action" type="button" data-task-action="delete-route" data-key="${escapeHtml(task.route_key)}">删除</button>`;
  const priceContent = task.latest_price
    ? `<strong class="task-price-amount">${escapeHtml(formatCurrencyAmount(task.currency, task.latest_price))}</strong>${task.legacy_reference ? '<span class="muted stale-price-hint">旧记录 · 航司未核实</span>' : task.date_snapshot_mismatch ? '<span class="muted stale-price-hint">改期前参考</span>' : ""}`
    : (task.last_error && task.stale_latest_price
      ? `<strong class="muted">本次失败</strong><span class="muted stale-price-hint">上次：${escapeHtml(formatCurrencyAmount(task.currency, task.stale_latest_price))}</span>`
      : '<strong class="task-price-amount muted">暂无</strong>');
  row.innerHTML = `
    <td data-label="状态" class="cell-status">${task.date_snapshot_mismatch ? '<span class="scope-warn-text stale-date-label">待查新日期</span>' : statusBadge(task.status)}</td>
    <td data-label="平台" class="cell-provider"><span class="provider-tag">${escapeHtml(providerLabel(task.provider))}</span></td>
    <td data-label="航线与条件" class="cell-route">
      <div class="task-route-main">
        <strong title="${escapeHtml(taskRouteFullDisplay(task))}">${escapeHtml(taskRouteDisplay(task))}</strong>
        <span class="muted task-route-meta"${metaTitleAttr}>${escapeHtml(metaParts.join(" · "))}</span>
        ${renderTaskErrorSnippet(task)}
        ${renderAirchinaRecoverButton(task)}
      </div>
    </td>
    <td data-label="日期" class="cell-date">${escapeHtml(dateText)}</td>
    <td data-label="最新价格" class="cell-price">
      <div class="price-cell">
        <div class="task-price-main">
          ${priceContent}
          <span class="task-sparkline-slot">${renderMiniSparkline(task)}</span>
        </div>
        <div class="task-price-pills">
          ${task.target_price_reference_below ? "" : renderTaxScopePill(task)}
          ${renderPriceChangePill(task)}
          ${task.price_scope_changed ? '<span class="muted stale-price-hint">口径已变，不比较涨跌</span>' : ""}
          ${renderTargetPricePill(task)}
        </div>
      </div>
    </td>
    <td data-label="最新查询时间" class="cell-time">${escapeHtml(formatQueryTime(task.last_query_time))}</td>
    <td data-label="最低价航班" class="cell-flight">
      <div class="task-flight-mini">
        <span>${escapeHtml(taskFlightSummary(task))}</span>
      </div>
    </td>
    <td data-label="自动查询" class="cell-auto">${renderTaskAutoCell(task)}</td>
    <td data-label="操作" class="cell-actions">
      <div class="task-action-stack">
        ${detailButton(task)}
        <button class="secondary compact" type="button" data-task-action="run-route" data-key="${escapeHtml(task.route_key)}" data-provider="${escapeHtml(task.provider)}" ${runDisabled} ${runTitle}>查询</button>
        <button class="ghost compact subtle-action" type="button" data-task-action="edit-route" data-key="${escapeHtml(task.route_key)}">编辑</button>
        ${deleteAction}
      </div>
    </td>
  `;
  return row;
}

export function renderTaskGroupRow(group) {
  const summary = summarizeTaskGroup(group);
  const sampleTask = summary.tasks[0] || {};
  const best = summary.best;
  const bestLabel = best
    ? escapeHtml(formatCurrencyAmount(best.currency, best.latest_price))
    : summary.mismatchCount ? "待查新日期" : summary.priced.length ? "口径不同" : "暂无报价";
  const runningNow = Boolean(dashboardState.data?.run_feedback?.progress?.running || dashboardState.data?.last_run?.running);
  const runDisabled = (summary.expired || runningNow) ? "disabled" : "";
  const runTitle = summary.expired ? 'title="行程日期已过，请编辑更新日期"' : "";
  const isMultiCity = summary.tasks.some((task) => task.route_type === "multi_city");
  const routePreview = isMultiCity
    ? summary.tasks.slice(0, 3).map(taskRouteDisplay).join(" / ")
    : `${summary.origins.join("/")} → ${summary.destinations.join("/")}`;
  const tripLabel = isMultiCity ? "多程" : sampleTask.return_date ? "往返" : "单程";
  const dateText = isMultiCity
    ? (summary.dates.join(" / ") || "-")
    : summary.dates.map((date) => sampleTask.return_date ? `${date} → ${sampleTask.return_date}` : date).join(" / ") || "-";
  const expanded = dashboardState.expandedTaskGroups instanceof Set && dashboardState.expandedTaskGroups.has(group.key);
  const hitCount = summary.tasks.filter((task) => isTaskTargetHit(task)).length;
  const refBelowCount = summary.tasks.filter((task) => task.target_price_reference_below && !task.date_snapshot_mismatch).length;
  const hitBadge = hitCount ? `<span class="target-hit-text">${hitCount} 条已达标</span>` : "";
  const refBelowBadge = refBelowCount ? `<span class="muted target-ref-below-hint scope-warn-text">${refBelowCount} 项参考低于目标（未含税费）</span>` : "";
  const editGroupButton = isMultiCity
    ? ""
    : `<button class="ghost compact" type="button" data-task-action="edit-group" data-group-id="${escapeHtml(group.group_id)}">编辑整组</button>`;
  const verifyAirchinaTasks = summary.tasks.filter((task) => isAirchinaSessionRecoverableTask(task));
  const airchinaGroupRecoverButton = verifyAirchinaTasks.length === 1
    ? renderAirchinaRecoverButton(verifyAirchinaTasks[0])
    : "";
  const row = document.createElement("tr");
  row.className = `multi-city-group-row${expanded ? " is-expanded" : ""}${hitCount ? " target-hit-row" : ""}${summary.expired ? " is-expired" : ""}`;
  row.innerHTML = `
    <td data-label="状态">${groupStatusBadge(summary)}</td>
    <td data-label="平台">${escapeHtml(providerLabel(group.provider))}</td>
    <td data-label="航线与条件">
      <div class="task-route-main">
        <strong>${escapeHtml(group.group_label)}</strong>
        <span class="muted task-route-meta">${escapeHtml(routePreview)}</span>
        <span class="muted task-route-meta">共 ${summary.tasks.length} 条 · <span class="nowrap">${escapeHtml(tripLabel)} · ${escapeHtml(cabinLabel(sampleTask.cabin))}</span></span>
      </div>
    </td>
    <td data-label="日期">${escapeHtml(dateText)}</td>
    <td data-label="最新价格">
      <div class="price-cell">
        <strong>${bestLabel}</strong>
        ${best ? renderTaxScopePill(best) : ""}
        ${hitBadge}
        ${refBelowBadge}
        <span class="muted">${summary.mismatchCount ? `${summary.mismatchCount} 条改期前参考（不计达标）` : `${summary.priced.length}/${summary.tasks.length} 已有价格`}</span>
      </div>
    </td>
    <td data-label="最新查询时间">${escapeHtml(formatQueryTime(best?.last_query_time || sampleTask.last_query_time))}</td>
    <td data-label="组内明细">
      <button class="ghost compact" type="button" data-task-action="toggle-group-expand" data-group-key="${escapeHtml(group.key)}" aria-expanded="${expanded ? "true" : "false"}">
        ${expanded ? "收起明细" : `展开 ${summary.tasks.length} 条`}
      </button>
    </td>
    <td data-label="自动查询">${summary.autoEnabled ? `${summary.autoEnabled}/${summary.tasks.length} 开启` : "未开启"}</td>
    <td data-label="操作">
      <div class="task-action-stack">
        ${airchinaGroupRecoverButton}
        <button class="ghost compact" type="button" data-task-action="run-group" data-group-id="${escapeHtml(group.group_id)}" data-provider="${escapeHtml(group.provider)}" ${runDisabled} ${runTitle}>查询${escapeHtml(providerLabel(group.provider))}</button>
        ${editGroupButton}
        <button class="ghost compact danger" type="button" data-task-action="delete-group" data-group-id="${escapeHtml(group.group_id)}">删除整组</button>
      </div>
    </td>
  `;
  return row;
}

export function renderTaskGroupDetailRow(group) {
  const summary = summarizeTaskGroup(group);
  const runningNow = Boolean(dashboardState.data?.run_feedback?.progress?.running || dashboardState.data?.last_run?.running);
  const detailRows = summary.tasks.map((task) => `
    <div class="multi-city-detail-row${isTaskTargetHit(task) ? " target-hit-row" : ""}" role="group">
      <div>${task.date_snapshot_mismatch ? '<span class="scope-warn-text stale-date-label">待查新日期</span>' : statusBadge(task.status)}</div>
      <div>
        <strong>${escapeHtml(taskRouteDisplay(task))}</strong>
        <span>${escapeHtml(taskDateText(task))}</span>
        ${renderTaskErrorSnippet(task)}
        ${renderAirchinaRecoverButton(task)}
      </div>
      <div class="price-cell">
        <strong>${task.latest_price ? escapeHtml(formatCurrencyAmount(task.currency, task.latest_price)) : "暂无"}</strong>
        ${task.legacy_reference ? '<span class="muted stale-price-hint">旧记录 · 航司未核实</span>' : task.date_snapshot_mismatch ? '<span class="muted stale-price-hint">改期前参考</span>' : ""}
        ${task.price_scope_changed ? '<span class="muted stale-price-hint">口径已变，不比较涨跌</span>' : ""}
        ${renderTaxScopePill(task)}
        ${renderPriceChangePill(task)}
        ${renderTargetPricePill(task)}
      </div>
      <div><span class="mobile-field-label muted">最近查询</span>${escapeHtml(formatQueryTime(task.last_query_time))}</div>
      <div>${detailButton(task)}</div>
      <div class="multi-city-detail-actions">
        <button class="ghost compact" type="button" data-task-action="run-route" data-key="${escapeHtml(task.route_key)}" data-provider="${escapeHtml(task.provider)}" ${task.is_expired || runningNow ? "disabled" : ""}>查询</button>
        <button class="ghost compact" type="button" data-task-action="edit-route" data-key="${escapeHtml(task.route_key)}">编辑</button>
        <button class="ghost compact" type="button" data-task-action="toggle-auto" data-key="${escapeHtml(task.route_key)}" data-enabled="${task.auto_query_enabled ? "true" : "false"}" ${task.is_expired ? "disabled" : ""}>${task.auto_query_enabled ? "关自动" : "开自动"}</button>
        <button class="ghost compact danger" type="button" data-task-action="delete-route" data-key="${escapeHtml(task.route_key)}">删除</button>
      </div>
    </div>
  `).join("");
  const detailRow = document.createElement("tr");
  detailRow.setAttribute("role", "row");
  detailRow.className = "multi-city-group-detail-tr";
  detailRow.innerHTML = `<td colspan="9" role="cell"><div class="multi-city-detail-list">${detailRows}</div></td>`;
  return detailRow;
}

function collectTaskTableControls(root) {
  const result = [];
  const visit = (node) => {
    if (!node) return;
    if (node !== root) {
      const tag = String(node.tagName || "").toUpperCase();
      const hasAction = Boolean(node.dataset?.taskAction || node.getAttribute?.("data-task-action"));
      if (hasAction || tag === "BUTTON" || tag === "INPUT" || tag === "SELECT" || tag === "TEXTAREA") result.push(node);
    }
    for (const child of Array.from(node.children || [])) visit(child);
  };
  visit(root);
  return result;
}

function captureTaskTableFocus(body) {
  try {
    if (typeof document === "undefined" || !body || !document.activeElement) return null;
    const active = document.activeElement;
    if (active === body || typeof body.contains !== "function" || !body.contains(active)) return null;
    const action = active.dataset?.taskAction || active.getAttribute?.("data-task-action") || "";
    const tag = String(active.tagName || "").toUpperCase();
    if (!action && tag !== "INPUT" && tag !== "BUTTON" && tag !== "SELECT" && tag !== "TEXTAREA") return null;
    return {
      id: active.id || "",
      action,
      key: active.dataset?.key ?? active.getAttribute?.("data-key") ?? "",
      provider: active.dataset?.provider ?? active.getAttribute?.("data-provider") ?? "",
      tag,
    };
  } catch (_error) {
    return null;
  }
}

function restoreTaskTableFocus(body, desc) {
  if (!desc || !body) return;
  try {
    const controls = collectTaskTableControls(body);
    const keyOf = (el) => el.dataset?.key ?? el.getAttribute?.("data-key") ?? "";
    const providerOf = (el) => el.dataset?.provider ?? el.getAttribute?.("data-provider") ?? "";
    const actionOf = (el) => el.dataset?.taskAction || el.getAttribute?.("data-task-action") || "";
    let target = desc.id ? controls.find((el) => (el.id || "") === desc.id) : null;
    if (!target && desc.action) {
      target = controls.find((el) => (
        actionOf(el) === desc.action
        && String(keyOf(el) || "") === String(desc.key || "")
        && (!desc.provider || !providerOf(el) || String(providerOf(el)) === String(desc.provider))
      ));
    }
    if (!target && !desc.action && desc.tag) {
      target = controls.find((el) => String(el.tagName || "").toUpperCase() === desc.tag && (el.id || "") === desc.id);
    }
    if (target && typeof target.focus === "function") {
      try { target.focus({ preventScroll: true }); } catch (_error) { target.focus(); }
    }
  } catch (_error) { /* focus restore is best-effort */ }
}

export function renderTasks(tasks) {
  const clearFiltersBtn = document.getElementById("clearTaskFiltersBtn");
  if (clearFiltersBtn) {
    const hasFilter = Boolean(
      document.getElementById("providerFilter")?.value
      || document.getElementById("cabinFilter")?.value
      || String(document.getElementById("routeSearchInput")?.value || "").trim()
      || dashboardState.activeTaskView !== "all",
    );
    clearFiltersBtn.hidden = !hasFilter;
  }
  const filtered = filteredTasks(tasks);
  const displayRows = collapseTaskGroups(filtered);
  const body = document.getElementById("taskTableBody");
  if (!body) return;
  renderTaskViewTabs(tasks);
  renderTaskSummary(filtered);
  if (dashboardState.expandedTaskGroups instanceof Set) {
    const validGroupKeys = new Set(displayRows.filter((item) => item.type === "task_group").map((item) => item.key));
    for (const key of Array.from(dashboardState.expandedTaskGroups)) {
      if (!validGroupKeys.has(key)) dashboardState.expandedTaskGroups.delete(key);
    }
  }
  const expandedKeys = dashboardState.expandedTaskGroups instanceof Set
    ? Array.from(dashboardState.expandedTaskGroups).sort()
    : [];
  const signature = JSON.stringify({
    view: dashboardState.activeTaskView,
    provider: document.getElementById("providerFilter")?.value || "",
    cabin: document.getElementById("cabinFilter")?.value || "",
    search: document.getElementById("routeSearchInput")?.value || "",
    expanded: expandedKeys,
    runningNow: Boolean(dashboardState.data?.run_feedback?.progress?.running || dashboardState.data?.last_run?.running),
    rows: displayRows,
    snapshots: dashboardState.data.snapshots || [],
  });
  if (signature === dashboardState.taskRenderSignature) return;
  dashboardState.taskRenderSignature = signature;
  const focusDescriptor = captureTaskTableFocus(body);
  body.innerHTML = "";

  if (!filtered.length) {
    const hasAnyRoutes = (dashboardState.data?.routes || []).length > 0;
    body.innerHTML = hasAnyRoutes
      ? '<tr><td colspan="9" class="muted">当前筛选条件下暂无任务</td></tr>'
      : '<tr><td colspan="9" class="empty-tasks-cell"><p>还没有监控任务。请先在「航线配置」添加想盯的航线。</p><button type="button" class="primary compact" data-task-action="goto-routes">去添加第一条航线</button></td></tr>';
    restoreTaskTableFocus(body, focusDescriptor);
    return;
  }

  for (const rowItem of displayRows) {
    if (rowItem.type === "task_group") {
      const groupRow = renderTaskGroupRow(rowItem);
      groupRow.setAttribute("role", "row");
      body.appendChild(groupRow);
      if (dashboardState.expandedTaskGroups instanceof Set && dashboardState.expandedTaskGroups.has(rowItem.key)) {
        const detailRow = renderTaskGroupDetailRow(rowItem);
        detailRow.setAttribute("role", "row");
        body.appendChild(detailRow);
      }
    } else {
      const taskRow = renderTaskRow(rowItem.task);
      taskRow.setAttribute("role", "row");
      body.appendChild(taskRow);
    }
  }
  restoreTaskTableFocus(body, focusDescriptor);
}

export function groupRoutesForDisplay(routes) {
  const groups = new Map();
  for (const route of routes || []) {
    const key = route.group_id || route.route_key;
    if (!groups.has(key)) {
      groups.set(key, {
        group_id: key,
        group_label: route.group_label || routeLabel(route),
        routes: [],
      });
    }
    groups.get(key).routes.push(route);
  }
  return Array.from(groups.values());
}

export function renderRoutes(routes) {
  const container = document.getElementById("routeList");
  const signature = JSON.stringify([routes || [], dashboardState.data.provider_options || null]);
  if (signature === dashboardState.routeRenderSignature) return;
  dashboardState.routeRenderSignature = signature;
  container.innerHTML = "";

  if (!routes.length) {
    container.innerHTML = `
      <div class="onboarding-card">
        <h3>从第一条航线开始</h3>
        <ol>
          <li><strong>添加航线</strong>：左侧填写出发地、目的地和日期，可设目标价或批量添加。</li>
          <li><strong>准备登录</strong>：到「浏览器档案」登录携程；国航在「国航官网」完成验证。</li>
          <li><strong>查看价格</strong>：开启 12h 自动查询，或到「查询任务」手动查价、看走势。</li>
        </ol>
        <div class="actions">
          <button type="button" class="primary compact" data-action="fill-example">填入示例航线</button>
          <button type="button" class="ghost compact" data-action="goto-profiles">去浏览器档案登录</button>
        </div>
      </div>
    `;
    return;
  }

  const orderedGroups = groupRoutesForDisplay(routes).slice().sort((left, right) => {
    const leftExpired = left.routes.every((item) => item.is_expired) ? 1 : 0;
    const rightExpired = right.routes.every((item) => item.is_expired) ? 1 : 0;
    return leftExpired - rightExpired;
  });

  const enabledSet = enabledProviderNames();
  for (const group of orderedGroups) {
    const route = group.routes[0];
    const isExpired = group.routes.every((item) => item.is_expired);
    const card = document.createElement("article");
    card.className = `route-card${isExpired ? " is-expired" : ""}`;
    if (group.routes.length > 1) card.classList.add("route-group-card");
    const providerNames = groupProviderNames(group.routes);
    const providers = providerNames.map(providerLabel).join("、");
    const offProviders = enabledSet ? providerNames.filter(p => !enabledSet.has(p)) : [];
    const onProviders = enabledSet ? providerNames.filter(p => enabledSet.has(p)) : providerNames;
    const allProvidersOff = Boolean(enabledSet && providerNames.length && onProviders.length === 0);
    const disabledAttr = (isExpired || allProvidersOff) ? "disabled" : "";
    const airlines = route.preferred_airlines?.join(", ") || "";
    const transferPolicy = providerNames.length && providerNames.every((name) => name === "airchina")
      ? "仅直飞"
      : transferPolicyLabel(route.transfer_policy || "any");
    const autoEnabledCount = group.routes.filter((item) => item.auto_query_enabled).length;
    const groupAutoAllOn = group.routes.length > 1 && autoEnabledCount === group.routes.length;
    const autoLine = isExpired || allProvidersOff
      ? ""
      : group.routes.length > 1
        ? (autoEnabledCount ? `<p class="muted">12h 自动：已开启 ${autoEnabledCount}/${group.routes.length} 条</p>` : "")
        : (route.auto_query_enabled
          ? `<p class="muted">下次自动：${escapeHtml(formatTimeUntil(route.auto_query_next_run_at))} · 每 ${escapeHtml(route.auto_query_interval_hours || 12)} 小时</p>`
          : "");
    const targetLine = route.target_price != null
      ? `<p>目标价：${escapeHtml(formatCurrencyAmount(route.target_currency || "CNY", route.target_price))}</p>`
      : "";
    const isMultiCityGroup = group.routes.some((item) => item.route_type === "multi_city");
    const groupSummary = group.routes.length > 1
      ? `<p class="route-group-summary">${isMultiCityGroup
        ? `${group.routes.length} 条多程候选 · ${escapeHtml(group.routes.slice(0, 4).map(routeLabel).join(" / "))}${group.routes.length > 4 ? " ..." : ""}`
        : `${group.routes.length} 条候选 · ${escapeHtml(Array.from(new Set(group.routes.map((item) => item.origin))).join("/"))} → ${escapeHtml(Array.from(new Set(group.routes.map((item) => item.destination))).join("/"))}`}</p>`
      : "";
    const groupProviderButtons = providerNames.length > 1
      ? providerNames.map((provider) => {
        const provOff = Boolean(enabledSet && !enabledSet.has(provider));
        return `<button class="ghost compact" type="button" data-action="run-group" data-group-id="${escapeHtml(group.group_id)}" data-provider="${escapeHtml(provider)}" ${isExpired || provOff ? "disabled" : ""} ${provOff ? 'title="该平台已停用，请到设置开启后再查询"' : ""}>
          仅查${escapeHtml(providerLabel(provider))}
        </button>`;
      }).join("")
      : "";
    const routeActions = group.routes.length > 1
      ? `
        <button class="ghost compact" type="button" data-action="run-group" data-group-id="${escapeHtml(group.group_id)}" ${disabledAttr}>查询整组</button>
        ${groupProviderButtons}
        <button class="ghost compact" type="button" data-action="toggle-group-auto" data-enabled="${groupAutoAllOn ? "true" : "false"}" data-group-id="${escapeHtml(group.group_id)}" ${disabledAttr}>
          ${groupAutoAllOn ? "关整组自动" : "开整组自动"}
        </button>
        ${isMultiCityGroup ? "" : `<button class="ghost compact" type="button" data-action="edit-group" data-group-id="${escapeHtml(group.group_id)}">编辑整组</button>`}
        <button class="ghost compact danger" type="button" data-action="delete-group" data-group-id="${escapeHtml(group.group_id)}">删除整组</button>
      `
      : `
        <button class="ghost compact" type="button" data-action="run-route" data-key="${escapeHtml(route.route_key)}" ${disabledAttr}>立即查询</button>
        <button class="ghost compact" type="button" data-action="toggle-auto" data-enabled="${route.auto_query_enabled ? "true" : "false"}" data-key="${escapeHtml(route.route_key)}" ${disabledAttr}>
          ${route.auto_query_enabled ? "关 12h 自动" : "开 12h 自动"}
        </button>
        <button class="ghost compact" type="button" data-action="edit" data-key="${escapeHtml(route.route_key)}"${isExpired ? ' title="行程日期已过，请编辑更新日期"' : ""}>编辑</button>
        <button class="ghost compact danger" type="button" data-action="delete" data-key="${escapeHtml(route.route_key)}">删除</button>
      `;
    const dateLine = taskDateText(route);
    card.innerHTML = `
      <div>
        <h3>${escapeHtml(group.group_label)}${isExpired ? ' <span class="expired-tag">已过期</span>' : ""}</h3>
        ${groupSummary}
        <p>${escapeHtml(dateLine)} · ${escapeHtml(providers)}</p>
        <p>${taskTripTypeLabel(route)} · ${escapeHtml(cabinLabel(route.cabin))} · ${escapeHtml(transferPolicy)} · ${escapeHtml(route.passengers)} 人${airlines ? ` · ${escapeHtml(airlines)}` : ""}</p>
        ${targetLine}
        ${autoLine}
        ${offProviders.length && !isExpired ? `<p class="muted route-off-provider-note">已停用平台暂不查询：${escapeHtml(offProviders.map(providerLabel).join("、"))}</p>` : ""}
      </div>
      <div class="card-actions">
        ${routeActions}
      </div>
    `;
    container.appendChild(card);
  }
}

export function renderGlobalRunStatus(progress = {}) {
  const badge = document.getElementById("globalRunStatus");
  if (!badge) return;
  const currentStage = progress.running
    ? String(progress.current_stage || dashboardState.data?.last_run?.current_stage || "").trim()
    : "";
  badge.title = currentStage ? `当前阶段：${currentStage}` : "";
  const tailRunning = typeof tailState !== "undefined"
    && (tailState.job?.items || []).some((job) => ACTIVE_TAIL_JOB_STATUSES.includes(job.status));
  if (progress.running) {
    badge.className = "status-badge scheduled";
    badge.textContent = "航线查询中";
  } else if (tailRunning) {
    badge.className = "status-badge scheduled";
    badge.textContent = "甩尾任务运行中";
  } else if ((progress.errors || []).length) {
    badge.className = "status-badge warning";
    badge.textContent = `最近有 ${progress.errors.length} 项异常`;
  } else {
    badge.className = "status-badge ok";
    badge.textContent = "就绪";
  }
}

let airchinaRecoveryTimer = null;
let airchinaStatusInFlight = false;
const airchinaRecoverySession = {
  routeKey: "",
  active: false,
  continuing: false,
  sawRunning: false,
  serverActive: false,
  preparing: false,
  preparingSession: false,
  continuingRequest: false,
  busyRequest: false,
  finalizing: false,
  summaryTextHold: null,
  summaryTextHoldIsTimeout: false,
  autoVerifyCleanCount: 0,
  lastAutoVerifyProbeAt: 0,
  autoVerifyInFlight: false,
  autoVerifyHoldUntilChange: false,
  autoTriggerNextContinue: false,
  continueIsAuto: false,
  trackSeq: null,
  trackedRouteKeys: [],
  trackStartedAt: 0,
  lastStatusState: "",
  lastStatusActive: null,
  lastStatusMessage: "",
  statusErrorSince: 0,
  statusTimeoutNotified: false,
  gen: 0,
};

function clearAirchinaRecoveryTimer() {
  if (airchinaRecoveryTimer === null || airchinaRecoveryTimer === undefined) return;
  const clearFn = typeof window !== "undefined" && typeof window.clearTimeout === "function"
    ? window.clearTimeout.bind(window)
    : (typeof clearTimeout === "function" ? clearTimeout : null);
  if (clearFn) {
    try { clearFn(airchinaRecoveryTimer); } catch (_error) { /* ignore */ }
  }
  airchinaRecoveryTimer = null;
}

function scheduleAirchinaRecoveryTimer(callback, delayMs) {
  clearAirchinaRecoveryTimer();
  const setFn = typeof window !== "undefined" && typeof window.setTimeout === "function"
    ? window.setTimeout.bind(window)
    : (typeof setTimeout === "function" ? setTimeout : null);
  if (!setFn) return;
  airchinaRecoveryTimer = setFn(() => {
    airchinaRecoveryTimer = null;
    Promise.resolve()
      .then(callback)
      .catch(() => {});
  }, Math.max(0, Number(delayMs) || 0));
}

function ensureAirchinaRecoveryTimer(delayMs) {
  if (!airchinaRecoverySession.active || !isAirchinaRecoveryBannerOpen()) return;
  if (airchinaRecoveryTimer !== null && airchinaRecoveryTimer !== undefined) return;
  scheduleAirchinaRecoveryTimer(pollAirchinaMonitorSessionStatus, delayMs);
}

function airchinaRecoveryPollDelay() {
  return (airchinaRecoverySession.continuing
    || airchinaRecoverySession.preparing
    || airchinaRecoverySession.preparingSession) ? 1200 : 3000;
}

export function stopAirchinaRecoveryPolling() {
  clearAirchinaRecoveryTimer();
}

export function airchinaRecoverySnapshot() {
  const hasTimer = airchinaRecoveryTimer !== null && airchinaRecoveryTimer !== undefined;
  return {
    ...airchinaRecoverySession,
    preparing: Boolean(airchinaRecoverySession.preparing || airchinaRecoverySession.preparingSession),
    hasTimer,
  };
}

function isAirchinaSessionRecoverableTask(task) {
  if (!task || task.provider !== "airchina") return false;
  if ("recovery_mode" in task) return task.recovery_mode === "verify_in_session";
  return Boolean(task.last_error && ["verify", "login"].includes(airchinaIssueKind(task.last_error)));
}

export function pendingAirchinaIssueRouteKeys() {
  const keys = [];
  for (const task of (dashboardState.data?.tasks || [])) {
    if (!isAirchinaSessionRecoverableTask(task) || !task.route_key) continue;
    if (!keys.includes(task.route_key)) keys.push(task.route_key);
  }
  return keys;
}

function setAirchinaRecoveryText(text) {
  if (typeof document === "undefined") return;
  const el = document.getElementById("airchinaMonitorRecoveryText");
  if (el) el.textContent = String(text || "");
}

function updateAirchinaRecoveryButtons() {
  if (typeof document === "undefined" || typeof document.getElementById !== "function") return;
  const busyRequest = Boolean(
    airchinaRecoverySession.continuing
    || airchinaRecoverySession.serverActive
    || airchinaRecoverySession.continuingRequest
    || airchinaRecoverySession.preparing
    || airchinaRecoverySession.preparingSession,
  );
  airchinaRecoverySession.busyRequest = busyRequest;
  const continueBtn = document.getElementById("airchinaMonitorContinueBtn");
  if (continueBtn) continueBtn.disabled = busyRequest;
  const reopenBtn = document.getElementById("airchinaMonitorReopenBtn");
  if (reopenBtn) reopenBtn.disabled = busyRequest;
  const allBtn = document.getElementById("airchinaMonitorContinueAllBtn");
  if (allBtn) {
    const pending = pendingAirchinaIssueRouteKeys();
    const showAll = pending.length > 1 || (!airchinaRecoverySession.routeKey && pending.length === 1);
    allBtn.hidden = !showAll;
    allBtn.disabled = busyRequest;
    if (showAll) allBtn.textContent = `重查全部待验证国航航线（${pending.length} 条）`;
  }
}

export function ensureAirchinaMonitorRecoveryBanner() {
  if (typeof document === "undefined" || typeof document.createElement !== "function") return null;
  const tabs = document.getElementById("workspaceTabs");
  const existing = document.getElementById("airchinaMonitorRecoveryBanner");
  if (existing) {
    try {
      const insideTasks = typeof existing.closest === "function" ? existing.closest(".task-workspace") : null;
      if (insideTasks && tabs && typeof tabs.insertAdjacentElement === "function") {
        tabs.insertAdjacentElement("afterend", existing);
      }
    } catch (_error) { /* keep existing placement */ }
    return existing;
  }
  const banner = document.createElement("div");
  banner.id = "airchinaMonitorRecoveryBanner";
  banner.className = "airchina-recovery-banner";
  banner.setAttribute("role", "status");
  banner.setAttribute("aria-live", "polite");
  banner.hidden = true;
  banner.innerHTML = `
    <div class="airchina-recovery-copy">
      <strong class="airchina-recovery-title">国航验证与查询恢复</strong>
      <p id="airchinaMonitorRecoveryText" class="airchina-recovery-text"></p>
    </div>
    <div class="airchina-recovery-actions">
      <label class="airchina-auto-continue-toggle" title="人工在浏览器窗口完成验证后，自动检测并继续查询所有待恢复国航航线"><input type="checkbox" id="airchinaMonitorAutoContinueChk" checked /><span>过验证后自动继续</span><span id="airchinaAutoVerifyHint" class="muted"></span></label>
      <button type="button" class="secondary compact" id="airchinaMonitorContinueBtn" data-airchina-recovery-action="continue">我已完成验证，继续查询</button>
      <button type="button" class="ghost compact" id="airchinaMonitorContinueAllBtn" data-airchina-recovery-action="continue-all" hidden></button>
      <button type="button" class="ghost compact" id="airchinaMonitorReopenBtn" data-airchina-recovery-action="reopen">重新打开国航窗口</button>
      <button type="button" class="ghost compact subtle-action" id="airchinaMonitorDismissBtn" data-airchina-recovery-action="dismiss" aria-label="收起国航恢复提示">收起</button>
    </div>
  `;
  if (typeof banner.addEventListener === "function") {
    banner.addEventListener("click", (event) => {
      const btn = event.target?.closest?.("button[data-airchina-recovery-action]");
      if (!btn || btn.disabled) return;
      event.preventDefault?.();
      handleAirchinaMonitorAction(btn.dataset.airchinaRecoveryAction || "", btn.dataset.key || "").catch((error) => {
        setAirchinaRecoveryText(chineseAirchinaErrorText(error, "国航恢复操作失败"));
      });
    });
  }
  if (typeof banner.addEventListener === "function") {
    banner.addEventListener("change", (event) => {
      if (event.target && event.target.id === "airchinaMonitorAutoContinueChk") {
        airchinaRecoverySession.autoVerifyCleanCount = 0;
        airchinaRecoverySession.autoVerifyHoldUntilChange = false;
        setAirchinaAutoVerifyHint("");
      }
    });
  }
  if (tabs && typeof tabs.insertAdjacentElement === "function") {
    tabs.insertAdjacentElement("afterend", banner);
  } else if (tabs && tabs.parentNode && typeof tabs.parentNode.insertBefore === "function") {
    tabs.parentNode.insertBefore(banner, tabs.nextSibling || null);
  } else {
    const loginBanner = document.getElementById("loginGuideBanner");
    if (loginBanner && typeof loginBanner.insertAdjacentElement === "function") loginBanner.insertAdjacentElement("afterend", banner);
    else if (document.querySelector?.(".shell") && typeof document.querySelector(".shell").appendChild === "function") document.querySelector(".shell").appendChild(banner);
    else if (document.body && typeof document.body.appendChild === "function") document.body.appendChild(banner);
  }
  return banner;
}

function isAirchinaRecoveryBannerOpen() {
  if (typeof document === "undefined" || typeof document.getElementById !== "function") return false;
  const banner = document.getElementById("airchinaMonitorRecoveryBanner");
  return Boolean(banner && !banner.hidden);
}

function isAirchinaTimeoutOrAbort(error) {
  if (!error || error.status) return false;
  if (error.name === "AbortError" || error.name === "TimeoutError" || error.isTimeout) return true;
  return /aborted|timeout|timed out|超时/i.test(String(error.message || ""));
}

function chineseAirchinaErrorText(error, fallback) {
  if (isAirchinaTimeoutOrAbort(error)) return "请求超时，正在核对国航会话状态…";
  const message = String(error?.message || "").trim();
  if (!message) return fallback;
  if (!/[一-龥]/.test(message)) return `${fallback}（请稍后重试）`;
  return message;
}

async function callAirchinaMonitorEndpoint(path, options = {}) {
  const { timeoutMs = 20000, ...rest } = options;
  let response;
  try {
    response = await fetchApi(path, { timeoutMs, ...rest });
  } catch (error) {
    if (error?.name === "AbortError" || /aborted|abort/i.test(String(error?.message || ""))) {
      const timeoutError = new Error("请求超时");
      timeoutError.isTimeout = true;
      throw timeoutError;
    }
    throw error;
  }
  if (!response.ok) {
    let detail = "";
    try { detail = await responseErrorMessage(response, ""); } catch (_error) { detail = ""; }
    const message = typeof detail === "string" && detail.trim()
      ? detail.trim()
      : `操作未成功（HTTP ${response.status || "错误"}），请稍后重试`;
    const err = new Error(message);
    err.status = response.status;
    throw err;
  }
  return await response.json().catch(() => ({}));
}

function trackedTaskRecovered(task, startedAt) {
  if (!task || task.last_error || task.status === "error") return false;
  if (task.last_error_at && startedAt) {
    const errAt = Date.parse(task.last_error_at);
    if (Number.isFinite(errAt) && errAt >= startedAt + 1500) return false;
  }
  return true;
}

function refreshAirchinaProfilesCache() {
  try {
    if (typeof fetchBrowserProfiles === "function") {
      Promise.resolve(fetchBrowserProfiles()).catch(() => {});
    }
  } catch (_error) { /* profile cache refresh is best-effort */ }
}

export async function finalizeAirchinaContinueBatch(gen = airchinaRecoverySession.gen) {
  if (airchinaRecoverySession.finalizing || gen !== airchinaRecoverySession.gen || !isAirchinaRecoveryBannerOpen()) return;
  airchinaRecoverySession.finalizing = true;
  try {
    try { await fetchDashboard(); } catch (_error) { /* dashboard state may already be fresh */ }
    if (gen !== airchinaRecoverySession.gen || !isAirchinaRecoveryBannerOpen()) return;
    airchinaRecoverySession.continuing = false;
    airchinaRecoverySession.sawRunning = false;
    airchinaRecoverySession.serverActive = false;
    airchinaRecoverySession.preparing = false;
    airchinaRecoverySession.preparingSession = false;
    airchinaRecoverySession.continuingRequest = false;
    refreshAirchinaProfilesCache();

    const tracked = Array.from(new Set((airchinaRecoverySession.trackedRouteKeys || []).map(String)));
    if (!tracked.length) {
      if (airchinaRecoverySession.continueIsAuto) airchinaRecoverySession.autoVerifyHoldUntilChange = true;
      airchinaRecoverySession.continueIsAuto = false;
      const statusMsg = airchinaRecoverySession.lastStatusMessage || "国航后台查询已结束，请核对任务列表结果。";
      airchinaRecoverySession.summaryTextHold = statusMsg;
      airchinaRecoverySession.summaryTextHoldIsTimeout = false;
      setAirchinaRecoveryText(statusMsg);
      updateAirchinaRecoveryButtons();
      return;
    }

    const tasks = dashboardState.data?.tasks || [];
    const failedByKey = new Map();
    let recoveredCount = 0;
    for (const key of tracked) {
      const task = tasks.find((item) => item && item.provider === "airchina" && item.route_key === key)
        || tasks.find((item) => item && item.route_key === key);
      if (trackedTaskRecovered(task, airchinaRecoverySession.trackStartedAt)) {
        recoveredCount += 1;
      } else {
        failedByKey.set(key, task?.last_error || (task ? "仍未取得新报价" : "航线已修改或删除"));
      }
    }
    for (const task of tasks) {
      if (task && task.last_error && isAirchinaSessionRecoverableTask(task) && !failedByKey.has(task.route_key)) {
        failedByKey.set(task.route_key || `untracked-${failedByKey.size}`, task.last_error);
      }
    }

    if (!failedByKey.size && tracked.length > 0) {
      const banner = document.getElementById("airchinaMonitorRecoveryBanner");
      if (banner) banner.hidden = true;
      airchinaRecoverySession.active = false;
      airchinaRecoverySession.summaryTextHold = null;
      airchinaRecoverySession.continueIsAuto = false;
      stopAirchinaRecoveryPolling();
      updateAirchinaRecoveryButtons();
      try { renderLoginGuideBanner(); } catch (_error) { /* ignore */ }
      try { notifyComplete("国航恢复查询已完成", { durationMs: 3000 }); } catch (_error) { /* ignore */ }
      return;
    }

    const banner = document.getElementById("airchinaMonitorRecoveryBanner");
    if (banner) banner.hidden = false;
    airchinaRecoverySession.active = true;
    const failures = Array.from(failedByKey.values());
    const reasonSummary = Array.from(new Set(failures.map((item) => String(item).trim()).filter(Boolean))).slice(0, 2).join("；");
    const text = `已恢复 ${recoveredCount} 条，剩余 ${failedByKey.size} 条未恢复（原因：${reasonSummary || "待处理"}）`;
    airchinaRecoverySession.summaryTextHold = text;
    airchinaRecoverySession.summaryTextHoldIsTimeout = false;
    if (airchinaRecoverySession.continueIsAuto) airchinaRecoverySession.autoVerifyHoldUntilChange = true;
    airchinaRecoverySession.continueIsAuto = false;
    setAirchinaRecoveryText(text);
    updateAirchinaRecoveryButtons();
    try { notifyComplete("部分国航航线未恢复，请查看恢复横幅", { kind: "warning", durationMs: 4200 }); } catch (_error) { /* ignore */ }
  } finally {
    if (airchinaRecoverySession.gen === gen) airchinaRecoverySession.finalizing = false;
  }
}

async function applyAirchinaMonitorStatus(data, gen = airchinaRecoverySession.gen) {
  if (gen !== airchinaRecoverySession.gen || !isAirchinaRecoveryBannerOpen() || !data) return;
  const state = String(data.state || "");
  const isRunning = Boolean(data.active || state === "running");
  const hasRunSeq = data.run_seq !== undefined && data.run_seq !== null && Number.isFinite(Number(data.run_seq));
  const runSeq = hasRunSeq ? Number(data.run_seq) : null;
  const sessionStateChanged = airchinaRecoverySession.lastStatusState !== state
    || airchinaRecoverySession.lastStatusActive !== isRunning;
  airchinaRecoverySession.lastStatusState = state;
  airchinaRecoverySession.lastStatusActive = isRunning;
  airchinaRecoverySession.lastStatusMessage = typeof data.message === "string" ? data.message : "";

  if (sessionStateChanged) refreshAirchinaProfilesCache();

  if (!airchinaRecoverySession.continuing && isRunning) {
    airchinaRecoverySession.continuing = true;
    airchinaRecoverySession.sawRunning = true;
    airchinaRecoverySession.trackSeq = runSeq;
    airchinaRecoverySession.trackedRouteKeys = [];
    airchinaRecoverySession.trackStartedAt = Date.now();
    airchinaRecoverySession.summaryTextHold = null;
  }

  if (airchinaRecoverySession.continuing) {
    if (airchinaRecoverySession.trackSeq !== null && runSeq !== null && runSeq < airchinaRecoverySession.trackSeq) {
      updateAirchinaRecoveryButtons();
      return;
    }
    if (isRunning) {
      airchinaRecoverySession.sawRunning = true;
      airchinaRecoverySession.serverActive = true;
      airchinaRecoverySession.preparing = false;
      airchinaRecoverySession.preparingSession = false;
      airchinaRecoverySession.summaryTextHold = null;
      setAirchinaRecoveryText((typeof data.message === "string" && data.message.trim()) ? data.message : "正在后台重查国航航线…");
      updateAirchinaRecoveryButtons();
      return;
    }
    airchinaRecoverySession.serverActive = false;
    await finalizeAirchinaContinueBatch(gen);
    return;
  }

  airchinaRecoverySession.serverActive = false;
  if (state === "preparing") {
    airchinaRecoverySession.preparingSession = true;
    if (!airchinaRecoverySession.summaryTextHold) setAirchinaRecoveryText("正在打开国航浏览器…");
  } else {
    airchinaRecoverySession.preparing = false;
    airchinaRecoverySession.preparingSession = false;
    const fallback = state === "closed" ? "国航验证窗口已关闭，可点击重新打开窗口。" : "国航会话状态已更新，可点击继续查询。";
    if (airchinaRecoverySession.summaryTextHold && airchinaRecoverySession.summaryTextHoldIsTimeout) {
      airchinaRecoverySession.summaryTextHold = null;
      airchinaRecoverySession.summaryTextHoldIsTimeout = false;
    }
    if (!airchinaRecoverySession.summaryTextHold) {
      setAirchinaRecoveryText((typeof data.message === "string" && data.message.trim()) ? data.message : fallback);
    }
  }
  updateAirchinaRecoveryButtons();
  maybeProbeAirchinaAutoContinue(gen);
}

function isAirchinaAutoContinueEnabled() {
  if (typeof document === "undefined" || typeof document.getElementById !== "function") return false;
  try {
    const chk = document.getElementById("airchinaMonitorAutoContinueChk");
    return Boolean(chk && chk.checked);
  } catch (_error) {
    return false;
  }
}

function setAirchinaAutoVerifyHint(text) {
  if (typeof document === "undefined" || typeof document.getElementById !== "function") return;
  try {
    const el = document.getElementById("airchinaAutoVerifyHint");
    if (el) el.textContent = String(text || "");
  } catch (_error) { /* ignore */ }
}

function maybeProbeAirchinaAutoContinue(gen) {
  if (!airchinaRecoverySession.active || !isAirchinaRecoveryBannerOpen()) return;
  if (!isAirchinaAutoContinueEnabled()) {
    airchinaRecoverySession.autoVerifyCleanCount = 0;
    setAirchinaAutoVerifyHint("");
    return;
  }
  const state = String(airchinaRecoverySession.lastStatusState || "");
  if (state !== "waiting_user" && state !== "ready") {
    airchinaRecoverySession.autoVerifyCleanCount = 0;
    setAirchinaAutoVerifyHint("");
    return;
  }
  if (airchinaRecoverySession.continuing || airchinaRecoverySession.continuingRequest
      || airchinaRecoverySession.preparing || airchinaRecoverySession.preparingSession
      || airchinaRecoverySession.serverActive || airchinaRecoverySession.autoVerifyInFlight
      || airchinaRecoverySession.finalizing || airchinaRecoverySession.autoTriggerNextContinue) {
    return;
  }
  const now = Date.now();
  if (now - Number(airchinaRecoverySession.lastAutoVerifyProbeAt || 0) < 2500) return;
  airchinaRecoverySession.lastAutoVerifyProbeAt = now;
  airchinaRecoverySession.autoVerifyInFlight = true;
  callAirchinaMonitorEndpoint("/api/airchina/monitor-session/verify-probe", { method: "GET", timeoutMs: 12000 })
    .then((data) => {
      if (gen !== airchinaRecoverySession.gen || !isAirchinaRecoveryBannerOpen()) return;
      if (!isAirchinaAutoContinueEnabled()) {
        airchinaRecoverySession.autoVerifyCleanCount = 0;
        setAirchinaAutoVerifyHint("");
        return;
      }
      const keys = data && Array.isArray(data.pending_route_keys)
        ? Array.from(new Set(data.pending_route_keys.map(String).filter(Boolean)))
        : [];
      if (data && data.cleared && keys.length && data.page_state === "query_page_unverified") {
        if (airchinaRecoverySession.autoVerifyHoldUntilChange) {
          airchinaRecoverySession.autoVerifyCleanCount = 0;
          setAirchinaAutoVerifyHint("（上次自动恢复未完成，页面再次出现验证并解除后重试）");
          return;
        }
        airchinaRecoverySession.autoVerifyCleanCount = Number(airchinaRecoverySession.autoVerifyCleanCount || 0) + 1;
        if (airchinaRecoverySession.autoVerifyCleanCount >= 2) {
          airchinaRecoverySession.autoVerifyCleanCount = 0;
          setAirchinaAutoVerifyHint("");
          airchinaRecoverySession.autoTriggerNextContinue = true;
          handleAirchinaMonitorAction("continue", "", keys).catch((error) => {
            airchinaRecoverySession.autoTriggerNextContinue = false;
            if (airchinaRecoverySession.continueIsAuto) airchinaRecoverySession.autoVerifyHoldUntilChange = true;
            setAirchinaRecoveryText(chineseAirchinaErrorText(error, "自动继续查询失败"));
          });
        } else {
          setAirchinaAutoVerifyHint("（已检测到验证解除，复核中…）");
        }
      } else {
        airchinaRecoverySession.autoVerifyCleanCount = 0;
        if (data && data.cleared === false
            && ["needs_verification", "blocked", "stale_results", "needs_notice_confirmation", "not_official_page"].includes(data.page_state)) {
          airchinaRecoverySession.autoVerifyHoldUntilChange = false;
        }
        setAirchinaAutoVerifyHint(data?.page_state === "awaiting_confirmation"
          ? "（请检查原窗口，确认完成验证后可手动继续）" : "");
      }
    })
    .catch(() => {
      airchinaRecoverySession.autoVerifyCleanCount = 0;
    })
    .finally(() => {
      airchinaRecoverySession.autoVerifyInFlight = false;
      if (airchinaRecoverySession.active && isAirchinaRecoveryBannerOpen()) {
        ensureAirchinaRecoveryTimer(1200);
      }
    });
}

function handleAirchinaStatusPollError(error) {
  const now = Date.now();
  if (!airchinaRecoverySession.statusErrorSince) airchinaRecoverySession.statusErrorSince = now;
  const errElapsed = now - airchinaRecoverySession.statusErrorSince;
  if (airchinaRecoverySession.continuing && errElapsed >= 20000) {
    const text = "状态核对超时：网络持续异常，未能确认国航重查结果，请检查网络后刷新任务列表。";
    airchinaRecoverySession.continuing = false;
    airchinaRecoverySession.sawRunning = false;
    airchinaRecoverySession.serverActive = false;
    airchinaRecoverySession.summaryTextHold = text;
    airchinaRecoverySession.summaryTextHoldIsTimeout = true;
    setAirchinaRecoveryText(text);
    updateAirchinaRecoveryButtons();
    if (!airchinaRecoverySession.statusTimeoutNotified) {
      airchinaRecoverySession.statusTimeoutNotified = true;
      try { notifyComplete(text, { kind: "warning", durationMs: 5200 }); } catch (_err) { /* ignore */ }
    }
    return;
  }
  if (isAirchinaTimeoutOrAbort(error) && !airchinaRecoverySession.summaryTextHold) {
    setAirchinaRecoveryText("状态请求超时或网络异常，正在自动重试核对国航会话…");
  }
  updateAirchinaRecoveryButtons();
}

export async function pollAirchinaMonitorSessionStatus() {
  if (!airchinaRecoverySession.active || !isAirchinaRecoveryBannerOpen()) {
    stopAirchinaRecoveryPolling();
    return;
  }
  if (airchinaStatusInFlight) {
    ensureAirchinaRecoveryTimer(300);
    return;
  }
  airchinaStatusInFlight = true;
  clearAirchinaRecoveryTimer();
  const gen = airchinaRecoverySession.gen;
  try {
    if (!document.hidden || airchinaRecoverySession.continuing) {
      const data = await callAirchinaMonitorEndpoint("/api/airchina/monitor-session/status", { method: "GET", timeoutMs: 8000 });
      if (gen === airchinaRecoverySession.gen) {
        airchinaRecoverySession.statusErrorSince = 0;
        airchinaRecoverySession.statusTimeoutNotified = false;
        await applyAirchinaMonitorStatus(data, gen);
      }
    } else {
      maybeProbeAirchinaAutoContinue(gen);
    }
  } catch (error) {
    if (gen === airchinaRecoverySession.gen && isAirchinaRecoveryBannerOpen()) {
      handleAirchinaStatusPollError(error);
    }
  } finally {
    airchinaStatusInFlight = false;
    if (airchinaRecoverySession.active && isAirchinaRecoveryBannerOpen()) {
      ensureAirchinaRecoveryTimer(airchinaRecoveryPollDelay());
    }
  }
}

export function startAirchinaRecoveryPolling() {
  if (!airchinaRecoverySession.active || !isAirchinaRecoveryBannerOpen()) {
    clearAirchinaRecoveryTimer();
    return;
  }
  ensureAirchinaRecoveryTimer(airchinaRecoveryPollDelay());
}

export function syncAirchinaRecoveryAfterDashboard() {
  if (typeof document === "undefined" || !airchinaRecoverySession.continuing) return;
  if (!isAirchinaRecoveryBannerOpen()) return;
  const running = Boolean(dashboardState.data?.last_run?.running || dashboardState.data?.run_feedback?.progress?.running);
  if (running) {
    airchinaRecoverySession.sawRunning = true;
    airchinaRecoverySession.summaryTextHold = null;
    const stage = String(dashboardState.data?.run_feedback?.progress?.current_stage || dashboardState.data?.last_run?.current_stage || "").trim();
    setAirchinaRecoveryText(stage ? `正在后台继续查询… ${stage}` : "正在后台继续查询…");
    updateAirchinaRecoveryButtons();
  }
  // Completion is decided ONLY by authoritative /status active:false (true from before HTTP 200
  // until _query_routes final summary/snapshots commit). dashboard's run_summary.running lags
  // _airchina_monitor_query_active at batch start, so stale dashboard running:false must never finalize.
}

export async function handleAirchinaMonitorAction(action, routeKey = "", explicitRouteKeys = null) {
  try {
    const kind = String(action || "").trim();
    if (kind === "dismiss" || kind === "close" || kind === "airchina-recover-dismiss") {
      airchinaRecoverySession.gen += 1;
      airchinaRecoverySession.active = false;
      airchinaRecoverySession.continuing = false;
      airchinaRecoverySession.sawRunning = false;
      airchinaRecoverySession.serverActive = false;
      airchinaRecoverySession.preparing = false;
      airchinaRecoverySession.preparingSession = false;
      airchinaRecoverySession.continuingRequest = false;
      airchinaRecoverySession.finalizing = false;
      airchinaRecoverySession.summaryTextHold = null;
      airchinaRecoverySession.autoVerifyCleanCount = 0;
      airchinaRecoverySession.autoVerifyHoldUntilChange = false;
      airchinaRecoverySession.autoTriggerNextContinue = false;
      airchinaRecoverySession.continueIsAuto = false;
      setAirchinaAutoVerifyHint("");
      airchinaRecoverySession.trackSeq = null;
      airchinaRecoverySession.trackedRouteKeys = [];
      airchinaRecoverySession.statusErrorSince = 0;
      airchinaRecoverySession.statusTimeoutNotified = false;
      stopAirchinaRecoveryPolling();
      const banner = typeof document !== "undefined" ? document.getElementById("airchinaMonitorRecoveryBanner") : null;
      if (banner) banner.hidden = true;
      updateAirchinaRecoveryButtons();
      try { renderLoginGuideBanner(); } catch (_err) { /* ignore */ }
      return { dismissed: true };
    }

    if (kind === "airchina-recover" || kind === "prepare" || kind === "open" || kind === "reopen" || kind === "airchina-recover-reopen") {
      const banner = ensureAirchinaMonitorRecoveryBanner();
      if (!banner) return null;
      const wasHidden = Boolean(banner.hidden);
      banner.hidden = false;
      if (wasHidden && typeof banner.scrollIntoView === "function") {
        try { banner.scrollIntoView({ behavior: "smooth", block: "start" }); } catch (_err) { banner.scrollIntoView(); }
      }
      airchinaRecoverySession.active = true;
      airchinaRecoverySession.summaryTextHold = null;
      airchinaRecoverySession.autoVerifyCleanCount = 0;
      airchinaRecoverySession.autoVerifyHoldUntilChange = false;
      airchinaRecoverySession.autoTriggerNextContinue = false;
      airchinaRecoverySession.continueIsAuto = false;
      setAirchinaAutoVerifyHint("");
      refreshAirchinaProfilesCache();
      if (airchinaRecoverySession.continuing || airchinaRecoverySession.serverActive) {
        updateAirchinaRecoveryButtons();
        startAirchinaRecoveryPolling();
        return null;
      }
      const targetKey = String(routeKey || airchinaRecoverySession.routeKey || "").trim();
      airchinaRecoverySession.routeKey = targetKey;
      airchinaRecoverySession.continuing = false;
      airchinaRecoverySession.sawRunning = false;
      airchinaRecoverySession.preparingSession = false;
      airchinaRecoverySession.finalizing = false;
      airchinaRecoverySession.statusErrorSince = 0;
      airchinaRecoverySession.statusTimeoutNotified = false;
      const myGen = ++airchinaRecoverySession.gen;
      airchinaRecoverySession.preparing = true;
      setAirchinaRecoveryText("正在打开国航浏览器…");
      updateAirchinaRecoveryButtons();
      startAirchinaRecoveryPolling();
      try {
        const data = await callAirchinaMonitorEndpoint("/api/airchina/monitor-session/prepare", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(targetKey ? { route_key: targetKey } : {}),
          timeoutMs: 25000,
        });
        if (myGen !== airchinaRecoverySession.gen) return data;
        airchinaRecoverySession.preparing = false;
        await applyAirchinaMonitorStatus(data, myGen);
        startAirchinaRecoveryPolling();
        await pollAirchinaMonitorSessionStatus();
        startAirchinaRecoveryPolling();
        return data;
      } catch (error) {
        if (myGen !== airchinaRecoverySession.gen) return null;
        airchinaRecoverySession.preparing = false;
        if (isAirchinaTimeoutOrAbort(error)) {
          if (isAirchinaRecoveryBannerOpen() && !airchinaRecoverySession.summaryTextHold) setAirchinaRecoveryText("请求超时，正在核对国航会话状态…");
          updateAirchinaRecoveryButtons();
          startAirchinaRecoveryPolling();
          await pollAirchinaMonitorSessionStatus();
          return null;
        }
        const message = chineseAirchinaErrorText(error, "打开国航浏览器失败，请稍后重试");
        if (isAirchinaRecoveryBannerOpen()) setAirchinaRecoveryText(message);
        updateAirchinaRecoveryButtons();
        startAirchinaRecoveryPolling();
        try { notifyComplete(message, { kind: "warning", durationMs: 4800 }); } catch (_err) { /* ignore */ }
        return null;
      }
    }

    if (kind === "continue" || kind === "continue-all" || kind === "airchina-recover-continue" || kind === "airchina-recover-continue-all") {
      const banner = ensureAirchinaMonitorRecoveryBanner();
      if (!banner) return null;
      banner.hidden = false;
      airchinaRecoverySession.active = true;
      const isAutoContinue = Boolean(airchinaRecoverySession.autoTriggerNextContinue);
      airchinaRecoverySession.autoTriggerNextContinue = false;
      airchinaRecoverySession.summaryTextHold = null;
      airchinaRecoverySession.autoVerifyCleanCount = 0;
      if (airchinaRecoverySession.continuing || airchinaRecoverySession.serverActive || airchinaRecoverySession.continuingRequest) {
        updateAirchinaRecoveryButtons();
        startAirchinaRecoveryPolling();
        return null;
      }
      if (!isAutoContinue) airchinaRecoverySession.autoVerifyHoldUntilChange = false;
      const isAll = kind === "continue-all" || kind === "airchina-recover-continue-all";
      const pendingKeys = pendingAirchinaIssueRouteKeys();
      let routeKeys = [];
      if (Array.isArray(explicitRouteKeys) && explicitRouteKeys.length) {
        routeKeys = Array.from(new Set(explicitRouteKeys.map(String).filter(Boolean)));
      } else if (isAll) {
        routeKeys = pendingKeys.length ? pendingKeys : (airchinaRecoverySession.routeKey ? [airchinaRecoverySession.routeKey] : []);
      } else if (routeKey) {
        routeKeys = [String(routeKey)];
      } else if (airchinaRecoverySession.routeKey) {
        routeKeys = [airchinaRecoverySession.routeKey];
      } else if (pendingKeys.length) {
        routeKeys = pendingKeys;
      } else {
        routeKeys = Array.from(new Set(
          (dashboardState.data?.tasks || [])
            .filter((task) => task.provider === "airchina" && task.route_key)
            .map((task) => task.route_key),
        ));
      }
      routeKeys = Array.from(new Set(routeKeys.map(String).filter(Boolean)));
      if (!routeKeys.length) {
        const message = "未找到需要重查的国航航线，请先在任务列表选择航线。";
        setAirchinaRecoveryText(message);
        updateAirchinaRecoveryButtons();
        try { notifyComplete(message, { kind: "warning", durationMs: 4000 }); } catch (_err) { /* ignore */ }
        return null;
      }
      airchinaRecoverySession.continueIsAuto = isAutoContinue;
      const myGen = ++airchinaRecoverySession.gen;
      airchinaRecoverySession.continuingRequest = true;
      airchinaRecoverySession.finalizing = false;
      airchinaRecoverySession.statusErrorSince = 0;
      airchinaRecoverySession.statusTimeoutNotified = false;
      updateAirchinaRecoveryButtons();
      try {
        const data = await callAirchinaMonitorEndpoint("/api/airchina/monitor-session/continue", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ route_keys: routeKeys }),
          timeoutMs: 20000,
        });
        if (myGen !== airchinaRecoverySession.gen) return data;
        airchinaRecoverySession.continuingRequest = false;
        if (data && data.started === false) {
          if (isAutoContinue) airchinaRecoverySession.autoVerifyHoldUntilChange = true;
          airchinaRecoverySession.continuing = false;
          const message = data.message || "国航重查未启动";
          setAirchinaRecoveryText(message);
          updateAirchinaRecoveryButtons();
          startAirchinaRecoveryPolling();
          notifyComplete(message, { kind: "warning", durationMs: 4800 });
          return data;
        }
        airchinaRecoverySession.continuing = true;
        airchinaRecoverySession.sawRunning = false;
        airchinaRecoverySession.serverActive = false;
        airchinaRecoverySession.preparing = false;
        airchinaRecoverySession.preparingSession = false;
        airchinaRecoverySession.trackSeq = (data && data.run_seq !== undefined && data.run_seq !== null && Number.isFinite(Number(data.run_seq)))
          ? Number(data.run_seq)
          : null;
        airchinaRecoverySession.trackedRouteKeys = routeKeys;
        airchinaRecoverySession.trackStartedAt = Date.now();
        setAirchinaRecoveryText("正在后台继续查询…");
        updateAirchinaRecoveryButtons();
        notifyComplete("已开始继续查询");
        try { scheduleDashboardPolling(1200); } catch (_error) { /* minimal test environment */ }
        try { Promise.resolve(fetchDashboard()).catch(() => {}); } catch (_error) { /* dashboard polling retries */ }
        if (myGen !== airchinaRecoverySession.gen) return data;
        await pollAirchinaMonitorSessionStatus();
        startAirchinaRecoveryPolling();
        return data;
      } catch (error) {
        if (myGen !== airchinaRecoverySession.gen) return null;
        airchinaRecoverySession.continuingRequest = false;
        if (isAutoContinue) airchinaRecoverySession.autoVerifyHoldUntilChange = true;
        if (isAirchinaTimeoutOrAbort(error)) {
          if (isAirchinaRecoveryBannerOpen() && !airchinaRecoverySession.summaryTextHold) setAirchinaRecoveryText("请求超时，正在核对国航会话状态…");
          updateAirchinaRecoveryButtons();
          startAirchinaRecoveryPolling();
          await pollAirchinaMonitorSessionStatus();
          return null;
        }
        const message = chineseAirchinaErrorText(error, "继续查询启动失败，请稍后重试");
        if (isAirchinaRecoveryBannerOpen()) setAirchinaRecoveryText(message);
        updateAirchinaRecoveryButtons();
        startAirchinaRecoveryPolling();
        try { notifyComplete(message, { kind: "warning", durationMs: 5000 }); } catch (_err) { /* ignore */ }
        return null;
      }
    }
    return null;
  } catch (error) {
    const message = chineseAirchinaErrorText(error, "国航恢复操作失败");
    setAirchinaRecoveryText(message);
    try { notifyComplete(message, { kind: "warning", durationMs: 4600 }); } catch (_err) { /* ignore */ }
    return null;
  }
}

export function renderDashboard(data) {
  dashboardState.data = data;
  const optionsSignature = JSON.stringify({
    providers: data.provider_options || [],
    cabins: data.cabin_options || [],
    registry: data.provider_registry || [],
  });
  if (optionsSignature !== dashboardState.optionsSignature) {
    dashboardState.optionsSignature = optionsSignature;
    renderProviderOptions(data.provider_options || []);
    renderCabinOptions(data.cabin_options || []);
    if (typeof syncProviderCapabilities === "function") {
      syncProviderCapabilities();
    }
    const tailProviderSelect = document.getElementById("tailProviderSelect");
    const enabledProviders = data.provider_options || [];
    if (tailProviderSelect) {
      const hasCtrip = enabledProviders.includes("ctrip");
      const hasFeizhu = enabledProviders.includes("feizhu");
      for (const option of Array.from(tailProviderSelect.options || [])) {
        if (option.value === "ctrip") option.disabled = !hasCtrip;
        else if (option.value === "feizhu") option.disabled = !hasFeizhu;
        else if (option.value === "both") option.disabled = !(hasCtrip && hasFeizhu);
      }
      const currentVal = tailProviderSelect.value;
      const currentDisabled = Array.from(tailProviderSelect.options || []).some(
        (opt) => opt.value === currentVal && opt.disabled
      );
      if (currentDisabled || !["both", "ctrip", "feizhu"].includes(currentVal)) {
        tailProviderSelect.value = hasCtrip && hasFeizhu ? "both" : hasCtrip ? "ctrip" : hasFeizhu ? "feizhu" : currentVal;
        if (typeof updateTailSearchScope === "function") updateTailSearchScope();
        if (typeof updateTailFormSummary === "function") updateTailFormSummary();
      }
    }
  }
  renderMonitorMetrics(data.tasks || []);
  renderTasks(data.tasks || []);
  renderAirChinaGateBanner(data.airchina_query_policy || null);
  renderRunProgressSummary(data.run_feedback?.progress || {});
  renderGlobalRunStatus(data.run_feedback?.progress || {});
  renderResultChangeSummary(data.run_feedback || {});
  renderRoutes(data.routes || []);
  renderLoginGuideBanner();
  renderExpiredShiftBar(data.tasks || []);
  renderSessionHints(data.session_hints || []);
  updateWorkspaceTabs();
  const overviewDetails = document.getElementById("dashboardOverviewDetails");
  const overviewSummary = document.getElementById("dashboardOverviewSummary");
  if (overviewDetails && overviewSummary) {
    const progress = data.run_feedback?.progress || {};
    const changes = data.run_feedback?.changes || {};
    const downCount = Number(changes.counts?.down || 0);
    const upCount = Number(changes.counts?.up || 0);
    const hasActivity = Boolean(
      progress.running || progress.finished_at || Number(progress.saved || 0) > 0
      || (progress.errors || []).length > 0 || Number(changes.total_saved_pairs || 0) > 0
    );
    overviewDetails.hidden = !hasActivity;
    if (!hasActivity) {
      delete overviewDetails.dataset.userToggled;
    } else {
      overviewSummary.textContent = progress.running
        ? `本轮查询进行中（${progress.completed_targets || 0}/${progress.total_targets || 0}）`
        : (downCount === 0 && upCount === 0 && !progress.saved
          ? "上一轮查询已完成 · 无涨跌变化"
          : `上一轮查询：降价 ${downCount} · 涨价 ${upCount} · 已保存 ${progress.saved || 0} 条`);
      const isMobile = window.matchMedia && window.matchMedia("(max-width: 640px)").matches;
      if (!overviewDetails.dataset.userToggled && !isMobile) overviewDetails.open = Boolean(progress.running);
    }
  }
  const routes = data.routes || [];
  const hasRoutes = routes.length > 0;
  const allRoutesExpired = hasRoutes && routes.every((route) => Boolean(route?.is_expired));
  const runAllBtn = document.getElementById("runAllBtn");
  const reloadBtn = document.getElementById("reloadBtn");
  const runInProgress = Boolean(data.run_feedback?.progress?.running || data.last_run?.running);
  if (runAllBtn) {
    runAllBtn.disabled = !hasRoutes || runInProgress || allRoutesExpired;
    runAllBtn.textContent = runInProgress ? "查询进行中…" : "立即查询全部";
    runAllBtn.title = !hasRoutes
      ? "请先在「航线配置」添加航线"
      : allRoutesExpired
        ? "全部航线日期已过，请先编辑日期或顺延"
        : runInProgress ? "查询正在运行中" : "";
  }
  if (reloadBtn && !reloadBtn.dataset.busy) reloadBtn.disabled = false;
  syncAirchinaRecoveryAfterDashboard();
}

export async function fetchDashboard() {
  const currentProvider = document.getElementById("providerFilter").value;
  const currentCabin = document.getElementById("cabinFilter").value;
  const currentSearch = document.getElementById("routeSearchInput").value;
  const response = await fetchApi("/api/dashboard", { timeoutMs: 12000 });
  if (!response.ok) {
    throw new Error(await responseErrorMessage(response, "读取控制台数据失败"));
  }
  const data = await response.json();
  renderDashboard(data);
  document.getElementById("providerFilter").value = currentProvider;
  document.getElementById("cabinFilter").value = currentCabin;
  document.getElementById("routeSearchInput").value = currentSearch;
  renderTasks(dashboardState.data.tasks || []);
}

export let cachedLogLines = [];

export function isAnomalousLogLine(line) {
  let text = String(line || "").toLowerCase();
  text = text.replace(/\b(errors?|failed|failures?)\s*[=:]\s*0\b/g, "");
  text = text.replace(/(无错误|无异常|未报错|未失效|未失败|0\s*个错误|0\s*个失败)/g, "");
  text = text.replace(/(暂停已解除|验证已解除|验证通过|已完成验证|已恢复正常|恢复正常|恢复成功|错误已清除)/g, "");
  return /(\berror\b|\bcritical\b|\btraceback\b|\bexception\b|\bwarning\b|\bfailed\b|\bfailure\b|timed out|timeout|失败|错误|异常|警告|暂停|限流|受限|失效|验证码|超时)/.test(text);
}

export function renderLogLines() {
  const logBox = document.getElementById("logBox");
  if (!logBox) return;
  const keyword = (document.getElementById("logFilterInput")?.value || "").trim().toLowerCase();
  const errorOnly = Boolean(document.getElementById("logErrorOnlyInput")?.checked);
  const filtered = cachedLogLines.filter((line) => {
    const lowered = line.toLowerCase();
    if (errorOnly && !isAnomalousLogLine(line)) return false;
    return !keyword || lowered.includes(keyword);
  }).map((line) => line.replace(/^\[flight_tracker\.log\]\s*/, "")).reverse();
  if (!filtered.length) {
    logBox.textContent = cachedLogLines.length ? "没有匹配的日志行" : "暂无日志";
  } else {
    logBox.innerHTML = filtered.map((line) => {
      const level = /\b(ERROR|CRITICAL|Traceback)\b/.test(line) ? "error"
        : /\b(WARNING|WARN)\b/.test(line) ? "warn" : "info";
      return `<span class="log-line log-line-${level}">${escapeHtml(line)}</span>`;
    }).join("\n");
  }
  logBox.scrollTop = 0;
}

export async function fetchLog() {
  const logBox = document.getElementById("logBox");
  if (!logBox) return;
  try {
    const response = await fetchApi("/api/log");
    if (!response.ok) throw new Error("log request failed");
    const data = await response.json();
    cachedLogLines = Array.isArray(data.lines) ? data.lines : [];
    renderLogLines();
  } catch {
    logBox.textContent = "日志加载失败，请点击“刷新日志”重试。";
  }
}

export async function runAction(url, successMessage = "操作已完成") {
  const response = await fetchApi(url, { method: "POST" });
  if (!response.ok) {
    throw new Error(await responseErrorMessage(response, "操作失败"));
  }
  const result = await response.json().catch(() => ({}));
  await fetchDashboard();
  await fetchLog();
  notifyComplete(result?.markdown_path ? `${successMessage}，可点击「下载报告」查看` : successMessage);
  return result;
}

export function runStartToastMessage(data, fallback) {
  const body = data && typeof data === "object" ? data : {};
  if ((body.started === false || body.running === false) && body.message) {
    return String(body.message);
  }
  let message = fallback;
  const skippedCount = Number(body.skipped_count || 0);
  if (skippedCount > 0) {
    const skippedText = String(body.skipped_summary || `跳过 ${skippedCount} 个目标`);
    if (!message.includes(skippedText)) message = `${message}（${skippedText}）`;
  }
  return message;
}

export async function runAsyncQuery(url, successMessage, fallbackMessage = "查询启动失败") {
  const response = await fetchApi(url, { method: "POST" });
  if (!response.ok) {
    throw new Error(await responseErrorMessage(response, fallbackMessage));
  }
  const data = await response.json().catch(() => ({}));
  await fetchDashboard();
  await fetchLog();
  notifyComplete(runStartToastMessage(data, successMessage));
  scheduleDashboardPolling(1200);
  return data;
}

export function scheduleDashboardPolling(delayMs = 4000) {
  window.clearTimeout(dashboardState.pollTimer);
  dashboardState.pollTimer = window.setTimeout(pollDashboardLoop, delayMs);
}

function isAirchinaRateLimitCooldownActive() {
  const data = dashboardState.data;
  if (!data) return false;
  const tasksCooling = (Array.isArray(data.tasks) ? data.tasks : []).some((task) => (
    task
    && task.provider === "airchina"
    && task.recovery_mode === "rate_limit_wait"
    && Number(task.retry_after_seconds) > 0
  ));
  const policy = data.airchina_query_policy;
  const policyCooling = Boolean(
    policy
    && policy.paused
    && policy.pause_reason === "rate_limited"
    && Number(policy.retry_after_seconds) > 0,
  );
  return tasksCooling || policyCooling;
}

export async function pollDashboardLoop() {
  if (dashboardState.pollInFlight) return;
  if (typeof document !== "undefined" && document.hidden) {
    scheduleDashboardPolling(10000);
    return;
  }
  const onDashboardTab = typeof workspaceState === "undefined"
    || workspaceState.activeTab === "routes"
    || workspaceState.activeTab === "tasks"
    || workspaceState.activeTab === "insights";
  const runningNow = Boolean(dashboardState.data?.last_run?.running);
  if (!onDashboardTab && !runningNow) {
    scheduleDashboardPolling(15000);
    return;
  }
  dashboardState.pollInFlight = true;
  try {
    await fetchDashboard();
    const running = Boolean(dashboardState.data?.last_run?.running);
    if (running || (typeof workspaceState !== "undefined" && workspaceState.activeTab === "insights")) {
      await fetchLog();
    }
    scheduleDashboardPolling(isAirchinaRateLimitCooldownActive() ? 1000 : (running ? 1500 : 8000));
  } catch (_error) {
    scheduleDashboardPolling(6000);
  } finally {
    dashboardState.pollInFlight = false;
  }
}
