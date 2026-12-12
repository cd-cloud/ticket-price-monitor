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
  return [item.code, item.city, item.airport, item.pinyin, ...(item.aliases || [])]
    .filter(Boolean)
    .map((token) => String(token).toLowerCase());
}

export const AIRPORT_PREFERRED_CODE_BY_CITY = {
  "北京": "PEK", "上海": "SHA", "首尔": "ICN", "东京": "HND",
  "大阪": "KIX", "台北": "TPE", "香港": "HKG", "伦敦": "LHR",
  "巴黎": "CDG", "纽约": "JFK", "成都": "CTU", "西安": "XIY",
};

export function matchAirportSuggestions(keyword) {
  const normalized = keyword.trim().toLowerCase();
  if (!normalized) return [];
  return AIRPORT_UI_SUGGESTIONS
    .map((item, index) => ({ item, index, tokens: airportSearchTokens(item) }))
    .filter(({ item, tokens }) => item.code.toLowerCase() === normalized || tokens.some((token) => token.includes(normalized)))
    .sort((left, right) => {
      const leftExact = airportSearchTokens(left.item).some((token) => token === normalized) ? 0 : 1;
      const rightExact = airportSearchTokens(right.item).some((token) => token === normalized) ? 0 : 1;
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
  const normalized = value.trim();
  if (!normalized) return null;
  const upper = normalized.toUpperCase();
  const directCodeMatch = AIRPORT_UI_SUGGESTIONS.find((item) => item.code === upper);
  if (directCodeMatch) return directCodeMatch;
  const trailingCode = /[/,，、;]/.test(normalized)
    ? null
    : normalized.match(/\(([A-Za-z]{3})\)\s*$/);
  if (trailingCode) {
    const codeEntry = AIRPORT_UI_SUGGESTIONS.find((item) => item.code === trailingCode[1].toUpperCase());
    if (codeEntry) return codeEntry;
  }
  const lowered = normalized.toLowerCase();
  return matchAirportSuggestions(lowered).find((item) =>
    airportSearchTokens(item).some((token) => token === lowered)
  ) || null;
}

export function resolveAirportCode(value) {
  const normalized = value.trim();
  if (!normalized) return "";
  const entry = resolveAirportEntry(normalized);
  if (entry) return entry.code;
  const codeMatch = normalized.match(/\(([A-Za-z]{3})\)$/);
  if (codeMatch) return codeMatch[1].toUpperCase();
  return /^[A-Za-z]{3}$/.test(normalized) ? normalized.toUpperCase() : normalized.toUpperCase();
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

  const suggestionBox = document.createElement("div");
  suggestionBox.className = "airport-suggestions";
  suggestionBox.hidden = true;
  shell.appendChild(suggestionBox);

  const renderMeta = () => {
    const entry = resolveAirportEntry(input.value);
    meta.textContent = entry ? `已匹配：${airportDisplayText(entry)}` : "可输入中文城市名、机场名或三字码";
  };

  const setSuggestionVisibility = (visible) => {
    shell.classList.toggle("suggestions-locked", !visible);
    suggestionBox.hidden = !visible;
    suggestionBox.setAttribute("aria-hidden", visible ? "false" : "true");
    suggestionBox.style.display = visible ? "grid" : "none";
  };

  const hideSuggestions = () => {
    setSuggestionVisibility(false);
    suggestionBox.innerHTML = "";
  };

  const applySelection = (entry) => {
    input.dataset.suggestionLockUntil = String(Date.now() + 400);
    input.dataset.suggestionSuppressed = "true";
    shell.classList.add("suggestions-locked");
    input.value = airportInputDisplayText(entry);
    renderMeta();
    hideSuggestions();
    input.dispatchEvent(new Event("change", { bubbles: true }));
    window.requestAnimationFrame(() => {
      hideSuggestions();
      input.blur();
    });
  };

  const renderSuggestions = () => {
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

    suggestionBox.innerHTML = "";
    suggestions.forEach((entry) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "airport-suggestion";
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
      button.addEventListener("pointerdown", selectSuggestion);
      button.addEventListener("click", selectSuggestion);
      suggestionBox.appendChild(button);
    });
    setSuggestionVisibility(true);
    renderMeta();
  };

  input.addEventListener("airport-refresh-meta", () => {
    renderMeta();
  });
  input.addEventListener("input", () => {
    input.dataset.suggestionSuppressed = "false";
    shell.classList.remove("suggestions-locked");
    renderSuggestions();
  });
  input.addEventListener("focus", () => {
    if (input.dataset.suggestionSuppressed === "true") {
      hideSuggestions();
      return;
    }
    renderSuggestions();
  });
  input.addEventListener("blur", () => {
    window.setTimeout(() => {
      const entry = resolveAirportEntry(input.value);
      if (entry) {
        input.value = airportInputDisplayText(entry);
      } else if (/^[A-Za-z]{3}$/.test(input.value.trim())) {
        input.value = input.value.trim().toUpperCase();
      }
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
