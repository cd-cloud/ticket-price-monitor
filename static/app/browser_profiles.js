import { fetchApi } from "./api.js";
import { dashboardState, browserProfileState, tailState } from "./store.js";
import { escapeHtml, notifyComplete, confirmAction } from "./common.js";
import { formatQueryTime, providerLabel } from "./dashboard.js";
import { updateWorkspaceTabs, setWorkspaceTab } from "./workspace.js";

const LOGIN_PROVIDER_LABELS = { ctrip: "携程", airchina: "国航", priceline: "Priceline" };

export const loginGuideState = {
  awaitingProvider: "",
  dismissedSignature: "",
  resolvedProvider: "",
  resolvedBlockedAt: "",
  stepsExpanded: false,
};

export function isLoginBlockError(text) {
  const value = String(text || "").toLowerCase();
  return value.includes("ctrip login overlay") || value.includes("携程要求登录") || value.includes("login required");
}

export function airchinaIssueKind(text) {
  const value = String(text || "").trim();
  if (!value) return "";
  if (!value.includes("国航") && !/^airchina(?:\b|[:：])/i.test(value)) return "";
  if (/限流|暂停|访问受限|432/.test(value)) return "gate";
  if (/验证|滑块|乘机提示|提示待确认|待确认|确认提示|确认后重试|结果已过期/.test(value)) return "verify";
  if (/登录/.test(value)) return "login";
  return "";
}

export function loginErrorActionHtml(text, provider = "ctrip") {
  if (!isLoginBlockError(text)) return "";
  const label = LOGIN_PROVIDER_LABELS[provider] || provider;
  return ` <button type="button" class="ghost compact login-inline-btn" data-login-provider="${escapeHtml(provider)}">去登录${escapeHtml(label)}</button>`;
}

function isAirchinaMonitorRecoveryBannerOpenInDom() {
  try {
    if (typeof document === "undefined" || typeof document.getElementById !== "function") return false;
    const banner = document.getElementById("airchinaMonitorRecoveryBanner");
    return Boolean(banner && !banner.hidden);
  } catch (_error) {
    return false;
  }
}

export function resolveLoginGuide({
  hints = [],
  profiles = [],
  tasks = [],
  recentFailures = [],
  tailJob = null,
  awaitingProvider = "",
  dismissedSignature = "",
  resolvedProvider = "",
  resolvedBlockedAt = "",
  enabledProviders = null,
} = {}) {
  const candidates = [];
  for (const provider of ["ctrip", "airchina", "priceline"]) {
    if (Array.isArray(enabledProviders) && !enabledProviders.includes(provider)) continue;
    const profile = profiles.find((item) => item.provider === provider) || null;
    const hint = hints.find((item) => item.provider === provider && item.needs_login) || null;
    if (!profile && !hint && awaitingProvider !== provider) continue;
    if (profile && (profile.chrome_enabled === false || profile.login_state === "disabled")) continue;
    const label = LOGIN_PROVIDER_LABELS[provider] || provider;
    const blockedAt = String(hint?.blocked_at || profile?.login_blocked_at || "");
    const taskBlocked = tasks.some((task) => task.provider === provider && isLoginBlockError(task.last_error));
    const runBlocked = recentFailures.some((item) => item.provider === provider && isLoginBlockError(item.error));
    let kind = hint?.kind || profile?.login_state || "";
    if (resolvedProvider === provider && kind === "login_required" && blockedAt === resolvedBlockedAt && !taskBlocked && !runBlocked) {
      kind = profile?.chrome_profile?.selected_ok ? "ready" : "missing";
    }
    if ((taskBlocked || runBlocked) && kind !== "locked") kind = "login_required";
    if (tailJob && provider === "ctrip" && resolvedProvider !== provider) {
      const children = tailJob.result?.children || tailJob.progress?.children || [];
      const childBlocked = children.some((child) => child.provider === provider && isLoginBlockError(child.error));
      if ((childBlocked || (tailJob.payload?.provider === provider && isLoginBlockError(tailJob.error))) && kind !== "locked") {
        kind = "login_required";
      }
    }
    const hasActivity = Boolean(
      hint?.has_activity || profile?.has_activity || tasks.some((task) => task.provider === provider),
    );
    const activeSessionKind = String(profile?.active_session_kind || "");
    const nonManualAirchinaSession = provider === "airchina"
      && ["formal_query", "experiment", "monitor_verify"].includes(activeSessionKind);
    if (nonManualAirchinaSession) continue;
    if (provider === "airchina" && isAirchinaMonitorRecoveryBannerOpenInDom()) continue;
    const locked = kind === "locked" || Boolean(profile?.chrome_profile?.locked);
    if (awaitingProvider === provider) {
      if (!locked && kind === "ready") continue;
      candidates.push({ provider, label, mode: "waiting", kind: locked ? "locked" : "waiting", blockedAt });
      continue;
    }
    if (locked) {
      candidates.push({ provider, label, mode: "waiting", kind: "locked", blockedAt });
      continue;
    }
    if (kind === "login_required" || kind === "broken" || (kind === "missing" && hasActivity)) {
      candidates.push({ provider, label, mode: "action", kind, blockedAt });
    }
  }
  if (!candidates.length) return null;
  candidates.sort((a, b) => (a.mode === b.mode ? 0 : a.mode === "waiting" ? -1 : 1));
  const chosen = candidates[0];
  const signature = `${chosen.provider}:${chosen.mode}:${chosen.kind}:${chosen.blockedAt}`;
  if (dismissedSignature === signature && (chosen.mode === "action" || (chosen.mode === "waiting" && chosen.kind !== "locked"))) return null;
  const isAirchina = chosen.provider === "airchina";
  const titles = {
    login_required: isAirchina ? `${chosen.label}需要验证或检查会话` : `${chosen.label}需要重新登录`,
    broken: `${chosen.label}浏览器档案异常`,
    missing: isAirchina ? `${chosen.label}尚未准备浏览器档案` : `${chosen.label}尚未登录`,
  };
  const descriptions = {
    login_required: isAirchina
      ? `检测到${chosen.label}查询被验证拦截，可打开国航浏览器检查会话或完成验证：`
      : `检测到${chosen.label}查询被登录验证拦截，按下面 3 步完成一次登录即可恢复查价：`,
    broken: `当前保存的${chosen.label}浏览器档案不可用，按下面 3 步重新准备即可：`,
    missing: isAirchina
      ? `当前运行环境还没有${chosen.label}的浏览器档案目录，可先打开国航浏览器准备一次：`
      : `当前运行环境还没有${chosen.label}的浏览器登录档案，按下面 3 步在新环境完成一次登录即可：`,
  };
  return {
    ...chosen,
    signature,
    title: chosen.mode === "waiting"
      ? (isAirchina ? "国航浏览器窗口已打开，等待检查/验证" : `${chosen.label}登录窗口已打开，等待完成登录`)
      : (titles[chosen.kind] || (isAirchina ? `${chosen.label}需要验证或检查会话` : `${chosen.label}需要登录`)),
    description: chosen.mode === "waiting"
      ? (isAirchina
        ? "国航浏览器窗口保持开启中；完成页面内验证或提示确认后可关闭窗口或刷新状态，页面会自动更新会话状态。"
        : "在弹出的 Chrome 窗口完成扫码或短信登录，确认能正常看到机票页面后直接关闭该窗口，页面会在几秒内自动检测并恢复，无需重启服务。")
      : (descriptions[chosen.kind] || ""),
  };
}

export function ensureLoginGuideBanner() {
  if (typeof document === "undefined" || document.getElementById("loginGuideBanner")) return;
  const tabs = document.getElementById("workspaceTabs");
  if (!tabs) return;
  const banner = document.createElement("section");
  banner.id = "loginGuideBanner";
  banner.className = "login-guide-banner";
  banner.setAttribute("role", "status");
  banner.setAttribute("aria-live", "polite");
  banner.hidden = true;
  tabs.insertAdjacentElement("afterend", banner);
  document.addEventListener("click", (event) => {
    const inline = event.target.closest?.("[data-login-provider]");
    const guideBtn = event.target.closest?.("[data-login-guide-action]");
    if (!inline && !guideBtn) return;
    const action = guideBtn?.dataset.loginGuideAction || "open";
    const provider = inline?.dataset.loginProvider || guideBtn?.dataset.provider || "ctrip";
    if (action === "open") {
      startProviderLogin(provider).catch((error) => {
        notifyComplete(error?.message || "打开登录窗口失败", { kind: "warning", durationMs: 4600 });
      });
    } else if (action === "toggle-steps") {
      loginGuideState.stepsExpanded = !loginGuideState.stepsExpanded;
      renderLoginGuideBanner();
    } else if (action === "refresh") {
      const refreshProvider = guideBtn?.dataset.provider || inline?.dataset.provider || loginGuideState.awaitingProvider || "";
      fetchBrowserProfiles().then(() => {
        const guide = currentLoginGuide();
        if (!guide) {
          const label = LOGIN_PROVIDER_LABELS[refreshProvider] || "";
          notifyComplete(label ? `${label}登录档案已就绪，可以开始查询了` : "登录档案状态已刷新");
        } else if (guide.mode === "waiting") {
          notifyComplete("仍在等待登录：完成登录后请关闭 Chrome 窗口", { kind: "warning", durationMs: 4000 });
        }
      }).catch(() => {});
    } else if (action === "profiles") {
      setWorkspaceTab("profiles");
    } else if (action === "dismiss") {
      const guide = currentLoginGuide();
      if (guide) loginGuideState.dismissedSignature = guide.signature;
      renderLoginGuideBanner();
    }
  });
}

function knownEnabledProviders() {
  const data = dashboardState.data || {};
  if (data.provider_registry && Object.keys(data.provider_registry).length) {
    return (data.provider_options || []).filter(Boolean);
  }
  if (Array.isArray(data.provider_options) && (data.tasks || data.routes || data.run_feedback)) {
    return data.provider_options.filter(Boolean);
  }
  return null;
}

export function currentLoginGuide() {
  return resolveLoginGuide({
    hints: dashboardState.data.session_hints || [],
    profiles: browserProfileState.data.providers || [],
    tasks: dashboardState.data.tasks || [],
    recentFailures: dashboardState.data.run_feedback?.progress?.recent_failures || [],
    tailJob: tailState?.job?.selected || null,
    awaitingProvider: loginGuideState.awaitingProvider,
    dismissedSignature: loginGuideState.dismissedSignature,
    resolvedProvider: loginGuideState.resolvedProvider,
    resolvedBlockedAt: loginGuideState.resolvedBlockedAt,
    enabledProviders: knownEnabledProviders(),
  });
}

export function renderLoginGuideBanner() {
  const banner = document.getElementById("loginGuideBanner");
  if (!banner) return;
  const guide = currentLoginGuide();
  if (!guide) {
    if (loginGuideState.awaitingProvider) {
      const pendingProvider = loginGuideState.awaitingProvider;
      const enabled = knownEnabledProviders();
      loginGuideState.awaitingProvider = "";
      if (!Array.isArray(enabled) || enabled.includes(pendingProvider)) {
        const label = LOGIN_PROVIDER_LABELS[pendingProvider] || pendingProvider;
        notifyComplete(`${label}登录档案已就绪，可以开始查询了`);
      }
    }
    banner.hidden = true;
    banner.innerHTML = "";
    return;
  }
  const waiting = guide.mode === "waiting";
  banner.dataset.mode = guide.mode;
  banner.dataset.provider = guide.provider;
  banner.classList.toggle("is-expanded", Boolean(loginGuideState.stepsExpanded));
  banner.hidden = false;
  const iconSvg = waiting
    ? '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg>'
    : '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="8" cy="15" r="4"/><path d="m11 12 8-8 2 2-2 2 2 2-3 3-2-2-3 3"/></svg>';
  const isAirchina = guide.provider === "airchina";
  const stepsHtml = isAirchina
    ? `<li><span>1</span>点击「打开国航浏览器」</li>
       <li><span>2</span>在窗口内完成安全验证或提示确认</li>
       <li><span>3</span>手动打开的窗口用完后可关闭，再刷新状态</li>`
    : `<li><span>1</span>点击「立即登录${escapeHtml(guide.label)}」</li>
       <li><span>2</span>在新弹出的 Chrome 窗口扫码 / 短信登录</li>
       <li><span>3</span>关闭该窗口，页面自动恢复</li>`;
  const waitingDesc = isAirchina
    ? "手动打开的 Chrome 窗口保持开启中；完成页面内验证后可关闭窗口或刷新状态。"
    : "在弹出的 Chrome 窗口完成扫码或短信登录，确认能正常看到机票页面后直接关闭该窗口，页面会在几秒内自动检测并恢复，无需重启服务。";
  banner.innerHTML = `
    <div class="login-guide-icon" aria-hidden="true">${iconSvg}</div>
    <div class="login-guide-body">
      <strong>${escapeHtml(guide.title)}</strong>
      <div class="login-guide-collapsible">
        <p>${escapeHtml(waiting ? waitingDesc : guide.description)}</p>
        ${waiting ? "" : `<ol class="login-guide-steps">${stepsHtml}</ol>`}
      </div>
    </div>
    <div class="login-guide-actions">
      ${waiting ? "" : `<button type="button" class="ghost compact login-guide-expand-btn" data-login-guide-action="toggle-steps" aria-expanded="${loginGuideState.stepsExpanded ? "true" : "false"}">${loginGuideState.stepsExpanded ? "收起步骤" : "操作步骤"}</button>`}
      ${waiting
        ? `<button type="button" class="secondary compact" data-login-guide-action="refresh" data-provider="${escapeHtml(guide.provider)}">我已完成，刷新状态</button>
           <button type="button" class="ghost compact" data-login-guide-action="open" data-provider="${escapeHtml(guide.provider)}">重新打开窗口</button>
           <button type="button" class="ghost compact subtle-action" data-login-guide-action="dismiss" aria-label="收起登录提示">收起</button>`
        : `<button type="button" class="secondary compact" data-login-guide-action="open" data-provider="${escapeHtml(guide.provider)}">${isAirchina ? "打开国航浏览器" : `立即登录${escapeHtml(guide.label)}`}</button>
           <button type="button" class="ghost compact" data-login-guide-action="profiles">浏览器档案</button>
           <button type="button" class="ghost compact subtle-action" data-login-guide-action="dismiss" aria-label="暂时收起登录提示">收起</button>`}
    </div>
  `;
  if (waiting) scheduleProfileLockPolling();
}

export async function startProviderLogin(provider = "ctrip") {
  loginGuideState.awaitingProvider = provider;
  loginGuideState.dismissedSignature = "";
  renderLoginGuideBanner();
  try {
    await postBrowserProfileAction(provider, "open", { profile: "selected" });
  } catch (error) {
    loginGuideState.awaitingProvider = "";
    profileLockPollDeadline = 0;
    if (typeof window !== "undefined") window.clearTimeout(profileLockPollTimer);
    await fetchBrowserProfiles().catch(() => {});
    renderLoginGuideBanner();
    throw error;
  }
  await fetchBrowserProfiles().catch(() => {});
  renderLoginGuideBanner();
  scheduleProfileLockPolling();
}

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
        <p class="muted">管理各平台的 Chrome 档案与浏览器会话状态。</p>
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
        notifyComplete(provider === "airchina"
          ? "已打开国航浏览器；可在窗口内完成安全验证或检查会话。"
          : "已打开 Chrome；完成登录后请先关闭该 Chrome 窗口再发起查询。", { durationMs: 5200 });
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
      const awaiting = loginGuideState.awaitingProvider;
      await fetchBrowserProfiles();
      const providers = browserProfileState.data.providers || [];
      const stillLocked = providers.some((item) => item.chrome_profile?.locked);
      if (awaiting && !stillLocked) {
        const target = providers.find((item) => item.provider === awaiting);
        if (target?.chrome_profile?.selected_ok) {
          loginGuideState.resolvedProvider = awaiting;
          loginGuideState.resolvedBlockedAt = String(target.login_blocked_at || "");
          loginGuideState.awaitingProvider = "";
        }
      }
      if (stillLocked) {
        profileLockWasSeen = true;
      } else if (hadLock) {
        profileLockPollDeadline = 0;
        notifyComplete("已检测到 Chrome 窗口关闭，档案状态已更新");
        renderLoginGuideBanner();
        return;
      }
      renderLoginGuideBanner();
      scheduleProfileLockPolling();
    } catch {
      scheduleProfileLockPolling();
    }
  }, 3000);
}

export async function fetchBrowserProfiles() {
  const response = await fetchApi("/api/browser-profiles");
  const data = await response.json();
  if (!response.ok) {
    throw new Error(data.detail || "读取浏览器档案失败");
  }
  browserProfileState.data = data;
  renderBrowserProfiles(data);
  renderLoginGuideBanner();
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
  const isAirchina = item.provider === "airchina";
  if (item.login_state === "disabled" || item.chrome_enabled === false) {
    return { label: "平台未启用", tone: "idle", locked: false };
  }
  const activeKind = String(item.active_session_kind || "");
  const activeKindLabels = {
    formal_query: "自动查询运行中",
    monitor_verify: "验证恢复窗口打开中",
    experiment: "实验会话窗口打开中",
    manual_profile: "手动窗口打开中",
  };
  if (activeKind && activeKind !== "none" && activeKindLabels[activeKind]) {
    return { label: activeKindLabels[activeKind], tone: "warn", locked: true };
  }
  if (profile.locked || item.login_state === "locked") {
    return { label: isAirchina ? "浏览器窗口占用中" : "Chrome 打开中（请先关闭窗口）", tone: "warn", locked: true };
  }
  if (item.login_state === "login_required") {
    return { label: isAirchina ? "需验证或检查会话" : "登录已失效，需重新登录", tone: "warn", locked: false };
  }
  if (!profile.selected_exists) {
    return { label: item.has_activity ? (isAirchina ? "切换部署后需检查会话" : "切换部署后待登录") : "未准备", tone: item.has_activity ? "warn" : "idle", locked: false };
  }
  if (!profile.selected_ok) {
    return { label: isAirchina ? "需检查会话档案" : "需要重新登录", tone: "warn", locked: false };
  }
  return { label: isAirchina ? "会话档案就绪" : "已就绪", tone: "ok", locked: false };
}

export function renderBrowserProfileCard(item) {
  const profile = item.chrome_profile || {};
  const activity = item.activity || {};
  const info = profileStateInfo(item);
  const isAirchina = item.provider === "airchina";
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
  const activeKind = String(item.active_session_kind || "");
  const windowOwnerHtml = item.window_owner_label
    ? `<p class="profile-window-owner muted">当前窗口：${escapeHtml(item.window_owner_label)}</p>`
    : "";
  let lockGuideHtml = "";
  if (info.locked) {
    if (isAirchina && activeKind === "formal_query") {
      lockGuideHtml = '<p class="profile-open-guide">国航自动查询正在使用该窗口，请勿关闭浏览器；查询完成后窗口会释放。</p>';
    } else if (isAirchina && activeKind === "monitor_verify") {
      lockGuideHtml = '<p class="profile-open-guide">国航验证恢复窗口已打开：请在窗口内完成验证或提示确认后，回页面恢复横幅点击「继续查询」，无需关闭窗口。</p>';
    } else if (isAirchina && activeKind === "experiment") {
      lockGuideHtml = '<p class="profile-open-guide">国航实验会话正在使用该窗口，请到「国航官网」标签页查看或结束会话。</p>';
    } else {
      lockGuideHtml = `<p class="profile-open-guide">${isAirchina
        ? "国航浏览器窗口当前处于打开/占用状态：手动打开的窗口用完后可正常关闭，自动或验证窗口请勿直接关闭。"
        : "Chrome 窗口仍在打开：请在该窗口完成登录后正常关闭窗口，页面会自动检测并更新状态。"}</p>`;
    }
  }
  const statusLabel = isAirchina ? "会话/验证状态" : "登录状态";
  const openLabel = isAirchina ? "打开国航浏览器" : "登录 / 打开浏览器";
  const cleanLabel = isAirchina ? "清理档案数据" : "清理并重新登录";
  return `
    <article class="profile-card ${info.locked ? "profile-card-locked" : ""}" data-provider="${escapeHtml(item.provider)}">
      <div class="profile-card-head">
        <h3>${escapeHtml(displayName)}</h3>
        <div class="profile-status-wrap"><span class="profile-status-label muted">${statusLabel}</span><span class="profile-status ${info.tone}">${escapeHtml(info.label)}</span></div>
      </div>
      ${windowOwnerHtml}
      ${activityHtml}
      ${item.login_state === "disabled" ? '<p class="muted profile-open-guide">该平台当前已停用，可在「设置 → 查询平台启用」中开启。</p>' : ""}
      ${lockGuideHtml}
      <div class="profile-actions">
        <button class="primary compact" type="button" data-profile-action="open" data-profile="selected" data-provider="${escapeHtml(item.provider)}" ${item.login_state === "disabled" ? "disabled" : ""}>${openLabel}</button>
        <button class="ghost compact" type="button" data-profile-action="clean" data-profile="selected" data-provider="${escapeHtml(item.provider)}" ${item.login_state === "disabled" ? "disabled" : cleanDisabled}>${cleanLabel}</button>
      </div>
      ${item.login_state === "disabled" ? "" : isAirchina
        ? '<p class="muted profile-lock-tip">国航公开查价无需账号密码，验证通过即可查询</p>'
        : info.locked ? "" : '<p class="muted profile-lock-tip">完成登录后请先关闭 Chrome 窗口，再发起查询。</p>'}
    </article>
  `;
}
