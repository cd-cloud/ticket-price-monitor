import { AIRPORT_SUGGESTIONS } from "../airport_data.js";
import { resolveAirportCode } from "../airport_ui.js";
import { dashboardState } from "./store.js";
export { AIRPORT_SUGGESTIONS };

export const CABIN_LABELS = {
  economy_plus: "经济舱（含超经）",
  business_first: "商务舱（含头等）",
  economy: "经济舱",
  premium_economy: "超级经济舱",
  business: "商务舱",
  first: "头等舱",
};

export const STATUS_LABELS = {
  ok: ["已查询", "ok"],
  scheduled: ["已排程", "scheduled"],
  error: ["查询失败", "error"],
  warning: ["暂不比价", "warning"],
  expired: ["已过期", "expired"],
  idle: ["未查询", "idle"],
};

export const ACTIVE_TAIL_JOB_STATUSES = ["queued", "running", "needs_verification"];

export function cabinLabel(value) {
  return CABIN_LABELS[value] || value || "-";
}

export function formatCurrencyAmount(currency, amount) {
  if (amount === null || amount === undefined || amount === "" || Number.isNaN(Number(amount))) return "-";
  const code = String(currency || "CNY").toUpperCase();
  const symbol = code === "CNY" ? "¥" : code === "USD" ? "$" : `${code} `;
  const numeric = Number(amount);
  const formatted = Number.isInteger(numeric) ? String(numeric) : numeric.toFixed(2);
  return `${symbol}${formatted}`;
}

export const TRANSFER_POLICY_LABELS = {
  any: "可转机",
  direct: "仅直飞",
  direct_only: "仅直飞",
  transfer_only: "仅中转",
};

export function transferPolicyLabel(value) {
  return TRANSFER_POLICY_LABELS[value] || value || "-";
}

export function cleanDisplayText(value) {
  return String(value ?? "");
}

export function escapeHtml(value) {
  return cleanDisplayText(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

export let toastTimer = null;

function positionCompletionToast(toast) {
  if (!toast || toast.hidden || !toast.style || typeof toast.style.setProperty !== "function") return;
  if (typeof window === "undefined" || typeof document === "undefined" || typeof window.innerWidth !== "number") return;
  const tabs = document.getElementById("workspaceTabs");
  let topPx = 12;
  if (tabs && typeof tabs.getBoundingClientRect === "function") {
    const r = tabs.getBoundingClientRect();
    if (r.height > 0 && r.bottom > 0 && r.top < window.innerHeight) {
      topPx = Math.max(12, Math.round(r.bottom) + 8);
      const tools = document.getElementById("tailResultTools");
      if (tools && typeof window.getComputedStyle === "function") {
        const tr = tools.getBoundingClientRect();
        if (window.getComputedStyle(tools).position === "sticky" && tr.top <= r.bottom + 20 && tr.bottom > r.bottom + 10) {
          topPx = Math.max(topPx, Math.round(tr.bottom) + 8);
        }
      }
    }
  }
  toast.style.setProperty("top", `${topPx}px`, "important");
}

if (typeof window !== "undefined" && typeof window.addEventListener === "function" && !window.__completionToastFollowBound) {
  window.__completionToastFollowBound = true;
  const syncToast = () => {
    if (typeof document === "undefined") return;
    const t = document.getElementById("completionToast");
    if (t && !t.hidden) positionCompletionToast(t);
  };
  window.addEventListener("scroll", syncToast, { passive: true });
  window.addEventListener("resize", syncToast);
}

export function notifyComplete(message, options = {}) {
  let toast = document.getElementById("completionToast");
  if (!toast) {
    toast = document.createElement("div");
    toast.id = "completionToast";
    toast.className = "completion-toast";
    toast.setAttribute("role", "status");
    toast.setAttribute("aria-live", "polite");
    toast.title = "点击关闭（Esc 关闭）";
    toast.addEventListener("click", () => {
      window.clearTimeout(toastTimer);
      toast.hidden = true;
    });
    document.body.appendChild(toast);
  }
  toast.textContent = message;
  toast.classList.toggle("is-warning", options.kind === "warning");
  toast.hidden = false;
  positionCompletionToast(toast);
  window.clearTimeout(toastTimer);
  toastTimer = window.setTimeout(() => {
    toast.hidden = true;
  }, options.durationMs || 2200);
}

if (typeof document !== "undefined" && typeof document.addEventListener === "function" && !document.__completionToastEscBound) {
  document.__completionToastEscBound = true;
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    const toast = document.getElementById("completionToast");
    if (!toast || toast.hidden) return;
    window.clearTimeout(toastTimer);
    toast.hidden = true;
  });
}

export function renderSessionHints(hints = []) {
  const loginHints = hints.filter((hint) => hint?.needs_login && hint.message && hint.reason !== "profile not created yet");
  const signature = JSON.stringify(loginHints.map((hint) => [hint.provider, hint.reason, hint.message]));
  if (!loginHints.length || signature === dashboardState.sessionHintSignature) return;
  dashboardState.sessionHintSignature = signature;
  const banner = typeof document !== "undefined" ? document.getElementById?.("loginGuideBanner") : null;
  if (banner && !banner.hidden) return;
  notifyComplete(loginHints[0].message, { kind: "warning", durationMs: 3600 });
}

export let activeConfirmCleanup = null;

export function closeActiveConfirm() { if (activeConfirmCleanup) activeConfirmCleanup(false); }

export function confirmAction(message, options = {}) {
  if (typeof document === "undefined" || !document.body) {
    return Promise.resolve(typeof window !== "undefined" && typeof window.confirm === "function"
      ? window.confirm(message)
      : true);
  }
  if (activeConfirmCleanup) {
    activeConfirmCleanup(false);
  }
  return new Promise((resolve) => {
    const previousFocus = document.activeElement;
    const openDrawer = typeof document !== "undefined" ? document.getElementById("taskDetailDrawer") : null;
    const drawerReturnFocus = openDrawer && !openDrawer.hidden ? openDrawer.returnFocus : null;
    if (openDrawer && !openDrawer.hidden) {
      openDrawer.hidden = true;
      openDrawer.returnFocus = null;
    }
    let dialog = document.getElementById("appConfirmDialog");
    if (!dialog) {
      dialog = document.createElement("div");
      dialog.id = "appConfirmDialog";
      dialog.className = "app-confirm-overlay";
      dialog.hidden = true;
      dialog.innerHTML = `
        <div class="app-confirm-backdrop" data-confirm-cancel></div>
        <section class="app-confirm-panel" role="alertdialog" aria-modal="true" aria-labelledby="appConfirmTitle" aria-describedby="appConfirmMessage">
          <h3 id="appConfirmTitle">请确认操作</h3>
          <p id="appConfirmMessage"></p>
          <div class="app-confirm-actions">
            <button type="button" class="ghost" data-confirm-cancel>取消</button>
            <button type="button" class="primary" data-confirm-ok>确认</button>
          </div>
        </section>
      `;
      document.body.appendChild(dialog);
    }
    const titleEl = dialog.querySelector("#appConfirmTitle");
    const msgEl = dialog.querySelector("#appConfirmMessage");
    const okBtn = dialog.querySelector("[data-confirm-ok]");
    const cancelBtn = dialog.querySelector("button[data-confirm-cancel]");
    titleEl.textContent = options.title || "请确认操作";
    msgEl.textContent = message;
    okBtn.textContent = options.confirmText || "确认";
    okBtn.className = options.danger ? "primary danger-fill" : "primary";
    dialog.hidden = false;

    let settled = false;
    const finish = (accepted) => {
      if (settled) return;
      settled = true;
      activeConfirmCleanup = null;
      dialog.hidden = true;
      dialog.removeEventListener("click", onClick);
      document.removeEventListener("keydown", onKeydown);
      const focusTarget = [previousFocus, drawerReturnFocus].find((target) => (
        target && target !== document.body && target.isConnected
        && !target.closest?.("[hidden]") && typeof target.focus === "function"
      ));
      if (focusTarget) focusTarget.focus({ preventScroll: true });
      resolve(accepted);
    };
    const onClick = (event) => {
      if (event.target.closest("[data-confirm-ok]")) finish(true);
      else if (event.target.closest("[data-confirm-cancel]")) finish(false);
    };
    const onKeydown = (event) => {
      if (event.key === "Escape") {
        event.preventDefault();
        finish(false);
        return;
      }
      if (event.key !== "Tab") return;
      const controls = [cancelBtn, okBtn].filter((btn) => btn && !btn.disabled);
      if (!controls.length) {
        event.preventDefault();
        return;
      }
      const first = controls[0];
      const last = controls[controls.length - 1];
      if (event.shiftKey && (document.activeElement === first || !dialog.contains(document.activeElement))) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && (document.activeElement === last || !dialog.contains(document.activeElement))) {
        event.preventDefault();
        first.focus();
      }
    };
    activeConfirmCleanup = finish;
    dialog.addEventListener("click", onClick);
    document.addEventListener("keydown", onKeydown);
    (options.danger ? cancelBtn : okBtn).focus({ preventScroll: true });
  });
}

export function cleanVisibleText(_root = document.body) {
  // Retained as a no-op compatibility helper; display text is normalized at render time.
}

export function normalizeAirlines(text) {
  return text.split(",").map((item) => item.trim().toUpperCase()).filter(Boolean);
}

export function normalizeCode(value) {
  return resolveAirportCode(value);
}

export function parseCityList(value) {
  return String(value || "")
    .split(/[\/,，、;\s]+/)
    .map((item) => normalizeCode(item))
    .filter(Boolean)
    .filter((item, index, array) => array.indexOf(item) === index);
}
