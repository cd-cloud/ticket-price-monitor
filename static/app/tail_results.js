import { airportCodeDisplayText } from "../airport_ui.js";
import { tailState } from "./store.js";
import { cabinLabel, formatCurrencyAmount, escapeHtml } from "./common.js";
import { formatQueryTime, providerLabel } from "./dashboard.js";
import { updateTailResultTools, tailPlaceLabel } from "./tail_form.js";
import { replaceTailMarkup, updateTailBusyControls, compareTailResults } from "./tail_jobs.js";
import { updateWorkspaceTabs } from "./workspace.js";
export function tailQuoteFresh(item) {
  return Boolean(item.expires_at) && Date.parse(item.expires_at) > Date.now();
}

export function tailQuoteVerified(item) {
  return tailQuoteFresh(item) && item.validation?.status === "valid";
}

export function tailFlightGroupKey(item, state = "") {
  const leg = (item.flight_details || [])[0] || {};
  return [state, item.departure_date, item.first_leg_key || item.itinerary_key || item.id,
    item.currency, item.passengers || 1, item.quote_terms?.price_basis || "unknown"].join("|");
}

export function groupTailFlightResults(items, state = "") {
  const groups = new Map();
  for (const item of items || []) {
    const key = tailFlightGroupKey(item, state);
    if (!groups.has(key)) groups.set(key, {leg: (item.flight_details || [])[0] || {}, items: [], key});
    groups.get(key).items.push(item);
  }
  return [...groups.values()].map(group => ({
    ...group,
    optionCount: new Set(group.items.map(tailItineraryKey)).size,
  }));
}

export function buildTailRouteTimeSummaries(items, state = "") {
  return groupTailFlightResults(items, state).map(group => {
    const sorted = [...group.items].sort(compareTailResults);
    const best = sorted[0] || {};
    const providerPrices = [];
    const seenProviders = new Set();
    for (const item of sorted) {
      const provider = item.provider || "unknown";
      if (seenProviders.has(provider) || !Number.isFinite(Number(item.price))) continue;
      seenProviders.add(provider);
      providerPrices.push(item);
    }
    return {group, best, providerPrices, optionCount: group.optionCount, itemCount: group.items.length,
      fresh: tailQuoteFresh(best)};
  }).sort((left, right) => {
    const comparison = compareTailResults(left.best, right.best);
    if (comparison !== 0) return comparison;
    return `${left.best.origin || ""}${left.best.transfer || ""}${left.best.departure_date || ""}`
      .localeCompare(`${right.best.origin || ""}${right.best.transfer || ""}${right.best.departure_date || ""}`);
  });
}

function shortCityLabel(code) {
  return String(tailPlaceLabel(code) || code || "").replace(/\s*\([A-Z0-9_]+\)$/, "");
}

export function renderTailOptionList(items, state = "") {
  const groups = new Map();
  for (const item of items || []) {
    const key = tailItineraryKey(item);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(item);
  }
  const prepared = [...groups.entries()].map(([key, rows]) => {
    rows.sort(compareTailResults);
    const providers = [...new Set(rows.map(item => item.provider || "unknown"))].sort();
    const featured = providers.map(provider => rows.find(item => (item.provider || "unknown") === provider));
    const alternatives = rows.filter(item => !featured.includes(item));
    const best = featured.slice().sort(compareTailResults)[0] || rows[0];
    return {key, rows, first: rows[0], featured, alternatives, best};
  }).sort((left, right) => {
    const comparison = compareTailResults(left.best, right.best);
    if (comparison !== 0) return comparison;
    return String(left.first.destination || "").localeCompare(String(right.first.destination || ""));
  });

  return prepared.map(({key, rows, first, featured, alternatives}) => {
    const details = first.flight_details || [];
    const leg0 = details[0] || {};
    const lastLeg = details.length > 1 ? details[details.length - 1] : null;
    const destination = first.destination || lastLeg?.arrival_airport || lastLeg?.destination || "";
    const rideRoute = `${shortCityLabel(first.origin)} → ${shortCityLabel(first.transfer)}`;
    const valid = (first.validation?.status || first.raw_payload?.validation?.status) === "valid";
    const fresh = tailQuoteFresh(first);
    const firstAirports = `${airportCodeDisplayText(leg0.departure_airport || first.origin)} → ${airportCodeDisplayText(leg0.arrival_airport || first.transfer)}`;
    const lastAirports = lastLeg ? `${airportCodeDisplayText(lastLeg.departure_airport || first.transfer)} → ${airportCodeDisplayText(lastLeg.arrival_airport || destination)}` : "";
    const disclosureKey = escapeHtml(`option-${key}`);
    return `<section class="tail-option-card ${featured.length > 1 ? "has-multiple-providers" : ""}" data-itinerary-key="${escapeHtml(key)}" data-stable-key="${escapeHtml(key)}">
      <div class="tail-option-head">
        <div class="tail-option-title">
          <span class="tail-option-dest-label">买到</span><strong>${escapeHtml(tailPlaceLabel(destination))}</strong>
          <span class="tail-option-ride">只坐 ${escapeHtml(rideRoute)}</span>
          <span class="tail-option-date">${escapeHtml(first.departure_date || "日期未定")}</span>
          <span class="tail-status ${!valid ? "review" : (fresh ? "verified" : "stale")}">${valid ? (fresh ? "航段已核对" : "较早检索") : "航段待核实"}</span>
        </div>
        ${featured.length > 1 ? `<span class="muted tail-option-platform-count">${featured.length} 个平台有报价</span>` : ""}
      </div>
      <div class="tail-option-legs-summary">
        <p><strong>乘坐</strong> ${escapeHtml(leg0.flight_no || "航班待确认")} · ${escapeHtml(leg0.departure_time || "--:--")} → ${escapeHtml(leg0.arrival_time || "--:--")} · ${escapeHtml(firstAirports)}${leg0.cabin ? ` · ${escapeHtml(cabinLabel(leg0.cabin))}` : ""}</p>
        ${lastLeg ? `<p class="muted">购票尾段（不坐） ${escapeHtml(lastLeg.flight_no || "航班待确认")} · ${escapeHtml(lastLeg.departure_time || "--:--")} → ${escapeHtml(lastLeg.arrival_time || "--:--")} · ${escapeHtml(lastAirports)}</p>` : `<p class="muted">完整行程：${escapeHtml(tailFullRouteLabel(first))}</p>`}
      </div>
      ${first.suitability?.airport_change ? '<span class="tail-warning">涉及换机场</span>' : ""}
      <div class="tail-option-quotes">${featured.map((item, index) => renderTailQuoteInline(item, index)).join("")}</div>
      ${alternatives.length ? `<details class="tail-itinerary-more" data-disclosure="option-alt-${escapeHtml(key)}"><summary data-focus-key="option-alt-${escapeHtml(key)}">同行程其他 ${alternatives.length} 条已存报价</summary>${alternatives.map((item, index) => renderTailQuoteInline(item, index + featured.length)).join("")}</details>` : ""}
    </section>`;
  }).join("");
}

export function tailShortTermsLabel(terms, item) {
  terms = terms || {};
  const basis = terms.price_basis === "per_person"
    ? (Number(item.passengers || terms.requested_passengers || 1) > 1 ? `${Number(item.passengers || terms.requested_passengers)}人价` : "单人价")
    : terms.price_basis === "party_total" ? "整单总价" : "";
  const tax = terms.tax_included === true ? "含税" : terms.tax_included === false ? "不含税" : "税费未确认";
  if (basis) return `${basis} · ${tax}`;
  return terms.tax_included === true || terms.tax_included === false ? `${tax} · 人数以页面为准` : "计价口径以页面为准";
}

export function renderTailQuoteInline(item, index) {
  const key = escapeHtml(String(item.id || item.itinerary_key || `${item.destination}-${index}`));
  const reviewUrl = safeTailReviewUrl(item.review_url || item.search_url || item.raw_payload?.search_url || item.raw_payload?.url || "");
  const observedLabel = item.observed_at ? `检索 ${formatQueryTime(item.observed_at)}` : "检索时间未知";
  const terms = tailShortTermsLabel(item.quote_terms, item);
  const isRechecking = Boolean(tailState.results.recheckingIds?.has(String(item.id)));
  const recheckDisabled = isRechecking || Boolean(tailState.results.recheckingIds?.size);
  return `<article class="tail-result-card tail-quote-inline ${isRechecking ? "is-rechecking" : ""}" tabindex="-1" data-provider="${escapeHtml(item.provider || "unknown")}">
    <div class="tail-quote-inline-main">
      <span class="tail-quote-provider">${escapeHtml(providerLabel(item.provider))}</span>
      <strong class="tail-quote-price">${escapeHtml(formatCurrencyAmount(item.currency, item.price))}</strong>
      <small class="muted">${escapeHtml(terms)}</small>
    </div>
    <div class="tail-quote-inline-meta">
      <small>${escapeHtml(observedLabel)}</small>
    </div>
    <div class="tail-review-actions">
      ${item.id ? `<button type="button" class="ghost compact" data-tail-action="recheck" data-result-id="${key}" data-focus-key="recheck-${key}" ${recheckDisabled ? "disabled" : ""}>${isRechecking ? "复核中…" : "重新查此行程"}</button>` : ""}
      ${reviewUrl ? `<a class="ghost compact tail-review-link" href="${escapeHtml(reviewUrl)}" target="_blank" rel="noopener noreferrer">去${escapeHtml(providerLabel(item.provider))}核实</a>` : ""}
    </div>
    ${item.recheck_outcome?.status === "failed" ? "<p class='tail-recheck-note'>最近复核失败，旧价待确认</p>" : ""}
    ${["inconclusive", "not_found"].includes(item.recheck_outcome?.status) ? "<p class='tail-recheck-note'>最近复核无法确认原行程，可重试；不代表已下架</p>" : ""}
    <details class="tail-details" data-disclosure="quote-${key}">
      <summary data-focus-key="quote-details-${key}">行程与报价详情</summary>
      <p>${escapeHtml(tailQuoteTermsLabel(item.quote_terms))}</p>
      ${item.search_metadata?.system_message ? `<p>平台提示：${escapeHtml(item.search_metadata.system_message)}</p>` : ""}
      <div class="tail-leg-list">${renderTailLegList(item)}</div>
    </details>
  </article>`;
}

function renderTailLegList(item) {
  const legs = item.flight_details || [];
  return legs.map((leg, i) => `
    <div class="tail-leg-row"><span class="tail-leg-index">${i + 1}</span><div>
      <strong>${escapeHtml(airportCodeDisplayText(leg.departure_airport || leg.origin))} → ${escapeHtml(airportCodeDisplayText(leg.arrival_airport || leg.destination))}</strong>
      <span>${escapeHtml(leg.departure_date || item.departure_date)} · ${escapeHtml(leg.departure_time || "--:--")} → ${escapeHtml(leg.arrival_time || "--:--")} · ${escapeHtml(leg.flight_no || "航班号待确认")}</span>
      <span>${escapeHtml(cabinLabel(leg.cabin || item.cabin))}${leg.transfer_layover ? ` · 中转停留 ${escapeHtml(leg.transfer_layover)}` : ""}</span></div></div>`).join("");
}

export function tailOverviewPriceLabel(entry) {
  if (!entry.providerPrices.length) return '<span><small>参考低价</small><strong>暂无</strong></span>';
  return entry.providerPrices.map(item => `<span><small>${escapeHtml(providerLabel(item.provider))}</small><strong>${escapeHtml(formatCurrencyAmount(item.currency, item.price))}</strong></span>`).join("");
}

export function renderTailRouteTimeOverview(items, state = "", options = {}) {
  const summaries = buildTailRouteTimeSummaries(items, state);
  if (!summaries.length) return "";
  const title = options.title || (state === "stale" ? "较早检索" : "路线价格总览");
  const note = options.note || (state === "stale"
    ? "以下均为较早检索；展开查看完整行程，价格与库存需重新核实"
    : "按首段航班聚合；点击一组查看完整行程与平台报价");
  return `<section class="tail-state-section tail-route-overview">
    <h3>${title} <span>${summaries.length} 组</span><small>${note}</small></h3>
    ${summaries.map(entry => renderTailRouteTimeItem(entry, state, options)).join("")}</section>`;
}

export function renderTailRouteTimeItem(entry, state = "", options = {}) {
  const group = entry.group;
  const leg = group.leg;
  const first = group.items[0] || {};
  const key = escapeHtml(`overview-${group.key}`);
  const open = options.openItems ? " open" : "";
  const route = `${tailPlaceLabel(first.origin)} → ${tailPlaceLabel(first.transfer)}`;
  const date = first.departure_date || "未标日期";
  const flight = `${leg.flight_no || "航班号待确认"} ${leg.departure_time || "--:--"} → ${leg.arrival_time || "--:--"}`;
  const airports = `${airportCodeDisplayText(leg.departure_airport || leg.origin)} → ${airportCodeDisplayText(leg.arrival_airport || leg.destination)}`;
  const destinations = [...new Set(group.items.map(item => tailPlaceLabel(item.destination)).filter(Boolean))];
  const destPreview = destinations.length
    ? `尾段：${destinations.slice(0, 4).join(" / ")}${destinations.length > 4 ? ` 等 ${destinations.length} 城` : ""}`
    : "";
  const freshness = entry.fresh ? "近期检索" : "较早检索";
  const observed = entry.best.observed_at ? ` · ${formatQueryTime(entry.best.observed_at)}` : "";
  return `<details class="tail-overview-item" data-disclosure="${key}"${open}>
    <summary data-focus-key="${key}">
      <span class="tail-overview-route"><strong>${escapeHtml(route)}</strong><small>${escapeHtml(date)}</small></span>
      <span class="tail-overview-flight"><strong>${escapeHtml(flight)}</strong><small>${escapeHtml(airports)}</small></span>
      <span class="tail-overview-meta"><strong>${entry.optionCount} 条路线 · ${entry.itemCount} 条报价</strong><small>${escapeHtml(destPreview)}${destPreview ? " · " : ""}${freshness}${escapeHtml(observed)}</small></span>
      <span class="tail-overview-prices">${tailOverviewPriceLabel(entry)}</span>
    </summary>
    <div class="tail-overview-details">${renderTailFlightGroups(group.items, state, {visibleOptions: 3})}</div>
  </details>`;
}

export function renderTailStaleResults(items) {
  if (!items.length) return "";
  const content = groupTailResultsByRoute(items).map(group => renderTailRouteGroup({...group, state: "stale"})).join("");
  const open = document.getElementById("tailTrustInput")?.value === "stale" ? " open" : "";
  return `<details class="tail-state-section tail-stale-group" data-disclosure="stale-results"${open}>
    <summary data-focus-key="stale-results">较早检索 <span>${items.length}</span><small>点击展开</small></summary>${content}</details>`;
}

export function resetTailResultDisclosure() {
  tailState.results.disclosureState.clear();
}

function tailLatestOnlyKey(item) {
  return `${item.provider}|${item.itinerary_key || [item.provider, item.origin, item.transfer, item.destination,
    item.departure_date, item.cabin, item.passengers || 1, JSON.stringify(item.flight_details || [])].join("|")}`;
}

export function prepareTailResults(results) {
  let prepared = [...(results || [])];
  if (document.getElementById("tailLatestOnlyInput")?.checked) {
    const latest = new Map();
    for (const item of prepared) {
      const key = tailLatestOnlyKey(item);
      const current = latest.get(key);
      if (!current || Date.parse(item.observed_at) > Date.parse(current.observed_at)
          || (item.observed_at === current.observed_at && Number(item.id) > Number(current.id))) latest.set(key, item);
    }
    prepared = [...latest.values()];
  }
  const date = document.getElementById("tailDateFilter")?.value || "";
  const max = Number(document.getElementById("tailMaxPriceInput")?.value || 0);
  const trust = document.getElementById("tailTrustInput")?.value || "all";
  const provider = document.getElementById("tailResultProviderFilter")?.value || "";
  return prepared.filter(item => (!date || item.departure_date === date)
    && (!provider || item.provider === provider)
    && (!max || Number(item.price) <= max)
    && (trust === "all" || (trust === "verified" ? tailQuoteVerified(item)
      : trust === "stale" ? !tailQuoteFresh(item) : tailQuoteFresh(item) && !tailQuoteVerified(item))))
    .sort(compareTailResults);
}

export function syncTailWorkspaceChrome() {
  const isHistory = tailState.results.view === "history";
  const pristineEmpty = !isHistory && !tailState.job.selectedId && !tailState.results.items.length;
  const setHidden = (id, hidden) => {
    const el = document.getElementById(id);
    if (el) el.hidden = hidden;
  };
  setHidden("tailJobSwitcher", isHistory || pristineEmpty);
  setHidden("tailTaskContextDetails", isHistory || pristineEmpty);
  setHidden("tailResultIdentity", isHistory || pristineEmpty);
  setHidden("tailResultTools", pristineEmpty);
  setHidden("tailSafetyNote", pristineEmpty);
  setHidden("tailRefreshBtn", pristineEmpty);
}

export function renderTailResults(results) {
  const container = document.getElementById("tailResults");
  if (!container) return;
  const panel = document.getElementById("tailDiscoveryPanel");
  if (panel) panel.dataset.hasResults = String(tailState.results.items.length > 0);
  syncTailWorkspaceChrome();
  updateTailResultTools();
  const visible = prepareTailResults(results);
  renderTailSummary(visible, results);
  if (!visible.length) {
    let title = "", message = "", action = "", loadingSkeleton = false;
    if (results.length) {
      title = "已有报价，但被列表筛选隐藏了";
      message = "调整上方平台、日期、价格或报价状态筛选即可，不需要重新搜索。";
      action = '<button type="button" class="ghost compact" data-tail-action="clear-filters">清除列表筛选</button>';
    } else if (tailState.results.view === "current" && !tailState.job.selectedId) {
      title = "先选择我要乘坐的行程";
      message = "";
    } else if (!tailState.results.loaded) {
      loadingSkeleton = true;
    } else if (tailState.results.view === "current" && tailState.job.activeId === tailState.job.selectedId) {
      title = "正在查找，已完成的报价会逐步出现";
      message = tailState.connection.unknown ? "连接中断不代表任务已停止，正在重连。" : "你可以先查看任务进度，不必反复点击搜索。";
    } else if (tailState.results.view === "current" && Number(tailState.job.selected?.progress?.saved || 0) > 0) {
      const saved = Number(tailState.job.selected.progress.saved);
      title = `本次任务已保存 ${saved} 条报价`;
      message = "旧版任务未建立按任务检索索引。为避免混入其他任务的报价，请到「历史方案」按路线查看。";
      action = `<button type="button" class="primary compact" data-tail-action="goto-history">去「历史方案」查看 ${saved} 条报价</button>`;
    } else {
      title = tailState.results.view === "history" ? "还没有已保存的历史方案" : "本次尚未确认符合条件的报价";
      message = tailState.results.view === "history" ? "开始一次搜索后，保存的结果会出现在这里。"
        : "不代表没有航班。可查看上方任务原因，再决定重试或调整条件。";
      action = '<button type="button" class="ghost compact" data-tail-action="edit">查看查询条件</button>';
    }
    if (loadingSkeleton) {
      const skCard = `<div class="tail-skeleton-card"><div class="tail-sk-head"><span class="sk-bar w-xs"></span><span class="sk-bar w-sm"></span><span class="sk-bar w-md"></span><span class="sk-pill-sm"></span></div><div class="tail-sk-legs"><span class="sk-bar w-lg"></span><span class="sk-bar w-md"></span></div><div class="tail-sk-quote"><span class="sk-price"></span><span class="sk-btn"></span></div><div class="tail-sk-foot"><span class="sk-bar w-xs"></span></div></div>`;
      replaceTailMarkup(container, `<div class="tail-skeleton-list" aria-busy="true" aria-hidden="true">${skCard}${skCard}</div>`);
    } else {
      replaceTailMarkup(container, `<div class="tail-empty-state"><strong>${title}</strong>${message ? `<span>${message}</span>` : ""}${action}</div>`);
    }
  } else {
    const trust = document.getElementById("tailTrustInput")?.value || "all";
    if (trust === "stale") {
      const content = renderTailOptionList(visible, "stale");
      replaceTailMarkup(container, `<details class="tail-state-section tail-stale-group" data-disclosure="stale-results" open>
        <summary data-focus-key="stale-results">较早检索 <span>${visible.length} 条</span><small>点击收起</small></summary><div class="tail-stale-body">${content}</div></details>`);
      const staleGroup = container.querySelector?.(".tail-stale-group");
      if (staleGroup) staleGroup.open = true;
      tailState.results.disclosureState.set("stale-results", true);
    } else {
      const freshItems = visible.filter(tailQuoteFresh);
      const staleItems = visible.filter(item => !tailQuoteFresh(item));
      let markup = "";
      if (freshItems.length) {
        const destCount = new Set(freshItems.map(item => item.destination).filter(Boolean)).size;
        const dedupCount = document.getElementById("tailLatestOnlyInput")?.checked
          ? Math.max(0, results.length - new Set(results.map(tailLatestOnlyKey)).size)
          : 0;
        const filterHidden = Math.max(0, results.length - dedupCount - visible.length);
        markup += `<section class="tail-state-section tail-option-list">
          <h3 class="tail-list-heading">可选方案 <span>${destCount} 个尾段城市 · ${freshItems.length} 条平台报价${filterHidden ? ` · 筛选隐藏 ${filterHidden} 条` : ""}</span></h3>
          ${tailState.results.view === "history" ? renderTailHistoryRouteGroups(freshItems) : renderTailOptionList(freshItems)}
        </section>`;
      }
      if (staleItems.length) {
        const open = !freshItems.length || document.getElementById("tailTrustInput")?.value === "stale" ? " open" : "";
        markup += `<details class="tail-state-section tail-stale-group" data-disclosure="stale-results"${open}>
          <summary data-focus-key="stale-results">较早检索的报价 <span>${staleItems.length} 条</span><small>检索时间较早，点击展开查看或重新查此行程</small></summary>
          <div class="tail-stale-body">${tailState.results.view === "history" ? renderTailHistoryRouteGroups(staleItems) : renderTailOptionList(staleItems, "stale")}</div>
        </details>`;
      }
      replaceTailMarkup(container, markup);
    }
  }
  if (typeof updateTailBusyControls === "function") updateTailBusyControls();
  updateWorkspaceTabs();
}

export function renderTailHistoryRouteGroups(items) {
  return groupTailResultsByRoute(items).flatMap(group => group.dateGroups.map(dateGroup => {
    const routeLabel = `${tailPlaceLabel(group.origin)} → ${tailPlaceLabel(group.transfer)}`;
    return `<section class="tail-history-route-block">
      <h4 class="tail-history-route-title">${escapeHtml(routeLabel)} <small>${escapeHtml(dateGroup.date)}</small></h4>
      ${renderTailOptionList(dateGroup.items)}
    </section>`;
  })).join("");
}

export function groupTailResultsByRoute(results) {
  const routeGroups = new Map();
  for (const item of results || []) {
    const routeKey = [item.origin || "", item.transfer || ""].join("|");
    if (!routeGroups.has(routeKey)) {
      routeGroups.set(routeKey, { origin: item.origin, transfer: item.transfer, results: [] });
    }
    routeGroups.get(routeKey).results.push(item);
  }
  return Array.from(routeGroups.values()).map((group) => {
    const byDate = new Map();
    for (const item of group.results) {
      const date = item.departure_date || "未标日期";
      if (!byDate.has(date)) byDate.set(date, []);
      byDate.get(date).push(item);
    }
    const dateGroups = Array.from(byDate.entries())
      .map(([date, items]) => ({
        date,
        items: items.sort(compareTailResults),
      }))
      .sort((left, right) => String(left.date).localeCompare(String(right.date)));
    const best = [...group.results].sort(compareTailResults)[0] || null;
    return { ...group, dateGroups, best };
  }).sort((left, right) => {
    const comparison = compareTailResults(left.best, right.best);
    if (comparison !== 0) return comparison;
    return `${left.origin || ""}${left.transfer || ""}`.localeCompare(`${right.origin || ""}${right.transfer || ""}`);
  });
}

export function safeTailReviewUrl(value) {
  try { const url = new URL(value); return ["https:", "http:"].includes(url.protocol) ? url.href : ""; }
  catch { return ""; }
}

export function tailQuoteTermsLabel(terms) {
  terms = terms || {};
  const basis = {per_person: "每人", party_total: "全体乘客总价"}[terms.price_basis] || "每人/总价未确认";
  const tax = terms.tax_included === true ? "含税" : terms.tax_included === false ? "不含税" : "税费未确认";
  return `${basis} · ${tax} · 请求 ${terms.requested_passengers || 1} 人 · ${terms.inventory_verified ? "人数库存已校验" : "人数库存未核实"}`;
}

export function tailFullRouteLabel(item) {
  const details = item.flight_details || [];
  const stops = [];
  for (const leg of details) {
    const from = leg.departure_airport || leg.origin || "待核实";
    const to = leg.arrival_airport || leg.destination || "待核实";
    if (stops[stops.length - 1] !== from) stops.push(from);
    stops.push(to);
  }
  return details.length > 1 ? stops.map(tailPlaceLabel).join(" → ")
    : `${tailPlaceLabel(item.origin)} → ${tailPlaceLabel(item.transfer)} → ${tailPlaceLabel(item.destination)}`;
}

export function tailItineraryKey(item) {
  const legs = item.flight_details || [];
  const confirmed = legs.length > 1 && legs.every(leg => leg.flight_no
    && (leg.departure_airport || leg.origin) && (leg.arrival_airport || leg.destination));
  const identity = confirmed ? legs.map(leg => [
    String(leg.flight_no).toUpperCase(),
    String(leg.departure_airport || leg.origin).toUpperCase(),
    String(leg.arrival_airport || leg.destination).toUpperCase(),
    leg.departure_date || item.departure_date || "", leg.departure_time || "",
    leg.arrival_time || "", leg.cabin || item.cabin || "",
  ].join(":")).join("|") : item.itinerary_key || item.id || `${item.provider}|${item.destination}|${JSON.stringify(legs)}`;
  return [identity, item.currency, item.passengers || 1, item.quote_terms?.price_basis || "unknown"].join("|");
}

export function renderTailItineraryGroups(items) {
  const groups = new Map();
  for (const item of items) {
    const key = tailItineraryKey(item);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(item);
  }
  return [...groups.entries()].map(([groupKey, rows]) => {
    rows.sort(compareTailResults);
    const first = rows[0];
    const details = first.flight_details || [];
    const valid = (first.validation?.status || first.raw_payload?.validation?.status) === "valid";
    const providers = [...new Set(rows.map(item => item.provider))].sort();
    const featured = providers.map(provider => rows.find(item => item.provider === provider));
    const alternatives = rows.filter(item => !featured.includes(item));
    const otherProvider = first.provider === "ctrip" ? "feizhu" : "ctrip";
    const dual = tailState.job.selected?.payload?.provider === "both" || providers.length > 1;
    const key = escapeHtml(groupKey);
    return `<section class="tail-itinerary-option ${providers.length > 1 ? "has-multiple-providers" : ""}" data-itinerary-key="${key}">
      <div class="tail-itinerary-heading"><div><small>${valid && details.length > 1 ? "完整购票行程" : "候选购票行程 · 待核实"}</small>
        <strong>${escapeHtml(tailFullRouteLabel(first))}</strong></div>
        <span>${providers.length > 1 ? "同行程平台独立报价" : escapeHtml(providerLabel(first.provider))}</span></div>
      ${dual && providers.length === 1 ? `<p class="tail-missing-provider">${escapeHtml(providerLabel(otherProvider))}暂无同行程报价</p>` : ""}
      <div class="tail-itinerary-quotes">${featured.map((item, index) => renderTailResultCard(item, index + 1, false)).join("")}</div>
      ${alternatives.length ? `<details class="tail-itinerary-more" data-disclosure="itinerary-${key}"><summary data-focus-key="itinerary-${key}">同行程其他 ${alternatives.length} 条已存报价</summary>
        ${alternatives.map((item, index) => renderTailResultCard(item, index + featured.length + 1, false)).join("")}</details>` : ""}
    </section>`;
  });
}

export function renderTailFlightGroups(items, state = "", display = {}) {
  const visibleLimit = Number.isFinite(display.visibleOptions)
    ? Math.max(0, Math.floor(display.visibleOptions)) : Infinity;
  return groupTailFlightResults(items, state).map(group => {
    group.items.sort(compareTailResults);
    const leg = group.leg;
    const itineraryOptions = renderTailItineraryGroups(group.items);
    const visibleOptions = Math.min(itineraryOptions.length, visibleLimit);
    const key = escapeHtml(group.key);
    return `<section class="tail-flight-group" data-stable-key="${key}">
      <div class="tail-flight-heading">
        <div><p class="tail-first-leg-label">我要乘坐 · ${escapeHtml(tailPlaceLabel(group.items[0].origin))} → ${escapeHtml(tailPlaceLabel(group.items[0].transfer))}</p>
        <h4>${escapeHtml(leg.flight_no || "航班号待确认")} <span>${escapeHtml(leg.departure_time || "--:--")} → ${escapeHtml(leg.arrival_time || "--:--")}</span></h4>
        <p class="muted">${escapeHtml(airportCodeDisplayText(leg.departure_airport || leg.origin))} → ${escapeHtml(airportCodeDisplayText(leg.arrival_airport || leg.destination))}</p></div>
        <div class="tail-flight-best"><small>${itineraryOptions.length} 条购票路线 · ${group.items.length} 条平台报价</small><span>按完整行程比较</span></div>
      </div>
      ${itineraryOptions.slice(0, visibleOptions).join("")}
      ${itineraryOptions.length > visibleOptions ? `<details class="tail-alternatives" data-disclosure="alternatives-${key}"><summary data-focus-key="alternatives-${key}">比较其他 ${itineraryOptions.length - visibleOptions} 条购票路线</summary>
      ${itineraryOptions.slice(visibleOptions).join("")}</details>` : ""}
    </section>`;
  }).join("");
}

export function renderTailResultCard(item, index, showRoute = true) {
  const key = escapeHtml(String(item.id || item.itinerary_key || `${item.destination}-${index}`));
  const reviewUrl = safeTailReviewUrl(item.review_url || item.search_url || item.raw_payload?.search_url || item.raw_payload?.url || "");
  const valid = (item.validation?.status || item.raw_payload?.validation?.status) === "valid";
  const fresh = tailQuoteFresh(item);
  const scope = item.filter_scope === "first_leg" ? "舱位／航司仅约束我要乘坐的航段"
    : item.filter_scope === "all_legs" ? "舱位／航司约束完整购票行程" : "";
  const legs = (item.flight_details || []).map((leg, i) => `
    <div class="tail-leg-row"><span class="tail-leg-index">${i+1}</span><div>
      <strong>${escapeHtml(airportCodeDisplayText(leg.departure_airport || leg.origin))} → ${escapeHtml(airportCodeDisplayText(leg.arrival_airport || leg.destination))}</strong>
      <span>${escapeHtml(leg.departure_date || item.departure_date)} · ${escapeHtml(leg.departure_time || "--:--")} → ${escapeHtml(leg.arrival_time || "--:--")} · ${escapeHtml(leg.flight_no || "航班号待确认")}</span>
      <span>${escapeHtml(cabinLabel(leg.cabin || item.cabin))}${leg.transfer_layover ? ` · 中转停留 ${escapeHtml(leg.transfer_layover)}` : ""}</span></div></div>`).join("");
  const details = item.flight_details || [];
  const status = valid ? "航段已核对 · 价格未复核" : "航段或报价待核实";
  const observedLabel = item.observed_at ? `检索 ${formatQueryTime(item.observed_at)}` : "检索时间未知";
  const passengers = item.quote_terms?.requested_passengers || item.passengers;
  const terms = `${{per_person:"每人", party_total:"全体乘客总价"}[item.quote_terms?.price_basis] || "每人/总价未确认"} · ${item.quote_terms?.tax_included === true ? "含税" : item.quote_terms?.tax_included === false ? "不含税" : "税费未确认"} · ${passengers ? `${passengers} 人` : "人数未知"}`;
  return `<article class="tail-result-card" data-provider="${escapeHtml(item.provider || "unknown")}">
    <div class="tail-result-summary">
      <div class="tail-result-main">${showRoute
        ? `<small>${valid && details.length > 1 ? "实际购票行程" : "候选购票行程 · 待核实"} · ${escapeHtml(providerLabel(item.provider))}</small><strong>${escapeHtml(tailFullRouteLabel(item))}</strong><span class="muted">${escapeHtml(cabinLabel(item.cabin))}</span>`
        : `<small>${escapeHtml(providerLabel(item.provider))} · ${escapeHtml(cabinLabel(item.cabin))}</small>`}
        ${item.suitability?.airport_change ? '<span class="tail-warning">涉及换机场</span>' : ""}</div>
      <div class="tail-price"><strong>${escapeHtml(formatCurrencyAmount(item.currency, item.price))}</strong>
        <small>${escapeHtml(terms)}${item.provider === "feizhu" ? " · 总价未核实" : ""}</small>
      </div>
    </div>
    <div class="tail-result-decision">
      <div class="tail-quote-state"><span class="tail-status ${valid && fresh ? "verified" : "review"}">${status}</span>
        <small>${escapeHtml(observedLabel)}</small>
      </div>
      <div class="tail-review-actions">
        ${item.id ? `<button type="button" class="ghost compact" data-tail-action="recheck" data-result-id="${key}" data-focus-key="recheck-${key}">重新查此行程</button>` : ""}
        ${reviewUrl ? `<a class="ghost compact tail-review-link" href="${escapeHtml(reviewUrl)}" target="_blank" rel="noopener noreferrer">去${escapeHtml(providerLabel(item.provider))}核实</a>` : ""}
      </div>
    </div>
    ${item.recheck_outcome?.status === "failed" ? "<p class='tail-recheck-note'>最近复核失败，旧价待确认</p>" : ""}
    ${["inconclusive", "not_found"].includes(item.recheck_outcome?.status) ? "<p class='tail-recheck-note'>最近复核无法确认原行程，可重试；不代表已下架</p>" : ""}
    <p class="tail-card-caveat">出票、行李与票规需复核</p>
    <details class="tail-details" data-disclosure="quote-${key}">
      <summary data-focus-key="quote-details-${key}">完整行程与待核实事项</summary>
      <p>${escapeHtml(tailPlaceLabel(item.origin))} → ${escapeHtml(tailPlaceLabel(item.transfer))} → ${escapeHtml(tailPlaceLabel(item.destination))} · ${escapeHtml(scope)}</p>
      ${item.search_metadata?.system_message ? `<p>平台提示：${escapeHtml(item.search_metadata.system_message)}</p>` : ""}
      ${item.provider === "feizhu" ? `<p>平台 ${escapeHtml(item.quote_terms?.source_price_field || "ticketPrice")} · 整段总价未核实。CLI 返回结果不保证完整；未返回不代表无航线。</p>` : ""}
      <p>${escapeHtml(tailQuoteTermsLabel(item.quote_terms))}</p>
      <p>行李：未核实；票规：未核实；后续行程影响：未核实。搜索结果不代表可出票。</p>
      <div class="tail-leg-list">${legs || "暂无可确认的航段明细"}</div>
    </details>
  </article>`;
}

export function tailResultConfidence(item) {
  const validationStatus = item.validation?.status || item.raw_payload?.validation?.status || "";
  if (validationStatus === "invalid") return { level: "low", label: "硬校验失败" };
  if (validationStatus === "needs_review") return { level: "low", label: "需复核" };
  const score = tailResultConfidenceScore(item);
  if (score >= 80) return { level: "high", label: "高可信" };
  if (score >= 55) return { level: "medium", label: "中可信" };
  return { level: "low", label: "需复核" };
}

export function tailResultConfidenceScore(item) {
  let score = 35;
  const details = item.flight_details || [];
  const source = item.detail_source || item.raw_payload?.detail_source || "";
  const quality = item.detail_quality || item.raw_payload?.detail_quality || "";
  if (source === "network_exact") score += 35;
  if (source === "dom_transit_card") score += 25;
  if (source === "text_fallback") score += 10;
  if (quality === "complete") score += 20;
  if (details.length >= 2) score += 15;
  if (details.some((leg) => leg.flight_no)) score += 8;
  if (details.some((leg) => String(leg.tail_transfer || "").toUpperCase() === String(item.transfer || "").toUpperCase())) score += 8;
  if (item.date_evidence?.matched_source) score += 5;
  if ((item.validation?.status || item.raw_payload?.validation?.status) === "valid") score += 12;
  if ((item.validation?.status || item.raw_payload?.validation?.status) === "needs_review") score -= 20;
  return Math.max(0, Math.min(score, 100));
}

export function renderTailRouteGroup(group) {
  return `<section class="tail-route-group">
    <div class="tail-route-group-head"><strong>${escapeHtml(tailPlaceLabel(group.origin))} → ${escapeHtml(tailPlaceLabel(group.transfer))}</strong>
    <span>${group.results.length} 条组合报价</span></div>
    ${group.dateGroups.map(date => `<div class="tail-date-group"><h4>${escapeHtml(date.date)}</h4>
      ${renderTailFlightGroups(date.items, group.state || "")}</div>`).join("")}
  </section>`;
}

export function renderTailSummary(visibleResults, allResults) {
  const summary = document.getElementById("tailSummary");
  if (!summary) return;
  const dateFilter = document.getElementById("tailDateFilter")?.value || "";
  const maxPrice = Number(document.getElementById("tailMaxPriceInput")?.value || 0);
  summary.hidden = !visibleResults.length || (!dateFilter && !maxPrice);
  if (!visibleResults.length) {
    const legacySaved = tailState.results.view === "current" ? Number(tailState.job.selected?.progress?.saved || 0) : 0;
    summary.textContent = allResults.length ? "当前筛选下暂无结果"
      : !tailState.results.loaded ? "正在读取已保存结果"
        : tailState.results.view === "history" ? "暂无已保存的历史方案"
          : !tailState.job.selectedId ? "尚未开始查询"
            : tailState.job.activeId === tailState.job.selectedId ? "查询进行中，尚未保存符合条件的报价"
              : legacySaved > 0 ? `已保存 ${legacySaved} 条报价 · 请在「历史方案」查看`
                : "本次暂未保存符合条件的报价";
    return;
  }
  const groups = groupTailResultsByRoute(visibleResults);
  const destinations = new Set(visibleResults.map((item) => item.destination));
  const filters = [
    dateFilter ? `日期 ${dateFilter}` : "",
    maxPrice > 0 ? `价格≤¥${maxPrice.toFixed(0)}` : "",
  ].filter(Boolean).join(" · ");
  summary.textContent = `${filters ? `${filters} · ` : ""}${groups.length} 条主航线，${visibleResults.length} 条结果 / ${destinations.size} 个目的地`;
}
