import { enhanceAirportInputs } from "./airport_ui.js";
import { responseErrorMessage, fetchApi } from "./app/api.js";
import { dashboardState, workspaceState, tailState } from "./app/store.js";
import { notifyComplete, confirmAction } from "./app/common.js";
import { renderRouteExpansionPreview, addSegmentRow, renderSegmentRows, renumberSegments, syncRouteFormRequirements, syncRouteFormVisibility, formatDateInputValue, syncRoundTripDateBounds, syncProviderCapabilities, syncRouteResetButton, syncRouteTypeMode, syncAirportInputDisplays, resetRouteForm, fillRouteForm, fillRouteGroupForm, submitRouteForm, deleteRoute, deleteRouteGroup, runRouteGroup, toggleAutoQuery, toggleGroupAutoQuery, runSingleRoute, setTripMode, syncTripModeUI, applyQuickDepartureDate, swapRouteAirports } from "./app/route_form.js";
import { showTaskDetail, toggleTaskGroupExpanded, renderTasks, fetchDashboard, renderLogLines, fetchLog, runAction, runAsyncQuery, scheduleDashboardPolling, handleAirchinaMonitorAction } from "./app/dashboard.js";
import { fetchBrowserProfiles } from "./app/browser_profiles.js";
import { tailBusy, initializeTailWorkspace, showTailError } from "./app/tail_jobs.js";
import { renderTailResults } from "./app/tail_results.js";
import { organizeDashboardLayout, setWorkspaceTab } from "./app/workspace.js";
export function handleUiError(error, fallback = "操作失败") {
  console.error(error);
  notifyComplete(error?.message || fallback, { kind: "warning", durationMs: 5200 });
}

function confirmDeleteRoute(label, count = 1) {
  const message = count > 1
    ? `${label}（关联 ${count} 个平台监控行一并移除），历史快照保留。`
    : `${label} 的监控配置将移除，历史快照保留。`;
  return confirmAction(message, { title: "删除航线", confirmText: "删除", danger: true });
}

function confirmDeleteRouteGroup() {
  return confirmAction("组内全部候选航线将移除，历史快照保留在本地。", {
    title: "删除整组航线",
    confirmText: "删除",
    danger: true,
  });
}

(() => {
  const exportMenu = document.querySelector(".export-menu");
  if (!exportMenu) return;
  exportMenu.addEventListener("click", (event) => {
    if (event.target.closest(".export-menu-body button, .export-menu-body a")) {
      exportMenu.open = false;
    }
  });
  document.addEventListener("pointerdown", (event) => {
    if (exportMenu.open && !exportMenu.contains(event.target)) exportMenu.open = false;
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && exportMenu.open) {
      exportMenu.open = false;
      exportMenu.querySelector("summary")?.focus();
    }
  });
})();

document.getElementById("logoutBtn")?.addEventListener("click", async () => {
  try {
    const response = await fetchApi("/api/session/logout", { method: "POST" });
    if (!response.ok) {
      throw new Error(await responseErrorMessage(response, "退出登录失败"));
    }
    window.location.replace("/");
  } catch (error) {
    handleUiError(error, "退出登录失败");
  }
});

document.getElementById("runAllBtn")?.addEventListener("click", () => {
  runAsyncQuery("/api/run-once", "已开始查询全部航线", "启动全部查询失败")
    .catch((error) => handleUiError(error, "启动全部查询失败"));
});
document.getElementById("cancelRunBtn")?.addEventListener("click", async () => {
  const btn = document.getElementById("cancelRunBtn");
  if (btn) btn.disabled = true;
  try {
    const response = await fetchApi("/api/run-once/cancel", { method: "POST" });
    if (!response.ok) {
      throw new Error(await responseErrorMessage(response, "中止查询失败"));
    }
    const data = await response.json().catch(() => ({}));
    if (data.cancelling) {
      notifyComplete(data.message || "已发送停止信号，将尽快中止当前及剩余查询");
    } else {
      notifyComplete(data.message || "当前没有正在运行的普通查询", { kind: "warning", durationMs: 4200 });
    }
    scheduleDashboardPolling(800);
  } catch (error) {
    handleUiError(error, "中止查询失败");
    if (btn) btn.disabled = false;
  }
});
document.getElementById("reloadBtn")?.addEventListener("click", async () => {
  const btn = document.getElementById("reloadBtn");
  btn.dataset.busy = "true";
  btn.disabled = true;
  const original = btn.textContent;
  btn.textContent = "刷新中…";
  try {
    await fetchDashboard();
    await fetchLog();
    notifyComplete("本地数据已刷新");
  } catch (error) {
    handleUiError(error, "刷新本地数据失败");
  } finally {
    delete btn.dataset.busy;
    btn.disabled = false;
    btn.textContent = original;
  }
});
document.getElementById("reloadLogBtn")?.addEventListener("click", fetchLog);
document.getElementById("logFilterInput")?.addEventListener("input", renderLogLines);
document.getElementById("logErrorOnlyInput")?.addEventListener("change", renderLogLines);
document.getElementById("resetRouteBtn").addEventListener("click", resetRouteForm);
document.getElementById("savedGoTasksBtn")?.addEventListener("click", () => {
  document.getElementById("routeSavedNextSteps").hidden = true;
  setWorkspaceTab("tasks");
});
document.getElementById("savedPrepareProfilesBtn")?.addEventListener("click", () => {
  document.getElementById("routeSavedNextSteps").hidden = true;
  setWorkspaceTab("profiles");
});
document.querySelector("#dashboardOverviewDetails > summary")?.addEventListener("click", () => {
  const details = document.getElementById("dashboardOverviewDetails");
  if (details) details.dataset.userToggled = "true";
});
document.getElementById("cancelEditRouteBtn")?.addEventListener("click", resetRouteForm);
document.getElementById("routeForm").addEventListener("submit", (event) => {
  submitRouteForm(event).catch((error) => handleUiError(error, "保存航线失败"));
});
document.getElementById("routeForm").addEventListener("input", syncRouteResetButton);
document.getElementById("routeForm").addEventListener("change", syncRouteResetButton);
document.getElementById("routeTypeSelect").addEventListener("change", syncRouteTypeMode);
document.querySelectorAll("[data-trip-mode]").forEach((btn) => {
  btn.addEventListener("click", () => setTripMode(btn.dataset.tripMode));
});
document.querySelectorAll("[data-date-offset]").forEach((btn) => {
  btn.addEventListener("click", () => applyQuickDepartureDate(btn.dataset.dateOffset));
});
document.getElementById("swapAirportsBtn")?.addEventListener("click", swapRouteAirports);
document.getElementById("departureDateInput").addEventListener("change", () => {
  syncRoundTripDateBounds("departure");
  syncProviderCapabilities();
});
document.getElementById("returnDateInput").addEventListener("change", () => {
  syncTripModeUI();
  syncRoundTripDateBounds("return");
  syncProviderCapabilities();
});
document.getElementById("returnDateInput").addEventListener("input", () => {
  syncTripModeUI();
  syncRoundTripDateBounds("return");
  syncProviderCapabilities();
});
document.getElementById("passengersInput").addEventListener("input", syncProviderCapabilities);
document.getElementById("transferPolicySelect").addEventListener("change", syncProviderCapabilities);
document.getElementById("airlinesInput").addEventListener("input", syncProviderCapabilities);
document.getElementById("originInput").addEventListener("input", syncProviderCapabilities);
document.getElementById("originInput").addEventListener("change", syncProviderCapabilities);
document.getElementById("destinationInput").addEventListener("input", syncProviderCapabilities);
document.getElementById("destinationInput").addEventListener("change", syncProviderCapabilities);
document.getElementById("providerCheckboxes")?.addEventListener("change", syncProviderCapabilities);
document.getElementById("addSegmentBtn").addEventListener("click", () => addSegmentRow({}));
document.getElementById("routeGroupEnabled").addEventListener("change", () => {
  syncRouteFormVisibility();
  syncRouteFormRequirements();
  syncProviderCapabilities();
  renderRouteExpansionPreview();
});
document.getElementById("routeGroupLabelInput").addEventListener("input", renderRouteExpansionPreview);
document.getElementById("originOptionsInput").addEventListener("input", () => {
  renderRouteExpansionPreview();
  syncProviderCapabilities();
});
document.getElementById("destinationOptionsInput").addEventListener("input", () => {
  renderRouteExpansionPreview();
  syncProviderCapabilities();
});
document.getElementById("expansionModeSelect").addEventListener("change", renderRouteExpansionPreview);
document.getElementById("segmentRows").addEventListener("click", (event) => {
  const button = event.target.closest(".segment-remove");
  if (!button || button.disabled) return;
  button.closest(".segment-row").remove();
  renumberSegments();
  renderRouteExpansionPreview();
});
document.getElementById("segmentRows").addEventListener("input", renderRouteExpansionPreview);
document.getElementById("providerFilter").addEventListener("change", () => renderTasks(dashboardState.data.tasks || []));
document.getElementById("cabinFilter").addEventListener("change", () => renderTasks(dashboardState.data.tasks || []));
document.getElementById("routeSearchInput").addEventListener("input", () => renderTasks(dashboardState.data.tasks || []));
document.getElementById("clearTaskFiltersBtn")?.addEventListener("click", () => {
  const p = document.getElementById("providerFilter");
  const c = document.getElementById("cabinFilter");
  const s = document.getElementById("routeSearchInput");
  if (p) p.value = "";
  if (c) c.value = "";
  if (s) s.value = "";
  dashboardState.activeTaskView = "all";
  renderTasks(dashboardState.data.tasks || []);
  s?.focus();
});
document.getElementById("airchinaGateBanner")?.addEventListener("click", async (event) => {
  const button = event.target.closest("button[data-airchina-banner-action]");
  if (!button) return;
  const action = button.dataset.airchinaBannerAction;
  if (action === "open-workspace") {
    button.disabled = true;
    try {
      await handleAirchinaMonitorAction("airchina-recover", "");
    } catch (error) {
      handleUiError(error, "打开国航恢复窗口失败");
    } finally {
      button.disabled = false;
    }
    return;
  }
  if (action === "resume-policy") {
    const ok = await confirmAction(
      "解除本地暂停不会自动提交查询；请先确认已在浏览器完成人工检查。",
      { title: "解除国航查询暂停", confirmText: "解除暂停" },
    );
    if (!ok) return;
    button.disabled = true;
    try {
      const response = await fetchApi("/api/experiments/airchina/policy/resume", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ confirmed: true }),
      });
      if (!response.ok) {
        throw new Error(await responseErrorMessage(response, "解除国航暂停失败"));
      }
      await fetchDashboard();
      notifyComplete("已解除国航查询暂停");
    } catch (error) {
      handleUiError(error, "解除国航暂停失败");
      button.disabled = false;
    }
  }
});
document.getElementById("taskTableBody").addEventListener("click", async (event) => {
  const button = event.target.closest("button[data-task-action]");
  if (!button) return;
  const action = button.dataset.taskAction;
  if (action === "airchina-recover") {
    event.preventDefault();
    button.disabled = true;
    try {
      await handleAirchinaMonitorAction("airchina-recover", button.dataset.key || "");
    } catch (error) {
      handleUiError(error, "打开国航恢复窗口失败");
    } finally {
      button.disabled = false;
    }
    return;
  }
  if (action === "open-airchina-tools") {
    setWorkspaceTab("experiments");
    return;
  }
  if (action === "goto-routes") {
    setWorkspaceTab("routes");
    return;
  }
  if (action === "show-detail") {
    showTaskDetail(button.dataset.key, button.dataset.provider);
    return;
  }
  if (action === "edit-route") {
    fillRouteForm(button.dataset.key);
    return;
  }
  if (action === "edit-group") {
    fillRouteGroupForm(button.dataset.groupId);
    return;
  }
  if (action === "toggle-auto") {
    button.disabled = true;
    try {
      await toggleAutoQuery(button.dataset.key, button.dataset.enabled !== "true");
    } catch (error) {
      handleUiError(error, "更新自动查询失败");
      button.disabled = false;
    }
    return;
  }
  if (action === "toggle-group-expand") {
    toggleTaskGroupExpanded(button.dataset.groupKey);
    return;
  }
  if (action === "airchina-resume-retry") {
    event.preventDefault();
    button.disabled = true;
    try {
      const policy = dashboardState.data?.airchina_query_policy || {};
      if (policy.paused && policy.pause_reason && policy.pause_reason !== "rate_limited") {
        handleUiError(new Error("国航当前处于非限流暂停，请先在顶部「国航查询保护」横幅中确认检查后再解除"), "国航当前处于非限流暂停");
        await fetchDashboard().catch(() => {});
        return;
      }
      if (policy.paused) {
        const response = await fetchApi("/api/experiments/airchina/policy/resume", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ confirmed: true }),
        });
        if (!response.ok) {
          throw new Error(await responseErrorMessage(response, "解除限流暂停失败"));
        }
      }
      await runSingleRoute(button.dataset.key || "", "airchina");
    } catch (error) {
      handleUiError(error, "解除限流暂停并重查失败");
      await fetchDashboard().catch(() => {});
    } finally {
      button.disabled = false;
    }
    return;
  }
  if (action === "run-route") {
    button.disabled = true;
    try {
      await runSingleRoute(button.dataset.key, button.dataset.provider);
    } catch (error) {
      handleUiError(error, "查询此航线失败");
    } finally {
      button.disabled = false;
    }
    return;
  }
  if (action === "run-group") {
    button.disabled = true;
    try {
      await runRouteGroup(button.dataset.groupId, button.dataset.provider || "");
    } catch (error) {
      handleUiError(error, "查询航线组失败");
    } finally {
      button.disabled = false;
    }
    return;
  }
  if (action === "delete-route") {
    const info = (dashboardState.data.routes || []).find(r => r.route_key === button.dataset.key);
    const label = info ? `${info.origin || ""} → ${info.destination || ""}` : "该航线";
    const count = Array.isArray(info?.providers) ? info.providers.length : 1;
    const ok = await confirmDeleteRoute(label, count);
    if (!ok) return;
    button.disabled = true;
    try {
      await deleteRoute(button.dataset.key);
      document.getElementById("routeFormHeading")?.focus({ preventScroll: true });
    } catch (error) {
      handleUiError(error, "删除航线失败");
      button.disabled = false;
    }
    return;
  }
  if (action === "delete-group") {
    const ok = await confirmDeleteRouteGroup();
    if (!ok) return;
    button.disabled = true;
    try {
      await deleteRouteGroup(button.dataset.groupId);
    } catch (error) {
      handleUiError(error, "删除航线组失败");
      button.disabled = false;
    }
  }
});
document.getElementById("routeList").addEventListener("click", async (event) => {
  const button = event.target.closest("button[data-action]");
  if (!button) return;
  const action = button.dataset.action;
  const routeKey = button.dataset.key;
  if (action === "edit") {
    fillRouteForm(routeKey);
    return;
  }
  if (action === "run-route") {
    button.disabled = true;
    try {
      await runSingleRoute(routeKey, "");
    } catch (error) {
      handleUiError(error, "查询此航线失败");
    } finally {
      button.disabled = false;
    }
    return;
  }
  if (action === "edit-group") {
    fillRouteGroupForm(button.dataset.groupId);
    return;
  }
  if (action === "goto-profiles") {
    setWorkspaceTab("profiles");
    return;
  }
  if (action === "fill-example") {
    resetRouteForm();
    const sampleDay = new Date();
    sampleDay.setDate(sampleDay.getDate() + 14);
    document.getElementById("originInput").value = "北京 (PEK)";
    document.getElementById("destinationInput").value = "上海 (SHA)";
    document.getElementById("departureDateInput").value = formatDateInputValue(sampleDay);
    document.getElementById("returnDateInput").value = "";
    syncAirportInputDisplays();
    syncRouteTypeMode();
    notifyComplete("已填入单程示例航线，可直接修改后点击「保存航线」");
    return;
  }
  if (action === "delete") {
    const info = (dashboardState.data.routes || []).find(r => r.route_key === routeKey);
    const label = info ? `${info.origin || ""} → ${info.destination || ""}` : "该航线";
    const ok = await confirmDeleteRoute(label, 1);
    if (!ok) return;
    button.disabled = true;
    try {
      await deleteRoute(routeKey);
      document.getElementById("routeFormHeading")?.focus({ preventScroll: true });
    } catch (error) {
      handleUiError(error, "删除航线失败");
      button.disabled = false;
    }
    return;
  }
  if (action === "delete-group") {
    const ok = await confirmDeleteRouteGroup();
    if (!ok) return;
    button.disabled = true;
    try {
      await deleteRouteGroup(button.dataset.groupId);
    } catch (error) {
      handleUiError(error, "删除航线组失败");
      button.disabled = false;
    }
    return;
  }
  if (action === "run-group") {
    button.disabled = true;
    try {
      await runRouteGroup(button.dataset.groupId, button.dataset.provider || "");
    } catch (error) {
      handleUiError(error, "查询航线组失败");
    } finally {
      button.disabled = false;
    }
    return;
  }
  if (action === "toggle-auto") {
    button.disabled = true;
    try {
      await toggleAutoQuery(routeKey, button.dataset.enabled !== "true");
    } catch (error) {
      handleUiError(error, "更新自动查询失败");
    } finally {
      button.disabled = false;
    }
    return;
  }
  if (action === "toggle-group-auto") {
    button.disabled = true;
    try {
      await toggleGroupAutoQuery(button.dataset.groupId, button.dataset.enabled !== "true");
    } catch (error) {
      handleUiError(error, "更新整组自动查询失败");
    } finally {
      button.disabled = false;
    }
  }
});

document.addEventListener("visibilitychange", () => {
  if (!document.hidden) {
    scheduleDashboardPolling(300);
  }
});

organizeDashboardLayout();
enhanceAirportInputs(document);
renderSegmentRows();
syncRouteTypeMode();
initializeTailWorkspace().catch(error => showTailError(error.message));
fetchBrowserProfiles().catch(() => {});
fetchDashboard().then(() => scheduleDashboardPolling(3000));
// Expiry is a clock-based UI state, not a new platform query.
setInterval(() => {
  if (!document.hidden && workspaceState.activeTab === "tail" && tailState.results.loaded && !tailBusy()) {
    renderTailResults(tailState.results.items);
  }
}, 60000);

import("./airchina_experiment.js").catch((error) => console.error("airchina workspace init failed", error));
