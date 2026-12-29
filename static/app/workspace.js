import { dashboardState, workspaceState, browserProfileState, tailState } from "./store.js";
import { ACTIVE_TAIL_JOB_STATUSES } from "./common.js";
import { ensureTaskDetailDrawer, renderGlobalRunStatus, fetchLog, scheduleDashboardPolling, ensureTaskViewTabs } from "./dashboard.js";
import { ensureBrowserProfilePanel, ensureLoginGuideBanner, renderLoginGuideBanner } from "./browser_profiles.js";
import { ensureTailDiscoveryPanel } from "./tail_form.js";
import { ensureSettingsPanel, fetchSettings } from "./settings.js";
export function organizeDashboardLayout() {
  document.getElementById("taskTableBody")?.closest("section")?.classList.add("task-workspace");
  ensureTaskDetailDrawer();
  ensureTailDiscoveryPanel();
  ensureBrowserProfilePanel();
  ensureSettingsPanel();
  ensureWorkspaceTabs();
  if (typeof ensureTaskViewTabs === "function") ensureTaskViewTabs();
  setWorkspaceTab(workspaceState.activeTab, { persist: false });
  fetchSettings(false).catch(() => {});
}

export function workspacePanelMap() {
  return {
    routes: document.querySelector(".route-grid"),
    tasks: document.getElementById("taskTableBody")?.closest("section"),
    tail: document.getElementById("tailDiscoveryPanel"),
    profiles: document.getElementById("browserProfilePanel"),
    insights: document.querySelector(".log-workspace"),
    experiments: document.getElementById("airchinaExperimentPanel"),
    settings: document.getElementById("settingsPanel"),
  };
}

export function ensureWorkspaceTabs() {
  if (document.getElementById("workspaceTabs")) return;
  const anchor = document.querySelector(".hero");
  if (!anchor) return;
  const tabs = document.createElement("nav");
  tabs.id = "workspaceTabs";
  tabs.className = "workspace-tabs";
  tabs.setAttribute("aria-label", "主功能标签");
  tabs.innerHTML = `
    <div class="workspace-tablist" role="tablist" aria-label="主功能切换">
      <button type="button" role="tab" id="workspaceTab-tail" data-workspace-tab="tail">甩尾发现 <span data-workspace-count="tail"></span></button>
      <button type="button" role="tab" id="workspaceTab-routes" data-workspace-tab="routes">航线配置 <span data-workspace-count="routes"></span></button>
      <button type="button" role="tab" id="workspaceTab-tasks" data-workspace-tab="tasks">查询任务 <span data-workspace-count="tasks"></span></button>
      <button type="button" role="tab" id="workspaceTab-profiles" data-workspace-tab="profiles">浏览器档案 <span data-workspace-count="profiles"></span></button>
      <button type="button" role="tab" id="workspaceTab-insights" data-workspace-tab="insights">日志</button>
      <button type="button" role="tab" id="workspaceTab-experiments" data-workspace-tab="experiments">国航官网</button>
      <button type="button" role="tab" id="workspaceTab-settings" data-workspace-tab="settings">设置</button>
    </div>
    <label class="workspace-tab-select"><span>当前功能</span><select id="workspaceTabSelect" aria-label="当前功能">
      <option value="tail" data-workspace-option="tail">甩尾发现</option>
      <option value="routes" data-workspace-option="routes">航线配置</option>
      <option value="tasks" data-workspace-option="tasks">查询任务</option>
      <option value="profiles" data-workspace-option="profiles">浏览器档案</option>
      <option value="insights" data-workspace-option="insights">日志</option>
      <option value="experiments" data-workspace-option="experiments">国航官网</option>
      <option value="settings" data-workspace-option="settings">设置</option>
    </select></label>
  `;
  anchor.insertAdjacentElement("afterend", tabs);
  ensureLoginGuideBanner();
  renderLoginGuideBanner();
  tabs.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-workspace-tab]");
    if (!button) return;
    setWorkspaceTab(button.dataset.workspaceTab);
  });
  tabs.addEventListener("keydown", (event) => {
    const current = event.target.closest("button[data-workspace-tab]");
    if (!current) return;
    const buttons = Array.from(tabs.querySelectorAll("button[data-workspace-tab]"));
    const index = buttons.indexOf(current);
    if (index < 0) return;
    let nextIndex = -1;
    if (event.key === "ArrowRight") nextIndex = (index + 1) % buttons.length;
    else if (event.key === "ArrowLeft") nextIndex = (index - 1 + buttons.length) % buttons.length;
    else if (event.key === "Home") nextIndex = 0;
    else if (event.key === "End") nextIndex = buttons.length - 1;
    if (nextIndex >= 0) {
      event.preventDefault();
      const target = buttons[nextIndex];
      setWorkspaceTab(target.dataset.workspaceTab);
      target.focus();
    }
  });
  tabs.addEventListener("change", (event) => {
    if (event.target.matches("#workspaceTabSelect")) setWorkspaceTab(event.target.value);
  });
  Object.entries(workspacePanelMap()).forEach(([key, panel]) => {
    if (!panel) return;
    panel.classList.add("workspace-panel");
    panel.setAttribute("role", "tabpanel");
    panel.setAttribute("aria-labelledby", `workspaceTab-${key}`);
  });
  if (typeof window !== "undefined" && !window.__workspaceResizeBound) {
    window.__workspaceResizeBound = true;
    window.addEventListener("resize", () => syncWorkspaceStickyOffsets());
    window.addEventListener("scroll", () => syncWorkspaceStickyOffsets(), { passive: true });
  }
  updateWorkspaceTabs();
  syncWorkspaceStickyOffsets();
}

export function syncWorkspaceStickyOffsets() {
  if (typeof document === "undefined" || typeof window === "undefined") return;
  const tabs = document.getElementById("workspaceTabs");
  const tools = document.getElementById("tailResultTools");
  if (!tabs || !tools || typeof window.getComputedStyle !== "function") return;
  const tabsStyle = window.getComputedStyle(tabs);
  if (window.getComputedStyle(tools).position !== "sticky" || tabsStyle.position !== "sticky") {
    document.documentElement.style.removeProperty("--tail-sticky-top");
    return;
  }
  const stickyTop = Number.parseFloat(tabsStyle.top) || 0;
  const bottom = Math.max(0, Math.round(stickyTop + tabs.offsetHeight));
  document.documentElement.style.setProperty("--tail-sticky-top", `${bottom}px`);
}

export function setWorkspaceTab(tab, options = {}) {
  const panels = workspacePanelMap();
  const nextTab = panels[tab] ? tab : "tail";
  const changed = workspaceState.activeTab !== nextTab;
  workspaceState.activeTab = nextTab;
  document.body.dataset.workspace = nextTab;
  if (options.persist !== false) {
    try {
      localStorage.setItem("activeWorkspaceTab", nextTab);
    } catch { /* Storage is optional. */ }
  }
  Object.entries(panels).forEach(([key, panel]) => {
    if (!panel) return;
    panel.hidden = key !== nextTab;
    panel.classList.toggle("active", key === nextTab);
  });
  document.querySelectorAll("[data-workspace-tab]").forEach((button) => {
    const active = button.dataset.workspaceTab === nextTab;
    button.classList.toggle("active", active);
    button.setAttribute("aria-selected", active ? "true" : "false");
    button.setAttribute("tabindex", active ? "0" : "-1");
  });
  const select = document.getElementById("workspaceTabSelect");
  if (select) select.value = nextTab;
  if (changed) {
    document.querySelectorAll(".export-menu[open]").forEach(menu => { menu.open = false; });
    const nextSteps = document.getElementById("routeSavedNextSteps");
    if (nextSteps) nextSteps.hidden = true;
    const drawer = document.getElementById("taskDetailDrawer");
    if (drawer && !drawer.hidden) { drawer.hidden = true; drawer.returnFocus = null; }
    try { renderLoginGuideBanner(); } catch (_err) {}
    if (typeof window !== "undefined") window.dispatchEvent(new Event("workspace-tab-changed"));
  }
  syncWorkspaceStickyOffsets();
  if (nextTab === "insights" && typeof fetchLog === "function") fetchLog().catch(() => {});
  if (nextTab === "settings") fetchSettings(false).catch(() => {});
  if ((nextTab === "routes" || nextTab === "tasks") && typeof scheduleDashboardPolling === "function") {
    scheduleDashboardPolling(400);
  }
}

export function updateWorkspaceTabs() {
  const tabs = document.getElementById("workspaceTabs");
  if (!tabs) return;
  const routes = dashboardState.data.routes || [];
  const tasks = dashboardState.data.tasks || [];
  const tailRunning = tailState.job.items.some((job) => ACTIVE_TAIL_JOB_STATUSES.includes(job.status));
  const profileItems = browserProfileState.data.providers || [];
  const profiles = profileItems.map((item) => item.chrome_profile || {});
  const lockedCount = profiles.filter((profile) => profile.locked).length;
  const enabledList = Array.isArray(dashboardState.data?.provider_options) ? dashboardState.data.provider_options : null;
  const staleCount = profileItems.filter((item) => {
    if (item.login_state === "disabled" || item.chrome_enabled === false) return false;
    if (enabledList && dashboardState.data.provider_registry && !enabledList.includes(item.provider)) return false;
    const profile = item.chrome_profile || {};
    if (profile.locked) return false;
    return ["login_required", "broken", "missing"].includes(item.login_state) || !profile.selected_ok;
  }).length;
  const counts = {
    routes: routes.length ? String(routes.length) : "",
    tasks: tasks.length ? String(tasks.length) : "",
    tail: tailRunning ? "运行中" : (tailState.results.items.length ? String(tailState.results.items.length) : ""),
    profiles: lockedCount ? "窗口未关" : staleCount ? `${staleCount} 待登录` : "",
  };
  Object.entries(counts).forEach(([key, value]) => {
    const badge = tabs.querySelector(`[data-workspace-count="${key}"]`);
    if (!badge) return;
    badge.textContent = value;
    badge.hidden = !value;
    badge.className = key === "profiles" && value ? "is-alert" : "";
    const button = tabs.querySelector(`[data-workspace-tab="${key}"]`);
    const option = tabs.querySelector(`[data-workspace-option="${key}"]`);
    if (button && option) option.textContent = `${button.firstChild.textContent.trim()}${value ? ` · ${value}` : ""}`;
  });
  if (typeof renderGlobalRunStatus === "function") {
    renderGlobalRunStatus(dashboardState.data.run_feedback?.progress || {});
  }
}
