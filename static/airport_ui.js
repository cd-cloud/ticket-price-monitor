import { AIRPORT_SUGGESTIONS } from "./airport_data.js";
import { tailState } from "./app/store.js";
export const AIRPORT_UI_SUGGESTIONS = AIRPORT_SUGGESTIONS;

export function isCityWideAirport(item) {
  return Boolean(item && typeof item.airport === "string" && item.airport.endsWith("城市"));
}

export function shortAirportName(item) {
  return String(item.airport || "").replace(/(?:国际)?机场$/, "").trim();
}

export function airportDisplayText(item) {
  if (isCityWideAirport(item)) return `${item.city} · 全部机场 (${item.code})`;
  const name = shortAirportName(item);
  const suffix = name && name !== item.city && !name.startsWith(item.city) ? ` ${name}` : "";
  return `${item.city}${suffix} (${item.code})`;
}

export function airportFullDisplayText(item) {
  if (isCityWideAirport(item)) return `${item.city}全部机场 (${item.code})`;
  const airport = item.airport && item.airport !== item.city && !item.airport.startsWith(item.city)
    ? ` ${item.airport}`
    : "";
  return `${item.city}${airport} (${item.code})`;
}

export function airportInputDisplayText(item) {
  if (isCityWideAirport(item)) return `${item.city}全部 (${item.code})`;
  const name = shortAirportName(item);
  const suffix = name && name !== item.city && !name.startsWith(item.city) ? ` ${name}` : "";
  return `${item.city}${suffix} (${item.code})`;
}

export function airportCodeDisplayText(code) {
  const normalized = String(code || "").trim().toUpperCase();
  if (!normalized) return "-";
  const entry = AIRPORT_UI_SUGGESTIONS.find((item) => item.code === normalized);
  if (entry) return airportFullDisplayText(entry);
  const fallbackName = (tailState.form.candidateNames || {})[normalized];
  if (fallbackName) return `${fallbackName} (${normalized})`;
  return normalized;
}

export function airportShortLabel(code) {
  const normalized = String(code || "").trim().toUpperCase();
  if (!normalized) return "-";
  const entry = AIRPORT_UI_SUGGESTIONS.find((item) => item.code === normalized);
  if (entry) return isCityWideAirport(entry) ? `${entry.city}全部 ${entry.code}` : `${entry.city} ${entry.code}`;
  const fallbackName = (tailState.form.candidateNames || {})[normalized];
  return fallbackName ? `${fallbackName} ${normalized}` : normalized;
}

export function airportSearchTokens(item) {
  const labelNoCode = airportInputDisplayText(item).replace(/\s*\([A-Za-z]{3}\)\s*$/, "");
  const shortName = shortAirportName(item);
  return [item.code, item.city, item.airport, item.pinyin, labelNoCode, `${item.city}${shortName}`, `${shortName}机场`, ...(item.aliases || [])]
    .filter(Boolean)
    .map((token) => String(token).toLowerCase());
}

function compactToken(value) {
  return String(value || "").toLowerCase().replace(/\s+/g, "");
}

function airportResolveAliases(item) {
  const shortName = shortAirportName(item);
  const values = [
    shortName, `${shortName}机场`, item.airport,
    `${item.city}${shortName}`, `${item.city}${shortName}机场`, `${item.city}${item.airport}`,
    ...(item.aliases || []),
  ];
  if (isCityWideAirport(item)) values.push(item.city, `${item.city}全部`, `${item.city}全部机场`);
  return new Set(values.filter(Boolean).map(compactToken));
}

export const AIRPORT_PREFERRED_CODE_BY_CITY = {
  "北京": "PEK", "上海": "SHA", "首尔": "ICN", "东京": "HND",
  "大阪": "KIX", "台北": "TPE", "香港": "HKG", "伦敦": "LHR",
  "巴黎": "CDG", "纽约": "JFK", "成都": "CTU", "西安": "XIY",
};

export function matchAirportSuggestions(keyword) {
  const raw = String(keyword || "").trim();
  const withoutCode = raw.replace(/\s*\([A-Za-z]{3}\)\s*$/, "").trim();
  const normalized = (withoutCode || raw).toLowerCase();
  if (!normalized) return [];
  const compactQuery = compactToken(normalized);
  const matchesToken = (token) => {
    const text = String(token).toLowerCase();
    return text.includes(normalized) || (compactQuery && compactToken(text).includes(compactQuery));
  };
  return AIRPORT_UI_SUGGESTIONS
    .map((item, index) => ({ item, index, tokens: airportSearchTokens(item) }))
    .filter(({ item, tokens }) => item.code.toLowerCase() === normalized || tokens.some(matchesToken))
    .sort((left, right) => {
      const leftExact = left.tokens.some((token) => token === normalized || compactToken(token) === compactQuery) ? 0 : 1;
      const rightExact = right.tokens.some((token) => token === normalized || compactToken(token) === compactQuery) ? 0 : 1;
      if (leftExact !== rightExact) return leftExact - rightExact;
      const leftPreferred = AIRPORT_PREFERRED_CODE_BY_CITY[left.item.city] === left.item.code ? 0 : 1;
      const rightPreferred = AIRPORT_PREFERRED_CODE_BY_CITY[right.item.city] === right.item.code ? 0 : 1;
      if (leftPreferred !== rightPreferred) return leftPreferred - rightPreferred;
      return left.index - right.index;
    })
    .slice(0, 8)
    .map(({ item }) => item);
}

export function resolveAirportEntry(value) {
  const normalized = String(value || "").trim();
  if (!normalized) return null;
  const exactLabel = AIRPORT_UI_SUGGESTIONS.find((item) =>
    airportInputDisplayText(item) === normalized
    || airportDisplayText(item) === normalized
    || airportFullDisplayText(item) === normalized);
  if (exactLabel) return exactLabel;
  if (/^[A-Za-z]{3}$/.test(normalized)) {
    const code = normalized.toUpperCase();
    return AIRPORT_UI_SUGGESTIONS.find((item) => item.code === code && isCityWideAirport(item))
      || AIRPORT_UI_SUGGESTIONS.find((item) => item.code === code) || null;
  }
  const trailingCode = /[/,，、;]/.test(normalized)
    ? null
    : normalized.match(/\(([A-Za-z]{3})\)\s*$/);
  if (trailingCode) {
    const code = trailingCode[1].toUpperCase();
    const prefix = normalized.slice(0, trailingCode.index).replace(/\s+/g, "");
    const candidates = AIRPORT_UI_SUGGESTIONS.filter((item) => item.code === code);
    if (!candidates.length) return null;
    if (!prefix) return candidates.find((item) => isCityWideAirport(item)) || candidates[0];
    const compactPrefix = prefix.toLowerCase();
    const byPrefix = candidates.find((item) => {
      const labelNoCode = airportInputDisplayText(item).replace(/\s*\([A-Za-z]{3}\)\s*$/, "").replace(/\s+/g, "");
      return labelNoCode.toLowerCase() === compactPrefix;
    });
    if (byPrefix) return byPrefix;
    const byAlias = candidates.find((item) => airportResolveAliases(item).has(compactPrefix));
    if (byAlias) return byAlias;
    const cityMatches = candidates.filter((item) => String(item.city || "").toLowerCase() === compactPrefix);
    return cityMatches.find((item) => isCityWideAirport(item)) || cityMatches[0] || null;
  }
  const lowered = normalized.toLowerCase();
  const compactLowered = compactToken(lowered);
  return matchAirportSuggestions(lowered).find((item) =>
    airportSearchTokens(item).some((token) => token === lowered || compactToken(token) === compactLowered)
  ) || null;
}

export function resolveAirportCode(value) {
  const normalized = String(value || "").trim();
  if (!normalized) return "";
  const entry = resolveAirportEntry(normalized);
  if (entry) return entry.code;
  const codeMatch = !/[/,，、;]/.test(normalized) && normalized.match(/\(([A-Za-z]{3})\)\s*$/);
  if (codeMatch) {
    const prefix = normalized.slice(0, codeMatch.index).replace(/\s+/g, "");
    return prefix ? "" : codeMatch[1].toUpperCase();
  }
  return /^[A-Za-z]{3}$/.test(normalized) ? normalized.toUpperCase() : "";
}

export const activeAirportFields = new Set();
export let airportGlobalPointerBound = false;

export function bindGlobalAirportOutsideClick() {
  if (airportGlobalPointerBound || typeof document === "undefined") return;
  airportGlobalPointerBound = true;
  document.addEventListener("pointerdown", (event) => {
    for (const entry of Array.from(activeAirportFields)) {
      if (!entry.shell.isConnected) {
        activeAirportFields.delete(entry);
        continue;
      }
      if (entry.shell.contains(event.target)) continue;
      entry.dismiss();
    }
  });
}

let airportFieldSequence = 0;

export function ensureAirportField(input) {
  if (!input || input.dataset.airportEnhanced === "true") return;
  input.dataset.airportEnhanced = "true";
  input.dataset.suggestionSuppressed = "false";
  input.spellcheck = false;

  const shell = document.createElement("div");
  shell.className = "airport-field";
  input.parentNode.insertBefore(shell, input);
  shell.appendChild(input);

  const meta = document.createElement("div");
  meta.className = "airport-meta";
  shell.appendChild(meta);

  const boxId = `airportSuggestions-${++airportFieldSequence}`;
  const suggestionBox = document.createElement("div");
  suggestionBox.id = boxId;
  suggestionBox.className = "airport-suggestions";
  suggestionBox.hidden = true;
  suggestionBox.setAttribute("role", "listbox");
  shell.appendChild(suggestionBox);
  input.setAttribute("role", "combobox");
  input.setAttribute("aria-autocomplete", "list");
  input.setAttribute("aria-controls", boxId);
  input.setAttribute("aria-expanded", "false");

  let currentSuggestions = [];
  let activeIndex = -1;
  let lastPointerSelect = 0;
  let showUnresolvedMeta = false;

  const renderMeta = () => {
    const raw = String(input.value || "").trim();
    const entry = resolveAirportEntry(raw);
    meta.classList.remove("is-unresolved", "is-code-only");
    if (entry) {
      meta.textContent = `已匹配：${airportDisplayText(entry)}`;
    } else if (showUnresolvedMeta && /^[A-Za-z]{3}$/.test(raw)) {
      meta.textContent = `未收录三字码 ${raw.toUpperCase()}，将按代码查询`;
      meta.classList.add("is-code-only");
    } else if (showUnresolvedMeta && raw) {
      meta.textContent = "未识别该写法，请从下拉建议中选择或输入三字码";
      meta.classList.add("is-unresolved");
    } else {
      meta.textContent = "";
    }
  };

  const setSuggestionVisibility = (visible) => {
    shell.classList.toggle("suggestions-locked", !visible);
    suggestionBox.hidden = !visible;
    suggestionBox.setAttribute("aria-hidden", visible ? "false" : "true");
    suggestionBox.style.display = visible ? "grid" : "none";
    input.setAttribute("aria-expanded", visible ? "true" : "false");
    if (!visible) input.removeAttribute("aria-activedescendant");
  };

  const hideSuggestions = () => {
    setSuggestionVisibility(false);
    suggestionBox.innerHTML = "";
    currentSuggestions = [];
    activeIndex = -1;
  };

  const highlightOption = (index) => {
    const options = Array.from(suggestionBox.querySelectorAll(".airport-suggestion"));
    options.forEach((option, idx) => {
      const active = idx === index;
      option.classList.toggle("is-active", active);
      option.setAttribute("aria-selected", active ? "true" : "false");
    });
    const activeEl = options[index];
    if (activeEl) {
      input.setAttribute("aria-activedescendant", activeEl.id);
      activeEl.scrollIntoView?.({ block: "nearest" });
    } else {
      input.removeAttribute("aria-activedescendant");
    }
  };

  const applySelection = (entry, { focusInput = true } = {}) => {
    input.dataset.suggestionLockUntil = String(Date.now() + 400);
    input.dataset.suggestionSuppressed = "true";
    shell.classList.add("suggestions-locked");
    input.value = airportInputDisplayText(entry);
    renderMeta();
    hideSuggestions();
    if (focusInput) input.focus({ preventScroll: true });
    input.dispatchEvent(new Event("change", { bubbles: true }));
  };

  const renderSuggestions = ({ preselectFirst = false } = {}) => {
    const lockUntil = Number(input.dataset.suggestionLockUntil || 0);
    const suppressed = input.dataset.suggestionSuppressed === "true";
    if (suppressed || Date.now() < lockUntil) {
      hideSuggestions();
      renderMeta();
      return;
    }
    const suggestions = matchAirportSuggestions(input.value);
    if (!suggestions.length || !input.value.trim()) {
      hideSuggestions();
      renderMeta();
      return;
    }

    currentSuggestions = suggestions;
    activeIndex = preselectFirst ? 0 : (activeIndex >= 0 && activeIndex < suggestions.length ? activeIndex : -1);
    suggestionBox.innerHTML = "";
    suggestions.forEach((entry, idx) => {
      const button = document.createElement("button");
      button.type = "button";
      button.tabIndex = -1;
      button.id = `${boxId}-opt-${idx}`;
      button.setAttribute("role", "option");
      button.setAttribute("aria-selected", idx === activeIndex ? "true" : "false");
      button.className = `airport-suggestion${idx === activeIndex ? " is-active" : ""}`;
      const main = document.createElement("span");
      main.className = "airport-suggestion-main";
      main.textContent = airportDisplayText(entry);
      button.appendChild(main);
      if (isCityWideAirport(entry)) {
        const sub = document.createElement("span");
        sub.className = "airport-suggestion-sub";
        sub.textContent = "含该城市所有机场";
        button.appendChild(sub);
      }
      const selectSuggestion = (event) => {
        event.preventDefault();
        event.stopPropagation();
        applySelection(entry);
      };
      button.addEventListener("pointerdown", (event) => {
        lastPointerSelect = Date.now();
        selectSuggestion(event);
      });
      button.addEventListener("click", (event) => {
        if (Date.now() - lastPointerSelect < 400) return;
        selectSuggestion(event);
      });
      suggestionBox.appendChild(button);
    });
    setSuggestionVisibility(true);
    if (activeIndex >= 0) highlightOption(activeIndex);
    renderMeta();
  };

  input.addEventListener("airport-refresh-meta", () => {
    renderMeta();
  });
  input.addEventListener("input", () => {
    input.dataset.suggestionSuppressed = "false";
    input.dataset.suggestionLockUntil = "0";
    shell.classList.remove("suggestions-locked");
    showUnresolvedMeta = false;
    activeIndex = -1;
    renderSuggestions({ preselectFirst: true });
  });
  input.addEventListener("focus", () => {
    showUnresolvedMeta = false;
    renderMeta();
  });
  input.addEventListener("keydown", (event) => {
    const visible = !suggestionBox.hidden;
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      if (!visible || !currentSuggestions.length) {
        input.dataset.suggestionSuppressed = "false";
        input.dataset.suggestionLockUntil = "0";
        activeIndex = event.key === "ArrowDown" ? 0 : -1;
        renderSuggestions({ preselectFirst: event.key === "ArrowDown" });
        if (activeIndex < 0 && currentSuggestions.length) {
          activeIndex = currentSuggestions.length - 1;
          highlightOption(activeIndex);
        }
        return;
      }
      const step = event.key === "ArrowDown" ? 1 : -1;
      const len = currentSuggestions.length;
      activeIndex = activeIndex < 0 ? (step > 0 ? 0 : len - 1) : (activeIndex + step + len) % len;
      highlightOption(activeIndex);
    } else if (event.key === "Enter") {
      if (visible && activeIndex >= 0 && currentSuggestions[activeIndex]) {
        event.preventDefault();
        event.stopPropagation();
        applySelection(currentSuggestions[activeIndex]);
      } else if (visible) {
        event.preventDefault();
        hideSuggestions();
      }
    } else if (event.key === "Escape") {
      if (visible) {
        event.preventDefault();
        event.stopPropagation();
        input.dataset.suggestionSuppressed = "true";
        hideSuggestions();
      }
    }
  });
  input.addEventListener("blur", () => {
    window.setTimeout(() => {
      if (typeof document !== "undefined" && document.activeElement === input) return;
      const entry = resolveAirportEntry(input.value);
      if (entry) {
        input.value = airportInputDisplayText(entry);
      } else if (/^[A-Za-z]{3}$/.test(input.value.trim())) {
        input.value = input.value.trim().toUpperCase();
      }
      showUnresolvedMeta = true;
      renderMeta();
      hideSuggestions();
    }, 120);
  });

  bindGlobalAirportOutsideClick();
  activeAirportFields.add({
    shell,
    dismiss: () => {
      input.dataset.suggestionSuppressed = "true";
      shell.classList.add("suggestions-locked");
      hideSuggestions();
    },
  });

  renderMeta();
}

export function enhanceAirportInputs(scope = document) {
  scope.querySelectorAll("input[data-airport-input]").forEach((input) => ensureAirportField(input));
}
