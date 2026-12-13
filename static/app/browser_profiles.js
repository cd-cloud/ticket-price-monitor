import { fetchApi } from "./api.js";
import { dashboardState, browserProfileState } from "./store.js";
import { escapeHtml, notifyComplete, confirmAction } from "./common.js";
import { formatQueryTime, providerLabel } from "./dashboard.js";
import { updateWorkspaceTabs } from "./workspace.js";
export function ensureBrowserProfilePanel() {
  if (document.getElementById("browserProfilePanel")) return;
  const anchor = document.getElementById("tailDiscoveryPanel") || document.querySelector(".route-grid");
  if (!anchor) return;
  const panel = document.createElement("section");
  panel.id = "browserProfilePanel";
  panel.className = "panel browser-profile-panel";
  panel.innerHTML = `
    <div class="panel-head">
      <div>
        <h2>浏览器档案</h2>
        <p class="muted">管理各平台的 Chrome 登录状态。</p>
      </div>
      <button id="browserProfileRefreshBtn" class="ghost" type="button">刷新状态</button>
    </div>
    <div id="browserProfileSummary" class="profile-summary"></div>
    <div id="browserProfileList" class="profile-list"></div>
  `;
  anchor.insertAdjacentElement("afterend", panel);
  document.getElementById("browserProfileRefreshBtn")?.addEventListener("click", () => {
    fetchBrowserProfiles().catch((error) => {
      notifyComplete(error?.message || "读取浏览器档案失败", { kind: "warning", durationMs: 4200 });
    });
  });
  panel.addEventListener("click", async (event) => {
    const button = event.target.closest("button[data-profile-action]");
    if (!button) return;
    const provider = button.dataset.provider;
    const action = button.dataset.profileAction;
    const providerName = typeof providerLabel === "function" ? providerLabel(provider) : provider;
    try {
      if (action === "open") {
        await postBrowserProfileAction(provider, "open", { profile: button.dataset.profile || "selected" });
        notifyComplete("已打开 Chrome；完成登录后请先关闭该 Chrome 窗口再发起查询。", { durationMs: 5200 });
        await fetchBrowserProfiles();
        scheduleProfileLockPolling();
        return;
      } else if (action === "clean") {
        const ok = await confirmAction(
          `确定清理 ${providerName} 的站点数据、缓存和 Cookie？清理后需要重新登录。`,
          {
            title: "清理并重新登录",
            confirmText: "确认清理",
            danger: true,
          },
        );
        if (!ok) return;
        await postBrowserProfileAction(provider, "clean", {
          profile: button.dataset.profile || "selected",
        });
        notifyComplete("已清理站点数据，请重新登录");
      }
      await fetchBrowserProfiles();
    } catch (error) {
      notifyComplete(error.message || "浏览器档案操作失败", { kind: "warning", durationMs: 4200 });
    }
  });
}

export let profileLockPollTimer = null;
export let profileLockPollDeadline = 0;
export let profileLockWasSeen = false;

export function scheduleProfileLockPolling() {
  if (!profileLockPollDeadline) {
    profileLockPollDeadline = Date.now() + 5 * 60 * 1000;
    profileLockWasSeen = false;
  }
  window.clearTimeout(profileLockPollTimer);
  profileLockPollTimer = window.setTimeout(async () => {
    if (Date.now() > profileLockPollDeadline) {
      profileLockPollDeadline = 0;
      return;
    }
    if (document.hidden) {
      scheduleProfileLockPolling();
      return;
    }
    try {
      const hadLock = profileLockWasSeen;
      await fetchBrowserProfiles();
      const stillLocked = (browserProfileState.data.providers || []).some((item) => item.chrome_profile?.locked);
      if (stillLocked) {
        profileLockWasSeen = true;
      } else if (hadLock) {
        profileLockPollDeadline = 0;
        notifyComplete("已检测到 Chrome 窗口关闭，档案状态已更新");
        return;
      }
      scheduleProfileLockPolling();
    } catch {
      scheduleProfileLockPolling();
    }
  }, 3000);
}

export async function fetchBrowserProfiles() {
  const panel = document.getElementById("browserProfilePanel");
  if (!panel) return;
  const response = await fetchApi("/api/browser-profiles");
  const data = await response.json();
  if (!response.ok) {
    throw new Error(data.detail || "读取浏览器档案失败");
  }
  browserProfileState.data = data;
  renderBrowserProfiles(data);
  updateWorkspaceTabs();
}

export async function postBrowserProfileAction(provider, action, payload = {}) {
  const response = await fetchApi(`/api/browser-profiles/${encodeURIComponent(provider)}/${action}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const data = await response.json();
  if (!response.ok) {
    throw new Error(data.detail || "浏览器档案操作失败");
  }
  return data;
}

export function renderBrowserProfiles(data) {
  const summary = document.getElementById("browserProfileSummary");
  const list = document.getElementById("browserProfileList");
  if (!summary || !list) return;
  const providers = data.providers || [];
  const backend = data.default_backend === "chrome" ? "Chrome" : (data.default_backend || "-");
  const feizhuEnabled = typeof dashboardState !== "undefined" && (dashboardState.data?.provider_options || []).includes("feizhu");
  summary.innerHTML = `
    <div><span>默认浏览器</span><strong>${escapeHtml(backend)}</strong></div>
    <div><span>需登录平台</span><strong>${providers.filter((item) => item.chrome_enabled).length}</strong></div>
    ${feizhuEnabled ? '<p class="muted profile-feizhu-note">飞猪已启用：使用独立登录凭据，无需在此维护 Chrome 档案。</p>' : ""}
  `;
  list.innerHTML = providers.map(renderBrowserProfileCard).join("");
}

export function profileStateInfo(item) {
  const profile = item.chrome_profile || {};
  if (profile.locked) {
    return { label: "Chrome 打开中（请先关闭窗口）", tone: "warn", locked: true };
  }
  if (!profile.selected_exists) {
    return { label: "未准备", tone: "idle", locked: false };
  }
  if (!profile.selected_ok) {
    return { label: "需要重新登录", tone: "warn", locked: false };
  }
  return { label: "已就绪", tone: "ok", locked: false };
}

export function renderBrowserProfileCard(item) {
  const profile = item.chrome_profile || {};
  const activity = item.activity || {};
  const info = profileStateInfo(item);
  const displayName = typeof providerLabel === "function" ? providerLabel(item.provider) : item.provider;
  const formatTime = (val) => (val && typeof formatQueryTime === "function" ? formatQueryTime(val) : "");
  const activityItems = [
    ["最近成功", formatTime(activity.last_success_at)],
    ["最近验证", formatTime(activity.last_verification_at)],
    ["最近失败", formatTime(activity.last_failure_at)],
  ].filter(([, text]) => text);
  const activityHtml = activityItems.length
    ? `<div class="profile-activity">${activityItems.map(([label, text]) => `<span>${label}：${escapeHtml(text)}</span>`).join("")}</div>`
    : "";
  const cleanDisabled = !profile.selected_exists || info.locked ? "disabled" : "";
  return `
    <article class="profile-card ${info.locked ? "profile-card-locked" : ""}" data-provider="${escapeHtml(item.provider)}">
      <div class="profile-card-head">
        <h3>${escapeHtml(displayName)}</h3>
        <span class="profile-status ${info.tone}">${escapeHtml(info.label)}</span>
      </div>
      ${activityHtml}
      ${info.locked ? `<p class="profile-open-guide">Chrome 窗口仍在打开：请在该窗口完成登录后正常关闭窗口，页面会自动检测并更新状态。</p>` : ""}
      <div class="profile-actions">
        <button class="primary compact" type="button" data-profile-action="open" data-profile="selected" data-provider="${escapeHtml(item.provider)}">登录 / 打开浏览器</button>
        <button class="ghost compact" type="button" data-profile-action="clean" data-profile="selected" data-provider="${escapeHtml(item.provider)}" ${cleanDisabled}>清理并重新登录</button>
      </div>
      ${info.locked ? "" : '<p class="muted profile-lock-tip">完成登录后请先关闭 Chrome 窗口，再发起查询。</p>'}
    </article>
  `;
}
