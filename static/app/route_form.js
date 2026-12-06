function isRouteGroupEnabled() {
  return Boolean(document.getElementById("routeGroupEnabled")?.checked);
}

function routeExpansionCount() {
  if (!isRouteGroupEnabled()) return 1;
  const routeType = document.getElementById("routeTypeSelect").value;
  const mode = document.getElementById("expansionModeSelect")?.value || "cartesian";
  if (routeType === "multi_city") {
    const counts = collectSegmentRows().map((segment) => {
      const origins = segment.origin_options?.length ? segment.origin_options : [segment.origin].filter(Boolean);
      const destinations = segment.destination_options?.length ? segment.destination_options : [segment.destination].filter(Boolean);
      return Math.max(1, origins.length) * Math.max(1, destinations.length);
    }).filter((count) => count > 0);
    if (!counts.length) return 1;
    if (mode === "paired") {
      return Math.max(...counts, 1);
    }
    return counts.reduce((total, count) => total * count, 1);
  }
  const origins = parseCityList(document.getElementById("originOptionsInput").value || document.getElementById("originInput").value);
  const destinations = parseCityList(document.getElementById("destinationOptionsInput").value || document.getElementById("destinationInput").value);
  if (mode === "paired") {
    return Math.max(1, origins.length, destinations.length);
  }
  return Math.max(1, origins.length) * Math.max(1, destinations.length);
}

function routeExpansionIssue() {
  if (!isRouteGroupEnabled()) return "";
  const routeType = document.getElementById("routeTypeSelect").value;
  if (document.getElementById("expansionModeSelect").value !== "paired") {
    return "";
  }
  if (routeType !== "multi_city") {
    const origins = parseCityList(document.getElementById("originOptionsInput").value || document.getElementById("originInput").value);
    const destinations = parseCityList(document.getElementById("destinationOptionsInput").value || document.getElementById("destinationInput").value);
    return (origins.length > 1 && destinations.length > 1 && origins.length !== destinations.length)
      ? "，按顺序配对要求多个出发地与多个目的地的数量一致"
      : "";
  }
  const optionCounts = collectSegmentRows()
    .map((segment) => {
      const origins = segment.origin_options?.length ? segment.origin_options : [segment.origin].filter(Boolean);
      const destinations = segment.destination_options?.length ? segment.destination_options : [segment.destination].filter(Boolean);
      return Math.max(0, origins.length) * Math.max(0, destinations.length);
    })
    .filter((count) => count > 1);
  return new Set(optionCounts).size > 1
    ? "，按顺序配对要求每个多选分段的候选数量一致"
    : "";
}

function renderRouteExpansionPreview() {
  const panel = document.getElementById("routeGroupPanel");
  const preview = document.getElementById("routeExpansionPreview");
  if (!panel || !preview) return;
  panel.hidden = !isRouteGroupEnabled();
  if (!isRouteGroupEnabled()) {
    preview.textContent = "";
    return;
  }
  const count = routeExpansionCount();
  const warning = routeExpansionIssue();
  const routeType = document.getElementById("routeTypeSelect").value;
  const hint = routeType === "multi_city"
    ? "，每个多程分段都可以输入多个城市，保存后展开为同一组多程查询，并按组汇总展示"
    : "，保存后会作为同一组展示";
  preview.innerHTML = `<strong>预计创建 ${count} 条查询</strong><span>${warning || hint}</span>`;
}

function collectSegmentRows() {
  return Array.from(document.querySelectorAll(".segment-row"))
    .map((row) => ({
      origin: normalizeCode(row.querySelector(".segment-origin").value),
      destination: normalizeCode(row.querySelector(".segment-destination").value),
      origin_options: parseCityList(row.querySelector(".segment-origin").value),
      destination_options: parseCityList(row.querySelector(".segment-destination").value),
      departure_date: row.querySelector(".segment-date").value,
    }))
    .filter((segment) => segment.origin || segment.destination || segment.departure_date);
}

function addSegmentRow(segment = {}) {
  const template = document.getElementById("segmentRowTemplate");
  const row = template.content.firstElementChild.cloneNode(true);
  row.querySelector(".segment-origin").value = segment.origin || "";
  row.querySelector(".segment-destination").value = segment.destination || "";
  row.querySelector(".segment-date").value = segment.departure_date || "";
  document.getElementById("segmentRows").appendChild(row);
  enhanceAirportInputs(row);
  renumberSegments();
}

function renderSegmentRows(segments = []) {
  const rows = segments.length ? segments : [{}, {}];
  document.getElementById("segmentRows").innerHTML = "";
  rows.forEach((segment) => addSegmentRow(segment));
  while (document.querySelectorAll(".segment-row").length < 2) {
    addSegmentRow({});
  }
}

function renumberSegments() {
  document.querySelectorAll(".segment-row").forEach((row, index) => {
    row.querySelector(".segment-number").textContent = index + 1;
    row.querySelector(".segment-remove").disabled = document.querySelectorAll(".segment-row").length <= 2;
  });
}

function syncRouteFormRequirements() {
  const isMultiCity = document.getElementById("routeTypeSelect").value === "multi_city";
  const groupEnabled = isRouteGroupEnabled();
  document.getElementById("originInput").required = !isMultiCity && !groupEnabled;
  document.getElementById("destinationInput").required = !isMultiCity && !groupEnabled;
  document.getElementById("departureDateInput").required = !isMultiCity;
  document.getElementById("returnDateInput").required = false;
  document.getElementById("originOptionsInput").required = !isMultiCity && groupEnabled;
  document.getElementById("destinationOptionsInput").required = !isMultiCity && groupEnabled;
}

function syncRouteFormVisibility() {
  const isMultiCity = document.getElementById("routeTypeSelect").value === "multi_city";
  const groupEnabled = isRouteGroupEnabled();
  document.querySelectorAll("[data-base-location-field]").forEach((field) => {
    field.hidden = isMultiCity || groupEnabled;
    field.querySelectorAll("input").forEach((input) => {
      input.disabled = isMultiCity || groupEnabled;
    });
  });
}

function formatDateInputValue(date) {
  const year = date.getFullYear();
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
}

function shiftDateInputValue(value, days) {
  if (!value) return "";
  const [year, month, day] = value.split("-").map(Number);
  const date = new Date(year, month - 1, day);
  if (Number.isNaN(date.getTime())) return "";
  date.setDate(date.getDate() + days);
  return formatDateInputValue(date);
}

function syncRoundTripDateBounds(changedField = "") {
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

function providerDefinitionMap() {
  const map = new Map();
  for (const item of dashboardState.data.provider_registry || []) {
    if (item && item.name) map.set(String(item.name).toLowerCase(), item);
  }
  return map;
}

const EXPLICIT_AIRPORT_DISALLOWED_CITY_CODES = new Set([
  "BJS", "TYO", "OSA", "SEL", "LON", "PAR", "NYC", "CHI",
  "WAS", "YTO", "YMQ", "ROM", "MIL", "MOW", "SPK", "JKT",
]);

function selectedRouteAirportCodes() {
  const isMultiCity = document.getElementById("routeTypeSelect")?.value === "multi_city";
  if (isMultiCity) {
    return collectSegmentRows().flatMap((seg) => [
      ...(seg.origin_options || []),
      ...(seg.destination_options || []),
      seg.origin,
      seg.destination,
    ]).filter(Boolean);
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

function providerIncompatibilityReason(providerName) {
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

function syncProviderCapabilities() {
  const container = document.getElementById("providerCheckboxes");
  const hint = document.getElementById("providerCapabilityHint");
  if (!container) return;
  const disabledReasons = [];
  container.querySelectorAll('input[type="checkbox"]').forEach((checkbox) => {
    const reason = providerIncompatibilityReason(checkbox.value);
    const pill = checkbox.closest(".provider-pill");
    if (reason) {
      if (checkbox.checked) checkbox.dataset.wasCheckedBeforeDisable = "true";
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
      disabledReasons.push(`${providerLabel(checkbox.value)}（${reason}）`);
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
    hint.hidden = disabledReasons.length === 0;
    hint.textContent = disabledReasons.length
      ? `按当前条件已自动排除不支持的平台：${disabledReasons.join("、")}`
      : "";
  }
}

function syncRouteTypeMode() {
  const isMultiCity = document.getElementById("routeTypeSelect").value === "multi_city";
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
  syncRoundTripDateBounds();
  syncProviderCapabilities();
  renderRouteExpansionPreview();
}

function updateRouteFormEditingBanner(label = "") {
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

function showSavedRouteNextSteps() {
  const nextSteps = document.getElementById("routeSavedNextSteps");
  if (nextSteps) nextSteps.hidden = false;
  notifyComplete("航线已保存，可前往查询任务获取首次报价");
}

function syncAirportInputDisplays() {
  document.querySelectorAll("#routeForm input[data-airport-input]").forEach((input) => {
    if (input.dataset.airportEnhanced !== "true") return;
    const entry = resolveAirportEntry(input.value);
    if (entry) input.value = airportInputDisplayText(entry);
    input.dispatchEvent(new Event("airport-refresh-meta"));
  });
}

function resetRouteForm() {
  document.getElementById("routeForm").reset();
  document.getElementById("previousRouteKey").value = "";
  document.getElementById("previousGroupId").value = "";
  const singleGroupInput = document.getElementById("singleMemberGroupId");
  if (singleGroupInput) singleGroupInput.value = "";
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
  renderSegmentRows();
  const cabinSelect = document.getElementById("cabinSelect");
  if (cabinSelect && Array.from(cabinSelect.options).some((opt) => opt.value === "economy")) {
    cabinSelect.value = "economy";
  }
  for (const checkbox of document.querySelectorAll('#providerCheckboxes input[type="checkbox"]')) {
    delete checkbox.dataset.wasCheckedBeforeDisable;
    checkbox.disabled = false;
    checkbox.checked = checkbox.value === "ctrip";
  }
  syncRouteTypeMode();
  renderRouteExpansionPreview();
  enhanceAirportInputs(document.getElementById("routeForm"));
  syncAirportInputDisplays();
}

function fillRouteForm(routeKey) {
  setWorkspaceTab("routes");
  const route = (dashboardState.data.routes || []).find((item) => item.route_key === routeKey);
  if (!route) return;
  document.getElementById("previousRouteKey").value = route.route_key;
  document.getElementById("previousGroupId").value = route.group_id || "";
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

function fillRouteGroupForm(groupId) {
  setWorkspaceTab("routes");
  const routes = (dashboardState.data.routes || []).filter((item) => item.group_id === groupId);
  if (!routes.length) return;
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

  if (first.route_type === "multi_city") {
    const segmentCount = Math.max(...routes.map((item) => (item.segments || []).length), 2);
    const mergedSegments = [];
    let cartesianEstimate = 1;
    let maxSegCount = 1;
    for (let i = 0; i < segmentCount; i += 1) {
      const segs = routes.map((item) => (item.segments || [])[i]).filter(Boolean);
      const origins = Array.from(new Set(segs.map((seg) => seg.origin).filter(Boolean)));
      const destinations = Array.from(new Set(segs.map((seg) => seg.destination).filter(Boolean)));
      const count = Math.max(1, origins.length) * Math.max(1, destinations.length);
      cartesianEstimate *= count;
      maxSegCount = Math.max(maxSegCount, count);
      mergedSegments.push({
        origin: origins.join("/"),
        destination: destinations.join("/"),
        departure_date: segs[0]?.departure_date || "",
      });
    }
    const modeSelect = document.getElementById("expansionModeSelect");
    if (modeSelect) {
      modeSelect.value = (cartesianEstimate > routes.length && maxSegCount === routes.length) ? "paired" : "cartesian";
    }
    renderSegmentRows(mergedSegments);
  } else {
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
  }

  const groupProviders = new Set(routes.flatMap((item) => item.providers || []));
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

function markFieldError(input, message) {
  document.querySelectorAll(".field-invalid").forEach((el) => el.classList.remove("field-invalid"));
  const fieldError = document.getElementById("routeFieldError");
  if (fieldError) {
    fieldError.textContent = message || "";
    fieldError.hidden = !message;
  }
  if (input) {
    input.classList.add("field-invalid");
    const wrap = input.closest(".segment-row") || input.closest("label") || input.closest(".panel");
    if (wrap) wrap.scrollIntoView({ behavior: "smooth", block: "center" });
    window.setTimeout(() => input.focus({ preventScroll: true }), 250);
  } else if (message && fieldError) {
    fieldError.scrollIntoView({ behavior: "smooth", block: "center" });
  }
}

function validateRouteFormFields() {
  markFieldError(null, "");
  const routeType = document.getElementById("routeTypeSelect").value;
  const isMultiCity = routeType === "multi_city";
  const groupEnabled = isRouteGroupEnabled();
  if (isMultiCity) {
    const rows = Array.from(document.querySelectorAll(".segment-row"));
    for (let i = 0; i < rows.length; i += 1) {
      const row = rows[i];
      const originRaw = row.querySelector(".segment-origin").value.trim();
      const destRaw = row.querySelector(".segment-destination").value.trim();
      const dateVal = row.querySelector(".segment-date").value;
      if (!originRaw) return markFieldError(row.querySelector(".segment-origin"), `请填写第 ${i + 1} 段的出发地（三字码或城市名）`), false;
      if (!destRaw) return markFieldError(row.querySelector(".segment-destination"), `请填写第 ${i + 1} 段的目的地（三字码或城市名）`), false;
      if (!groupEnabled) {
        const origin = normalizeCode(originRaw);
        const destination = normalizeCode(destRaw);
        if (!/^[A-Z]{3}$/.test(origin)) return markFieldError(row.querySelector(".segment-origin"), `请填写第 ${i + 1} 段的出发地（三字码或城市名）`), false;
        if (!/^[A-Z]{3}$/.test(destination)) return markFieldError(row.querySelector(".segment-destination"), `请填写第 ${i + 1} 段的目的地（三字码或城市名）`), false;
        if (origin === destination) return markFieldError(row.querySelector(".segment-destination"), `第 ${i + 1} 段的出发地和目的地不能相同`), false;
      } else {
        const originOptions = parseCityList(originRaw);
        const destOptions = parseCityList(destRaw);
        if (!originOptions.length) return markFieldError(row.querySelector(".segment-origin"), `第 ${i + 1} 段请至少填写一个有效出发地`), false;
        if (!destOptions.length) return markFieldError(row.querySelector(".segment-destination"), `第 ${i + 1} 段请至少填写一个有效目的地`), false;
        if (originOptions.length === 1 && destOptions.length === 1 && originOptions[0] === destOptions[0]) {
          return markFieldError(row.querySelector(".segment-destination"), `第 ${i + 1} 段的出发地和目的地不能相同`), false;
        }
      }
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
  const targetRaw = document.getElementById("targetPriceInput")?.value?.trim();
  if (targetRaw) {
    const targetNum = Number(targetRaw);
    if (!Number.isFinite(targetNum) || targetNum < 1 || targetNum > 1000000) {
      return markFieldError(document.getElementById("targetPriceInput"), "目标价需为 1 ~ 1000000 之间的数字"), false;
    }
  }
  return true;
}

async function submitRouteForm(event) {
  event.preventDefault();
  if (!validateRouteFormFields()) return;
  const routeType = document.getElementById("routeTypeSelect").value;
  const isMultiCity = routeType === "multi_city";
  const segments = isMultiCity ? collectSegmentRows() : [];
  const firstSegment = segments[0] || {};
  const lastSegment = segments[segments.length - 1] || {};
  const groupEnabled = isRouteGroupEnabled();
  const singleMemberGroupId = document.getElementById("singleMemberGroupId")?.value || "";
  const payload = {
    previous_route_key: document.getElementById("previousRouteKey").value,
    previous_group_id: groupEnabled ? "" : document.getElementById("previousGroupId").value,
    route_batch: groupEnabled,
    group_id: !groupEnabled && singleMemberGroupId ? singleMemberGroupId : null,
    group_label: document.getElementById("routeGroupLabelInput").value.trim() || null,
    expansion_mode: document.getElementById("expansionModeSelect").value,
    route_type: routeType,
    origin: isMultiCity ? firstSegment.origin : normalizeCode(document.getElementById("originInput").value),
    destination: isMultiCity ? lastSegment.destination : normalizeCode(document.getElementById("destinationInput").value),
    ...(groupEnabled && !isMultiCity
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
    segments: groupEnabled && isMultiCity
      ? segments.map((segment) => ({
          ...segment,
          origin_options: segment.origin_options?.length ? segment.origin_options : [segment.origin].filter(Boolean),
          destination_options: segment.destination_options?.length ? segment.destination_options : [segment.destination].filter(Boolean),
        }))
      : segments,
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

async function deleteRoute(routeKey) {
  const response = await fetchApi(`/api/routes/${encodeURIComponent(routeKey)}`, { method: "DELETE" });
  if (!response.ok) {
    throw new Error(await responseErrorMessage(response, "删除航线失败"));
  }
  await fetchDashboard();
  notifyComplete("航线已删除");
}

async function deleteRouteGroup(groupId) {
  const response = await fetchApi(`/api/route-groups/${encodeURIComponent(groupId)}`, { method: "DELETE" });
  if (!response.ok) {
    throw new Error(await responseErrorMessage(response, "删除查询组失败"));
  }
  await fetchDashboard();
  notifyComplete("航线组已删除");
}

async function runRouteGroup(groupId, provider = "") {
  const params = provider ? `?provider=${encodeURIComponent(provider)}` : "";
  const response = await fetchApi(`/api/route-groups/${encodeURIComponent(groupId)}/run-once${params}`, { method: "POST" });
  if (!response.ok) {
    throw new Error(await responseErrorMessage(response, "查询整组失败"));
  }
  notifyComplete(provider ? `已开始查询${providerLabel(provider)}航线组` : "已开始查询整组");
  await fetchDashboard();
  await fetchLog();
  scheduleDashboardPolling(1200);
}

async function toggleAutoQuery(routeKey, enabled) {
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

async function toggleGroupAutoQuery(groupId, enabled) {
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

async function runSingleRoute(routeKey, provider) {
  const params = provider ? `?provider=${encodeURIComponent(provider)}` : "";
  await runAsyncQuery(
    `/api/routes/${encodeURIComponent(routeKey)}/run-once${params}`,
    "已开始查询此航线",
    "查询此航线失败",
  );
}
