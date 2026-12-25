import { airportInputDisplayText, resolveAirportEntry, enhanceAirportInputs } from "../airport_ui.js";
import { responseErrorMessage, fetchApi } from "./api.js";
import { dashboardState } from "./store.js";
import { notifyComplete, normalizeAirlines, normalizeCode, parseCityList } from "./common.js";
import { providerLabel, routeLabel, fetchDashboard, fetchLog, runAsyncQuery, scheduleDashboardPolling, syncRouteProviderPills, runStartToastMessage } from "./dashboard.js";
import { setWorkspaceTab } from "./workspace.js";
export function isRouteGroupEnabled() {
  return Boolean(document.getElementById("routeGroupEnabled")?.checked);
}

export function routeExpansionCount() {
  if (!isRouteGroupEnabled()) return 1;
  const mode = document.getElementById("expansionModeSelect")?.value || "cartesian";
  const origins = parseCityList(document.getElementById("originOptionsInput").value || document.getElementById("originInput").value);
  const destinations = parseCityList(document.getElementById("destinationOptionsInput").value || document.getElementById("destinationInput").value);
  if (mode === "paired") {
    return Math.max(1, origins.length, destinations.length);
  }
  return Math.max(1, origins.length) * Math.max(1, destinations.length);
}

export function routeExpansionIssue() {
  if (!isRouteGroupEnabled()) return "";
  if (document.getElementById("expansionModeSelect").value !== "paired") {
    return "";
  }
  const origins = parseCityList(document.getElementById("originOptionsInput").value || document.getElementById("originInput").value);
  const destinations = parseCityList(document.getElementById("destinationOptionsInput").value || document.getElementById("destinationInput").value);
  return (origins.length > 1 && destinations.length > 1 && origins.length !== destinations.length)
    ? "，按顺序配对要求多个出发地与多个目的地的数量一致"
    : "";
}

export function renderRouteExpansionPreview() {
  const panel = document.getElementById("routeGroupPanel");
  const preview = document.getElementById("routeExpansionPreview");
  if (!panel || !preview) return;
  panel.hidden = !isRouteGroupEnabled();
  if (!isRouteGroupEnabled()) {
    preview.textContent = "";
    return;
  }
  const count = routeExpansionCount();
  const issue = routeExpansionIssue();
  preview.textContent = "";
  preview.classList?.toggle?.("is-mismatch", Boolean(issue));
  const strong = document.createElement("strong");
  const detail = document.createElement("span");
  if (issue) {
    strong.className = "route-preview-warning";
    strong.textContent = "配对数量不一致：";
    detail.textContent = `${issue.replace(/^，/, "")}；可改用「全部组合」或减少多的一方。`;
  } else {
    strong.textContent = `预计创建 ${count} 条航线`;
    detail.textContent = "，保存后作为同组展示（多个地点用 / 或逗号分隔）";
  }
  preview.append(strong, detail);
}

export function collectSegmentRows() {
  return Array.from(document.querySelectorAll(".segment-row"))
    .map((row) => ({
      origin: normalizeCode(row.querySelector(".segment-origin").value),
      destination: normalizeCode(row.querySelector(".segment-destination").value),
      departure_date: row.querySelector(".segment-date").value,
    }))
    .filter((segment) => segment.origin || segment.destination || segment.departure_date);
}

export function addSegmentRow(segment = {}) {
  const template = document.getElementById("segmentRowTemplate");
  const row = template.content.firstElementChild.cloneNode(true);
  row.querySelector(".segment-origin").value = segment.origin || "";
  row.querySelector(".segment-destination").value = segment.destination || "";
  row.querySelector(".segment-date").value = segment.departure_date || "";
  document.getElementById("segmentRows").appendChild(row);
  enhanceAirportInputs(row);
  renumberSegments();
}

export function renderSegmentRows(segments = []) {
  const rows = segments.length ? segments : [{}, {}];
  document.getElementById("segmentRows").innerHTML = "";
  rows.forEach((segment) => addSegmentRow(segment));
  while (document.querySelectorAll(".segment-row").length < 2) {
    addSegmentRow({});
  }
}

export function renumberSegments() {
  document.querySelectorAll(".segment-row").forEach((row, index) => {
    row.querySelector(".segment-number").textContent = index + 1;
    row.querySelector(".segment-remove").disabled = document.querySelectorAll(".segment-row").length <= 2;
  });
}

export function syncRouteFormRequirements() {
  const isMultiCity = document.getElementById("routeTypeSelect").value === "multi_city";
  const groupEnabled = isRouteGroupEnabled() && !isMultiCity;
  document.getElementById("originInput").required = !isMultiCity && !groupEnabled;
  document.getElementById("destinationInput").required = !isMultiCity && !groupEnabled;
  document.getElementById("departureDateInput").required = !isMultiCity;
  document.getElementById("returnDateInput").required = false;
  document.getElementById("originOptionsInput").required = !isMultiCity && groupEnabled;
  document.getElementById("destinationOptionsInput").required = !isMultiCity && groupEnabled;
}

export function syncRouteFormVisibility() {
  const isMultiCity = document.getElementById("routeTypeSelect").value === "multi_city";
  const groupEnabled = isRouteGroupEnabled() && !isMultiCity;
  document.querySelectorAll("[data-base-location-field]").forEach((field) => {
    field.hidden = isMultiCity || groupEnabled;
    field.querySelectorAll("input").forEach((input) => {
      input.disabled = isMultiCity || groupEnabled;
    });
  });
  const swapBtn = document.getElementById("swapAirportsBtn");
  if (swapBtn) swapBtn.hidden = isMultiCity || groupEnabled;
}

export function formatDateInputValue(date) {
  const year = date.getFullYear();
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
}

export function shiftDateInputValue(value, days) {
  if (!value) return "";
  const [year, month, day] = value.split("-").map(Number);
  const date = new Date(year, month - 1, day);
  if (Number.isNaN(date.getTime())) return "";
  date.setDate(date.getDate() + days);
  return formatDateInputValue(date);
}

export function syncRoundTripDateBounds(changedField = "") {
  const isMultiCity = document.getElementById("routeTypeSelect").value === "multi_city";
  const departure = document.getElementById("departureDateInput");
  const returnDate = document.getElementById("returnDateInput");
  if (isMultiCity) {
    departure.min = "";
    departure.max = "";
    returnDate.min = "";
    returnDate.max = "";
    return;
  }

  const today = formatDateInputValue(new Date());
  const tomorrow = shiftDateInputValue(today, 1);
  departure.min = today;
  returnDate.min = departure.value ? shiftDateInputValue(departure.value, 1) : tomorrow;
  departure.max = returnDate.value ? shiftDateInputValue(returnDate.value, -1) : "";
  returnDate.max = "";

  if (changedField === "departure" && departure.value && returnDate.value) {
    const earliestReturn = shiftDateInputValue(departure.value, 1);
    if (returnDate.value < earliestReturn) {
      returnDate.value = earliestReturn;
    }
  }
  if (changedField === "return" && returnDate.value) {
    if (returnDate.value < tomorrow) {
      returnDate.value = tomorrow;
    }
    const latestDeparture = shiftDateInputValue(returnDate.value, -1);
    if (!departure.value || departure.value > latestDeparture) {
      departure.value = latestDeparture;
    }
  }

  returnDate.min = departure.value ? shiftDateInputValue(departure.value, 1) : tomorrow;
  departure.max = returnDate.value ? shiftDateInputValue(returnDate.value, -1) : "";
}

export function providerDefinitionMap() {
  const map = new Map();
  for (const item of dashboardState.data.provider_registry || []) {
    if (item && item.name) map.set(String(item.name).toLowerCase(), item);
  }
  return map;
}

export const EXPLICIT_AIRPORT_DISALLOWED_CITY_CODES = new Set([
  "BJS", "TYO", "OSA", "SEL", "LON", "PAR", "NYC", "CHI",
  "WAS", "YTO", "YMQ", "ROM", "MIL", "MOW", "SPK", "JKT",
]);

export function selectedRouteAirportCodes() {
  const isMultiCity = document.getElementById("routeTypeSelect")?.value === "multi_city";
  if (isMultiCity) {
    return collectSegmentRows().flatMap((seg) => [seg.origin, seg.destination]).filter(Boolean);
  }
  if (isRouteGroupEnabled()) {
    return [
      ...parseCityList(document.getElementById("originOptionsInput")?.value || ""),
      ...parseCityList(document.getElementById("destinationOptionsInput")?.value || ""),
    ];
  }
  return [
    normalizeCode(document.getElementById("originInput")?.value || ""),
    normalizeCode(document.getElementById("destinationInput")?.value || ""),
  ].filter(Boolean);
}

export function providerIncompatibilityReason(providerName) {
  const def = providerDefinitionMap().get(String(providerName || "").toLowerCase());
  if (!def) return "";
  const routeType = document.getElementById("routeTypeSelect")?.value || "one_way";
  const isMultiCity = routeType === "multi_city";
  const hasReturn = !isMultiCity && Boolean(document.getElementById("returnDateInput")?.value);
  const passengers = Number(document.getElementById("passengersInput")?.value || 1);
  const transferPolicy = document.getElementById("transferPolicySelect")?.value || "any";
  const airlines = normalizeAirlines(document.getElementById("airlinesInput")?.value || "");

  if (isMultiCity && !def.supports_multi_city) return "不支持多程";
  if (hasReturn && !def.supports_round_trip) return "仅支持单程";
  if (passengers > Number(def.max_passengers || 1)) return `最多 ${def.max_passengers || 1} 人`;
  if (transferPolicy !== "any" && !def.supports_transfer_filter) return "不支持中转筛选";
  if (transferPolicy === "transfer_only" && def.supports_transfer_only === false) return "仅支持直飞";
  if (airlines.length > 0 && !def.supports_airline_filter) return "不支持航司筛选";
  if (def.requires_explicit_airport) {
    const cityCodes = selectedRouteAirportCodes().filter((code) => EXPLICIT_AIRPORT_DISALLOWED_CITY_CODES.has(String(code).toUpperCase()));
    if (cityCodes.length) {
      return `需明确机场码（如 PEK/PKX，不支持 ${cityCodes[0]}）`;
    }
  }
  return "";
}

export function syncProviderCapabilities() {
  const container = document.getElementById("providerCheckboxes");
  const hint = document.getElementById("providerCapabilityHint");
  if (!container) return;
  const autoUnchecked = [];
  container.querySelectorAll('input[type="checkbox"]').forEach((checkbox) => {
    const pillEl = checkbox.closest(".provider-pill");
    if (pillEl?.dataset?.disabledProviderPill) return;
    const reason = providerIncompatibilityReason(checkbox.value);
    const pill = checkbox.closest(".provider-pill");
    if (reason) {
      if (checkbox.checked) {
        checkbox.dataset.wasCheckedBeforeDisable = "true";
      }
      autoUnchecked.push(`${providerLabel(checkbox.value)}（${reason}）`);
      checkbox.checked = false;
      checkbox.disabled = true;
      if (pill) {
        pill.classList.add("is-disabled");
        pill.title = `${providerLabel(checkbox.value)}：${reason}`;
        const reasonEl = pill.querySelector(".provider-reason");
        if (reasonEl) {
          reasonEl.textContent = reason;
          reasonEl.hidden = false;
        }
      }
    } else {
      checkbox.disabled = false;
      if (checkbox.dataset.wasCheckedBeforeDisable === "true") {
        checkbox.checked = true;
        delete checkbox.dataset.wasCheckedBeforeDisable;
      }
      if (pill) {
        pill.classList.remove("is-disabled");
        pill.removeAttribute("title");
        const reasonEl = pill.querySelector(".provider-reason");
        if (reasonEl) {
          reasonEl.textContent = "";
          reasonEl.hidden = true;
        }
      }
    }
  });
  if (hint) {
    hint.hidden = autoUnchecked.length === 0;
    hint.textContent = autoUnchecked.length
      ? `不支持当前条件并已停用的平台：${autoUnchecked.join("、")}`
      : "";
  }
  const airchinaHint = document.getElementById("airchinaRouteHint");
  if (airchinaHint) {
    airchinaHint.hidden = !container.querySelector('input[value="airchina"]:checked');
  }
}

export function syncRouteResetButton() {
  const resetBtn = document.getElementById("resetRouteBtn");
  if (!resetBtn) return;
  const editing = Boolean(
    document.getElementById("previousRouteKey")?.value || document.getElementById("previousGroupId")?.value
  );
  const hasInput = ["originInput", "destinationInput", "departureDateInput", "returnDateInput", "airlinesInput", "targetPriceInput"]
    .some((id) => Boolean(document.getElementById(id)?.value?.trim()))
    || Array.from(document.querySelectorAll(".segment-origin, .segment-destination, .segment-date")).some((input) => Boolean(input.value?.trim()));
  resetBtn.hidden = !editing && !hasInput;
}

let activeTripMode = "one_way";

export function currentTripMode() {
  const routeType = document.getElementById("routeTypeSelect")?.value || "one_way";
  if (routeType === "multi_city") return "multi_city";
  const returnValue = document.getElementById("returnDateInput")?.value || "";
  if (returnValue) {
    activeTripMode = "round_trip";
    return "round_trip";
  }
  return activeTripMode === "round_trip" ? "round_trip" : "one_way";
}

export function syncTripModeUI() {
  const mode = currentTripMode();
  const typeSelect = document.getElementById("routeTypeSelect");
  const returnField = document.getElementById("returnDateField");
  const returnInput = document.getElementById("returnDateInput");
  if (returnField) returnField.hidden = mode !== "round_trip";
  if (returnInput) returnInput.required = mode === "round_trip";
  document.querySelectorAll("[data-trip-mode]").forEach((btn) => {
    const active = btn.dataset.tripMode === mode;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-pressed", String(active));
    if (btn.dataset.tripMode === "multi_city") btn.disabled = Boolean(typeSelect?.disabled);
  });
}

export function setTripMode(mode) {
  const typeSelect = document.getElementById("routeTypeSelect");
  if (!typeSelect || typeSelect.disabled) return;
  const returnInput = document.getElementById("returnDateInput");
  if (mode === "multi_city") {
    typeSelect.value = "multi_city";
  } else {
    activeTripMode = mode === "round_trip" ? "round_trip" : "one_way";
    typeSelect.value = "one_way";
    if (mode === "one_way" && returnInput) returnInput.value = "";
  }
  syncRouteTypeMode();
  if (mode === "round_trip" && returnInput) {
    const departure = document.getElementById("departureDateInput");
    if (departure?.value && !returnInput.value) {
      returnInput.value = shiftDateInputValue(departure.value, 3);
      syncRoundTripDateBounds("return");
      syncProviderCapabilities();
    }
  }
}

export function applyQuickDepartureDate(offsetDays) {
  const departure = document.getElementById("departureDateInput");
  if (!departure) return;
  const base = new Date();
  base.setDate(base.getDate() + Number(offsetDays || 1));
  departure.value = formatDateInputValue(base);
  if (currentTripMode() === "round_trip") {
    const returnInput = document.getElementById("returnDateInput");
    if (returnInput) {
      const minReturn = shiftDateInputValue(departure.value, 1);
      if (!returnInput.value || returnInput.value < minReturn) {
        returnInput.value = shiftDateInputValue(departure.value, 3);
      }
    }
  }
  syncRoundTripDateBounds("departure");
  syncRouteResetButton();
  syncProviderCapabilities();
}

export function swapRouteAirports() {
  const origin = document.getElementById("originInput");
  const destination = document.getElementById("destinationInput");
  if (!origin || !destination || origin.disabled || destination.disabled) return;
  const previousOrigin = origin.value;
  origin.value = destination.value;
  destination.value = previousOrigin;
  origin.dispatchEvent(new Event("input", { bubbles: true }));
  destination.dispatchEvent(new Event("input", { bubbles: true }));
  syncAirportInputDisplays();
  syncRouteResetButton();
}

export function syncRouteTypeMode() {
  const isMultiCity = document.getElementById("routeTypeSelect").value === "multi_city";
  const groupFieldset = document.querySelector(".route-group-fieldset");
  if (groupFieldset) {
    groupFieldset.hidden = isMultiCity;
    if (isMultiCity) {
      document.getElementById("routeGroupEnabled").checked = false;
    }
  }
  const moreSummary = document.querySelector("#routeMoreOptions > summary");
  if (moreSummary) {
    moreSummary.textContent = isMultiCity
      ? "更多条件（舱位 / 目标价 / 航司，可选）"
      : "更多条件（舱位 / 目标价 / 航司 / 批量添加，可选）";
  }
  document.getElementById("multiCityBuilder").hidden = !isMultiCity;
  document.querySelectorAll("[data-single-route-field]").forEach((field) => {
    field.hidden = isMultiCity;
    field.querySelectorAll("input").forEach((input) => {
      input.disabled = isMultiCity;
      input.required = !isMultiCity && input.id !== "returnDateInput";
    });
  });
  if (isMultiCity && !document.querySelectorAll(".segment-row").length) {
    renderSegmentRows();
  }
  syncRouteFormVisibility();
  syncRouteFormRequirements();
  syncRouteGroupToggleState();
  syncRoundTripDateBounds();
  syncProviderCapabilities();
  renderRouteExpansionPreview();
  syncRouteResetButton();
  syncTripModeUI();
}

export function syncRouteGroupToggleState() {
  const checkbox = document.getElementById("routeGroupEnabled");
  const hint = document.getElementById("routeGroupLockHint");
  const typeSelect = document.getElementById("routeTypeSelect");
  if (!checkbox) return;
  const isMultiCity = typeSelect?.value === "multi_city";
  const editingGroup = Boolean(document.getElementById("previousGroupId")?.value);
  const editingSingle = Boolean(document.getElementById("previousRouteKey")?.value);
  checkbox.disabled = editingGroup || editingSingle;
  if (isMultiCity) checkbox.checked = false;
  else if (editingGroup) checkbox.checked = true;
  else if (editingSingle) checkbox.checked = false;
  if (typeSelect) typeSelect.disabled = editingGroup;
  if (hint) {
    hint.hidden = !checkbox.disabled;
    hint.textContent = editingGroup
      ? "正在编辑整组，保存后更新组内全部航线；如只需修改一条，请取消编辑后点击组内单条的「编辑」。"
      : "正在编辑单条航线，批量方式已锁定；如需调整分组，请取消编辑后重新添加。";
  }
}

export function updateRouteFormEditingBanner(label = "") {
  const banner = document.getElementById("routeEditBanner");
  const text = document.getElementById("routeEditBannerText");
  const heading = document.getElementById("routeFormHeading");
  const saveBtn = document.getElementById("saveRouteBtn");
  const editing = Boolean(label);
  if (banner) banner.hidden = !editing;
  if (text) text.textContent = editing ? `正在编辑：${label}` : "";
  if (heading) heading.textContent = editing ? "编辑监控航线" : "新增监控航线";
  if (saveBtn) saveBtn.textContent = editing ? "更新航线" : "保存航线";
  const nextSteps = document.getElementById("routeSavedNextSteps");
  if (nextSteps && editing) nextSteps.hidden = true;
}

export function showSavedRouteNextSteps() {
  const nextSteps = document.getElementById("routeSavedNextSteps");
  if (nextSteps) nextSteps.hidden = false;
}

export function syncAirportInputDisplays() {
  document.querySelectorAll("#routeForm input[data-airport-input]").forEach((input) => {
    if (input.dataset.airportEnhanced !== "true") return;
    const entry = resolveAirportEntry(input.value);
    if (entry) input.value = airportInputDisplayText(entry);
    input.dispatchEvent(new Event("airport-refresh-meta"));
  });
}

export function resetRouteForm() {
  activeTripMode = "one_way";
  document.getElementById("routeForm").reset();
  document.getElementById("previousRouteKey").value = "";
  document.getElementById("previousGroupId").value = "";
  const singleGroupInput = document.getElementById("singleMemberGroupId");
  if (singleGroupInput) singleGroupInput.value = "";
  const moreOptions = document.getElementById("routeMoreOptions");
  if (moreOptions) moreOptions.open = false;
  document.getElementById("routeGroupEnabled").checked = false;
  document.getElementById("routeGroupLabelInput").value = "";
  document.getElementById("originOptionsInput").value = "";
  document.getElementById("destinationOptionsInput").value = "";
  const targetInput = document.getElementById("targetPriceInput");
  if (targetInput) targetInput.value = "";
  const targetCurrency = document.getElementById("targetCurrencyInput");
  if (targetCurrency) targetCurrency.value = "CNY";
  markFieldError(null, "");
  updateRouteFormEditingBanner("");
  const nextSteps = document.getElementById("routeSavedNextSteps");
  if (nextSteps) nextSteps.hidden = true;
  renderSegmentRows();
  const cabinSelect = document.getElementById("cabinSelect");
  if (cabinSelect && Array.from(cabinSelect.options).some((opt) => opt.value === "economy")) {
    cabinSelect.value = "economy";
  }
  syncRouteProviderPills([]);
  const availableProviders = Array.from(document.querySelectorAll('#providerCheckboxes input[type="checkbox"]')).map(input => input.value);
  const defaultProvider = availableProviders.includes("ctrip") ? "ctrip" : availableProviders[0];
  for (const checkbox of document.querySelectorAll('#providerCheckboxes input[type="checkbox"]')) {
    delete checkbox.dataset.wasCheckedBeforeDisable;
    checkbox.disabled = false;
    checkbox.checked = checkbox.value === defaultProvider;
  }
  syncRouteTypeMode();
  renderRouteExpansionPreview();
  enhanceAirportInputs(document.getElementById("routeForm"));
  syncAirportInputDisplays();
}

export function fillRouteForm(routeKey) {
  setWorkspaceTab("routes");
  const route = (dashboardState.data.routes || []).find((item) => item.route_key === routeKey);
  if (!route) return;
  const moreOptions = document.getElementById("routeMoreOptions");
  if (moreOptions) moreOptions.open = true;
  document.getElementById("previousRouteKey").value = route.route_key;
  document.getElementById("previousGroupId").value = "";
  const singleGroupInput = document.getElementById("singleMemberGroupId");
  if (singleGroupInput) singleGroupInput.value = route.group_id || "";
  document.getElementById("routeTypeSelect").value = route.route_type || "one_way";
  document.getElementById("originInput").value = route.origin;
  document.getElementById("destinationInput").value = route.destination;
  document.getElementById("departureDateInput").value = route.departure_date;
  document.getElementById("returnDateInput").value = route.return_date || "";
  document.getElementById("cabinSelect").value = route.cabin;
  document.getElementById("transferPolicySelect").value = route.transfer_policy || "any";
  document.getElementById("passengersInput").value = route.passengers;
  const targetInput = document.getElementById("targetPriceInput");
  if (targetInput) targetInput.value = route.target_price != null ? String(route.target_price) : "";
  const targetCurrency = document.getElementById("targetCurrencyInput");
  if (targetCurrency) targetCurrency.value = route.target_currency || "CNY";
  document.getElementById("airlinesInput").value = (route.preferred_airlines || []).join(", ");
  document.getElementById("routeGroupEnabled").checked = false;
  document.getElementById("routeGroupLabelInput").value = route.group_label || "";
  document.getElementById("originOptionsInput").value = route.origin;
  document.getElementById("destinationOptionsInput").value = route.destination;
  renderSegmentRows(route.segments || []);
  syncRouteProviderPills(route.providers || []);
  for (const checkbox of document.querySelectorAll('#providerCheckboxes input[type="checkbox"]')) {
    delete checkbox.dataset.wasCheckedBeforeDisable;
    checkbox.checked = (route.providers || []).includes(checkbox.value);
  }
  syncRouteTypeMode();
  renderRouteExpansionPreview();
  enhanceAirportInputs(document.getElementById("routeForm"));
  syncAirportInputDisplays();
  updateRouteFormEditingBanner(`${routeLabel(route)} (${route.departure_date})${route.group_id ? " · 仅编辑此条，不影响组内其他航线" : ""}`);
  markFieldError(null, "");
  document.getElementById("routeForm")?.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

export function fillRouteGroupForm(groupId) {
  setWorkspaceTab("routes");
  const routes = (dashboardState.data.routes || []).filter((item) => item.group_id === groupId);
  if (!routes.length || routes.some((item) => item.route_type === "multi_city")) return;
  const moreOptions = document.getElementById("routeMoreOptions");
  if (moreOptions) moreOptions.open = true;
  const first = routes[0];
  document.getElementById("previousRouteKey").value = "";
  document.getElementById("previousGroupId").value = groupId;
  const singleGroupInput = document.getElementById("singleMemberGroupId");
  if (singleGroupInput) singleGroupInput.value = "";
  document.getElementById("routeTypeSelect").value = first.route_type || "one_way";
  document.getElementById("departureDateInput").value = first.departure_date || "";
  document.getElementById("returnDateInput").value = first.return_date || "";
  document.getElementById("cabinSelect").value = first.cabin || "economy";
  document.getElementById("transferPolicySelect").value = first.transfer_policy || "any";
  document.getElementById("passengersInput").value = first.passengers || 1;
  const targetInput = document.getElementById("targetPriceInput");
  if (targetInput) targetInput.value = first.target_price != null ? String(first.target_price) : "";
  const targetCurrency = document.getElementById("targetCurrencyInput");
  if (targetCurrency) targetCurrency.value = first.target_currency || "CNY";
  document.getElementById("airlinesInput").value = (first.preferred_airlines || []).join(", ");
  document.getElementById("routeGroupEnabled").checked = true;
  document.getElementById("routeGroupLabelInput").value = first.group_label || "";

  const origins = Array.from(new Set(routes.map((item) => item.origin).filter(Boolean)));
  const destinations = Array.from(new Set(routes.map((item) => item.destination).filter(Boolean)));
  const modeSelect = document.getElementById("expansionModeSelect");
  if (modeSelect) {
    modeSelect.value = (origins.length * destinations.length > routes.length && Math.max(origins.length, destinations.length) === routes.length)
      ? "paired"
      : "cartesian";
  }
  document.getElementById("originInput").value = origins[0] || "";
  document.getElementById("destinationInput").value = destinations[0] || "";
  document.getElementById("originOptionsInput").value = origins.join("/");
  document.getElementById("destinationOptionsInput").value = destinations.join("/");
  renderSegmentRows();

  const groupProviders = new Set(routes.flatMap((item) => item.providers || []));
  syncRouteProviderPills(Array.from(groupProviders));
  for (const checkbox of document.querySelectorAll('#providerCheckboxes input[type="checkbox"]')) {
    delete checkbox.dataset.wasCheckedBeforeDisable;
    checkbox.checked = groupProviders.has(checkbox.value);
  }
  syncRouteTypeMode();
  renderRouteExpansionPreview();
  enhanceAirportInputs(document.getElementById("routeForm"));
  syncAirportInputDisplays();
  updateRouteFormEditingBanner(`航线组「${first.group_label || groupId}」（${routes.length} 条）`);
  markFieldError(null, "");
  document.getElementById("routeForm")?.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

export function markFieldError(input, message) {
  document.querySelectorAll(".field-invalid").forEach((el) => el.classList.remove("field-invalid"));
  const fieldError = document.getElementById("routeFieldError");
  if (fieldError) {
    fieldError.textContent = message || "";
    fieldError.hidden = !message;
  }
  if (input) {
    input.classList.add("field-invalid");
    const moreOptions = input.closest?.("#routeMoreOptions");
    if (moreOptions) moreOptions.open = true;
    const wrap = input.closest(".segment-row") || input.closest("label") || input.closest(".panel");
    if (wrap) wrap.scrollIntoView({ behavior: "smooth", block: "center" });
    window.setTimeout(() => input.focus({ preventScroll: true }), 250);
  } else if (message && fieldError) {
    fieldError.scrollIntoView({ behavior: "smooth", block: "center" });
  }
}

export function validateRouteFormFields() {
  markFieldError(null, "");
  const routeType = document.getElementById("routeTypeSelect").value;
  const isMultiCity = routeType === "multi_city";
  const groupEnabled = isRouteGroupEnabled() && !isMultiCity;
  if (isMultiCity) {
    const rows = Array.from(document.querySelectorAll(".segment-row"));
    for (let i = 0; i < rows.length; i += 1) {
      const row = rows[i];
      const originRaw = row.querySelector(".segment-origin").value.trim();
      const destRaw = row.querySelector(".segment-destination").value.trim();
      const dateVal = row.querySelector(".segment-date").value;
      if (!originRaw) return markFieldError(row.querySelector(".segment-origin"), `请填写第 ${i + 1} 段的出发地（三字码或城市名）`), false;
      if (!destRaw) return markFieldError(row.querySelector(".segment-destination"), `请填写第 ${i + 1} 段的目的地（三字码或城市名）`), false;
      const origin = normalizeCode(originRaw);
      const destination = normalizeCode(destRaw);
      if (!/^[A-Z]{3}$/.test(origin)) return markFieldError(row.querySelector(".segment-origin"), `请填写第 ${i + 1} 段的出发地（三字码或城市名）`), false;
      if (!/^[A-Z]{3}$/.test(destination)) return markFieldError(row.querySelector(".segment-destination"), `请填写第 ${i + 1} 段的目的地（三字码或城市名）`), false;
      if (origin === destination) return markFieldError(row.querySelector(".segment-destination"), `第 ${i + 1} 段的出发地和目的地不能相同`), false;
      if (!dateVal) return markFieldError(row.querySelector(".segment-date"), `请选择第 ${i + 1} 段的出发日期`), false;
    }
    for (let i = 1; i < rows.length; i += 1) {
      const prevDate = rows[i - 1].querySelector(".segment-date").value;
      const curDate = rows[i].querySelector(".segment-date").value;
      if (curDate < prevDate) {
        return markFieldError(rows[i].querySelector(".segment-date"), `第 ${i + 1} 段的出发日期不能早于第 ${i} 段，请按行程顺序排列`), false;
      }
    }
  } else if (groupEnabled) {
    const origins = parseCityList(document.getElementById("originOptionsInput").value);
    const destinations = parseCityList(document.getElementById("destinationOptionsInput").value);
    if (!origins.length) return markFieldError(document.getElementById("originOptionsInput"), "请至少填写一个出发地（多个城市用 / 或逗号分隔）"), false;
    if (!destinations.length) return markFieldError(document.getElementById("destinationOptionsInput"), "请至少填写一个目的地（多个城市用 / 或逗号分隔）"), false;
    if (!document.getElementById("departureDateInput").value) {
      return markFieldError(document.getElementById("departureDateInput"), "请选择出发日期"), false;
    }
  } else {
    const origin = normalizeCode(document.getElementById("originInput").value);
    const destination = normalizeCode(document.getElementById("destinationInput").value);
    if (!/^[A-Z]{3}$/.test(origin)) return markFieldError(document.getElementById("originInput"), "请填写出发地（如 北京 / PEK）"), false;
    if (!/^[A-Z]{3}$/.test(destination)) return markFieldError(document.getElementById("destinationInput"), "请填写目的地（如 上海 / SHA）"), false;
    if (origin === destination) return markFieldError(document.getElementById("destinationInput"), "出发地和目的地不能相同"), false;
    if (!document.getElementById("departureDateInput").value) {
      return markFieldError(document.getElementById("departureDateInput"), "请选择出发日期"), false;
    }
  }
  const returnVal = isMultiCity ? "" : document.getElementById("returnDateInput").value;
  if (returnVal) {
    const depVal = document.getElementById("departureDateInput").value;
    if (!depVal || returnVal <= depVal) {
      return markFieldError(document.getElementById("returnDateInput"), "返程日期必须晚于出发日期"), false;
    }
  }
  if (groupEnabled) {
    const issue = routeExpansionIssue();
    if (issue) {
      return markFieldError(document.getElementById("expansionModeSelect"), issue.replace(/^，/, "")), false;
    }
  }
  const airchinaSelected = Array.from(document.querySelectorAll('#providerCheckboxes input[type="checkbox"]:checked:not(:disabled)'))
    .some((checkbox) => checkbox.value === "airchina");
  if (airchinaSelected && !isMultiCity) {
    const departureVal = document.getElementById("departureDateInput").value;
    const todayText = formatDateInputValue(new Date());
    const maxAirchinaDate = shiftDateInputValue(todayText, 365);
    if (departureVal && departureVal > maxAirchinaDate) {
      return markFieldError(document.getElementById("departureDateInput"), "国航出发日期需在今日起未来 365 天内，请调整出发日期"), false;
    }
    if (departureVal && departureVal < todayText) {
      return markFieldError(document.getElementById("departureDateInput"), "国航出发日期不能早于今天，请选择今天起 365 天内的日期"), false;
    }
  }
  const targetRaw = document.getElementById("targetPriceInput")?.value?.trim();
  if (targetRaw) {
    const targetNum = Number(targetRaw);
    if (!Number.isFinite(targetNum) || targetNum < 1 || targetNum > 1000000) {
      return markFieldError(document.getElementById("targetPriceInput"), "目标价需为 1 ~ 1000000 之间的数字"), false;
    }
  }
  return true;
}

export async function submitRouteForm(event) {
  event.preventDefault();
  if (!validateRouteFormFields()) return;
  const routeType = document.getElementById("routeTypeSelect").value;
  const isMultiCity = routeType === "multi_city";
  const segments = isMultiCity ? collectSegmentRows() : [];
  const firstSegment = segments[0] || {};
  const lastSegment = segments[segments.length - 1] || {};
  const groupEnabled = isRouteGroupEnabled() && !isMultiCity;
  const previousGroupId = document.getElementById("previousGroupId").value;
  const singleMemberGroupId = document.getElementById("singleMemberGroupId")?.value || "";
  const payload = {
    previous_route_key: document.getElementById("previousRouteKey").value,
    previous_group_id: groupEnabled ? previousGroupId : "",
    route_batch: groupEnabled,
    group_id: groupEnabled ? (previousGroupId || null) : (singleMemberGroupId || null),
    group_label: document.getElementById("routeGroupLabelInput").value.trim() || null,
    expansion_mode: document.getElementById("expansionModeSelect").value,
    route_type: routeType,
    origin: isMultiCity ? firstSegment.origin : normalizeCode(document.getElementById("originInput").value),
    destination: isMultiCity ? lastSegment.destination : normalizeCode(document.getElementById("destinationInput").value),
    ...(groupEnabled
      ? {
          origin_options: parseCityList(document.getElementById("originOptionsInput").value || document.getElementById("originInput").value),
          destination_options: parseCityList(document.getElementById("destinationOptionsInput").value || document.getElementById("destinationInput").value),
        }
      : {}),
    departure_date: isMultiCity ? firstSegment.departure_date : document.getElementById("departureDateInput").value,
    return_date: isMultiCity ? lastSegment.departure_date : (document.getElementById("returnDateInput").value || null),
    cabin: document.getElementById("cabinSelect").value,
    transfer_policy: document.getElementById("transferPolicySelect").value,
    passengers: Number(document.getElementById("passengersInput").value || 1),
    target_price: (() => {
      const raw = document.getElementById("targetPriceInput")?.value?.trim();
      return raw ? Number(raw) : null;
    })(),
    target_currency: document.getElementById("targetCurrencyInput")?.value || "CNY",
    preferred_airlines: normalizeAirlines(document.getElementById("airlinesInput").value),
    segments,
    providers: Array.from(document.querySelectorAll('#providerCheckboxes input[type="checkbox"]:checked:not(:disabled)'))
      .map((checkbox) => checkbox.value),
  };
  if (!payload.providers.length) {
    markFieldError(document.getElementById("providerCheckboxes"), "请至少选择一个支持当前条件的查询平台");
    return;
  }

  const saveBtn = document.getElementById("saveRouteBtn");
  const wasEditing = Boolean(payload.previous_route_key || payload.previous_group_id);
  if (saveBtn) saveBtn.disabled = true;
  try {
    const response = await fetchApi("/api/routes", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });

    if (!response.ok) {
      throw new Error(await responseErrorMessage(response, "保存航线失败"));
    }

    resetRouteForm();
    try {
      await fetchDashboard();
    } catch (refreshError) {
      console.warn("route saved but dashboard refresh failed:", refreshError);
    }
    if (!wasEditing && typeof showSavedRouteNextSteps === "function") {
      showSavedRouteNextSteps();
    } else {
      notifyComplete(wasEditing ? "航线修改已保存" : "航线已保存");
    }
  } finally {
    if (saveBtn) saveBtn.disabled = false;
  }
}

export async function deleteRoute(routeKey) {
  const response = await fetchApi(`/api/routes/${encodeURIComponent(routeKey)}`, { method: "DELETE" });
  if (!response.ok) {
    throw new Error(await responseErrorMessage(response, "删除航线失败"));
  }
  const nextSteps = document.getElementById("routeSavedNextSteps");
  if (nextSteps) nextSteps.hidden = true;
  await fetchDashboard();
  notifyComplete("航线已删除");
}

export async function deleteRouteGroup(groupId) {
  const response = await fetchApi(`/api/route-groups/${encodeURIComponent(groupId)}`, { method: "DELETE" });
  if (!response.ok) {
    throw new Error(await responseErrorMessage(response, "删除查询组失败"));
  }
  const nextSteps = document.getElementById("routeSavedNextSteps");
  if (nextSteps) nextSteps.hidden = true;
  await fetchDashboard();
  notifyComplete("航线组已删除");
}

export async function runRouteGroup(groupId, provider = "") {
  const params = provider ? `?provider=${encodeURIComponent(provider)}` : "";
  const response = await fetchApi(`/api/route-groups/${encodeURIComponent(groupId)}/run-once${params}`, { method: "POST" });
  if (!response.ok) {
    throw new Error(await responseErrorMessage(response, "查询整组失败"));
  }
  const data = await response.json().catch(() => ({}));
  await fetchDashboard();
  await fetchLog();
  notifyComplete(runStartToastMessage(data, provider ? `已开始查询${providerLabel(provider)}航线组` : "已开始查询整组"));
  scheduleDashboardPolling(1200);
  return data;
}

export async function toggleAutoQuery(routeKey, enabled) {
  const response = await fetchApi(`/api/routes/${encodeURIComponent(routeKey)}/auto-query`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ enabled }),
  });
  if (!response.ok) {
    throw new Error(await responseErrorMessage(response, "更新自动查询状态失败"));
  }
  await fetchDashboard();
  notifyComplete(enabled ? "已开启自动查询" : "已关闭自动查询");
}

export async function toggleGroupAutoQuery(groupId, enabled) {
  const response = await fetchApi(`/api/route-groups/${encodeURIComponent(groupId)}/auto-query`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ enabled }),
  });
  if (!response.ok) {
    throw new Error(await responseErrorMessage(response, "更新整组自动查询状态失败"));
  }
  await fetchDashboard();
  notifyComplete(enabled ? "已开启整组自动查询" : "已关闭整组自动查询");
}

export async function runSingleRoute(routeKey, provider) {
  const params = provider ? `?provider=${encodeURIComponent(provider)}` : "";
  await runAsyncQuery(
    `/api/routes/${encodeURIComponent(routeKey)}/run-once${params}`,
    "已开始查询此航线",
    "查询此航线失败",
  );
}
