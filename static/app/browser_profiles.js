function ensureBrowserProfilePanel() {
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
        <p class="muted">管理 Chrome 持久登录态、备用档案和最近验证状态。</p>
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
        notifyComplete("已打开 Chrome 档案；完成登录后请先关闭该 Chrome 窗口再发起查询。", { durationMs: 5200 });
        await fetchBrowserProfiles();
        scheduleProfileLockPolling();
        return;
      } else if (action === "switch") {
        await postBrowserProfileAction(provider, "switch", { profile: button.dataset.profile || "primary" });
        notifyComplete(button.dataset.profile === "recovery" ? "已切到 recovery 档案" : "已切回主档案");
      } else if (action === "reset-recovery") {
        const ok = await confirmAction(
          `确定重置 ${providerName} 的 recovery 档案？这会删除备用 Chrome 档案里的登录态和缓存。`,
          { title: "重置 recovery 档案", confirmText: "确认重置", danger: true },
        );
        if (!ok) return;
        await postBrowserProfileAction(provider, "reset-recovery", {});
        notifyComplete("已重置 recovery 档案");
      } else if (action === "clean") {
        const switchToRecovery = button.dataset.switchRecovery === "true";
        const targetText = button.dataset.profile === "primary" ? "主档案" : "当前档案";
        const message = switchToRecovery
          ? `确定清理 ${providerName} ${targetText}的站点数据，并切到 recovery 档案？`
          : `确定清理 ${providerName} ${targetText}的站点数据、缓存和 Cookie？`;
        const ok = await confirmAction(message, {
          title: "清理浏览器档案",
          confirmText: "确认清理",
          danger: true,
        });
        if (!ok) return;
        await postBrowserProfileAction(provider, "clean", {
          profile: button.dataset.profile || "selected",
          switch_to_recovery: switchToRecovery,
        });
        notifyComplete(switchToRecovery ? "已清理并切到 recovery 档案" : "已清理 Chrome 档案污染");
      }
      await fetchBrowserProfiles();
    } catch (error) {
      notifyComplete(error.message || "浏览器档案操作失败", { kind: "warning", durationMs: 4200 });
    }
  });
}

let profileLockPollTimer = null;

function scheduleProfileLockPolling() {
  window.clearTimeout(profileLockPollTimer);
  profileLockPollTimer = window.setTimeout(async () => {
    const wasLocked = (browserProfileState.data.providers || []).some((item) => item.chrome_profile?.locked);
    if (!wasLocked || document.hidden) {
      if (wasLocked) scheduleProfileLockPolling();
      return;
    }
    try {
      await fetchBrowserProfiles();
      const stillLocked = (browserProfileState.data.providers || []).some((item) => item.chrome_profile?.locked);
      if (stillLocked) {
        scheduleProfileLockPolling();
      } else {
        notifyComplete("已检测到 Chrome 窗口关闭，档案状态已更新");
      }
    } catch {
      scheduleProfileLockPolling();
    }
  }, 3000);
}

async function fetchBrowserProfiles() {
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

async function postBrowserProfileAction(provider, action, payload = {}) {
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

function renderBrowserProfiles(data) {
  const summary = document.getElementById("browserProfileSummary");
  const list = document.getElementById("browserProfileList");
  if (!summary || !list) return;
  const providers = data.providers || [];
  summary.innerHTML = `
    <div><span>默认浏览器</span><strong>${escapeHtml(data.default_backend || "-")}</strong></div>
    <div><span>失败回退浏览器</span><strong>${escapeHtml((data.fallbacks || []).join(" -> ") || "-")}</strong></div>
    <div><span>Chrome 档案数</span><strong>${providers.filter((item) => item.chrome_enabled).length}</strong></div>
    <div><span>说明</span><strong>飞猪使用官方 CLI 凭据，无需在此维护浏览器登录态</strong></div>
  `;
  list.innerHTML = providers.map(renderBrowserProfileCard).join("");
}

function profileStateInfo(item) {
  const profile = item.chrome_profile || {};
  const selected = profile.selected_profile_name || profile.profile_name || "-";
  const isRecovery = String(selected).includes("recovery");
  if (profile.locked) {
    return { label: "Chrome 打开中（请先关闭窗口）", tone: "warn", locked: true, isRecovery };
  }
  if (!profile.selected_exists) {
    return { label: "未准备（尚未创建档案）", tone: "idle", locked: false, isRecovery };
  }
  if (!profile.selected_ok) {
    return { label: "档案异常，需检查", tone: "warn", locked: false, isRecovery };
  }
  return {
    label: isRecovery ? "备用档案可用（当前使用）" : "主档案可用（当前使用）",
    tone: "ok",
    locked: false,
    isRecovery,
  };
}

function renderBrowserProfileCard(item) {
  const profile = item.chrome_profile || {};
  const activity = item.activity || {};
  const selected = profile.selected_profile_name || profile.profile_name || "-";
  const info = profileStateInfo(item);
  const isAirChina = item.provider === "airchina";
  const displayName = typeof providerLabel === "function" ? `${providerLabel(item.provider)} (${item.provider})` : item.provider;
  const formatTime = (val) => (val && typeof formatQueryTime === "function" ? formatQueryTime(val) : val || "-");
  const profiles = (profile.profiles || []).map((entry) => `
    <div class="profile-row ${entry.name === selected ? "active" : ""}">
      <div>
        <strong>${escapeHtml(entry.name)}</strong>
        <span>${!entry.exists ? "未创建" : entry.ok ? "可用" : escapeHtml(entry.reason || "异常")}</span>
      </div>
      <code title="${escapeHtml(entry.path || "")}">${escapeHtml(entry.path || "")}</code>
    </div>
  `).join("");
  const recoveryActions = isAirChina
    ? ""
    : `
        <button class="ghost compact" type="button" data-profile-action="open" data-profile="primary" data-provider="${escapeHtml(item.provider)}">打开主档案</button>
        <button class="ghost compact" type="button" data-profile-action="switch" data-profile="primary" data-provider="${escapeHtml(item.provider)}">切回主档案</button>
        <button class="ghost compact" type="button" data-profile-action="switch" data-profile="recovery" data-provider="${escapeHtml(item.provider)}">切到 recovery</button>
        <button class="ghost compact" type="button" data-profile-action="clean" data-profile="primary" data-switch-recovery="true" data-provider="${escapeHtml(item.provider)}">清主档并切 recovery</button>
        <button class="ghost compact danger" type="button" data-profile-action="reset-recovery" data-provider="${escapeHtml(item.provider)}">重置 recovery</button>
      `;
  return `
    <article class="profile-card ${info.locked ? "profile-card-locked" : ""}" data-provider="${escapeHtml(item.provider)}">
      <div class="profile-card-head">
        <div>
          <h3>${escapeHtml(displayName)}</h3>
          <p>查询浏览器顺序：${escapeHtml((item.backend_order || []).join(" -> "))}</p>
        </div>
        <span class="profile-status ${info.tone}">${escapeHtml(info.label)}</span>
      </div>
      <div class="profile-activity">
        <span>最近成功：${escapeHtml(formatTime(activity.last_success_at))}</span>
        <span>最近验证：${escapeHtml(formatTime(activity.last_verification_at))}</span>
        <span>最近失败：${escapeHtml(formatTime(activity.last_failure_at))}</span>
      </div>
      ${info.locked ? `<p class="profile-open-guide">该项目 Chrome 窗口仍在打开：请在此窗口完成登录后关闭整个 Chrome 窗口，页面会自动检测并更新状态。</p>` : ""}
      <div class="profile-actions">
        <button class="primary compact" type="button" data-profile-action="open" data-profile="selected" data-provider="${escapeHtml(item.provider)}">登录 / 打开浏览器</button>
        <button class="ghost compact" type="button" data-profile-action="clean" data-profile="selected" data-provider="${escapeHtml(item.provider)}">清理缓存与站点数据</button>
      </div>
      <p class="muted profile-lock-tip">${isAirChina ? "国航固定使用主档案，不会自动切换 recovery。打开 Chrome 登录后请先正常关闭窗口再查询。" : "打开 Chrome 维护登录态后，请先关闭该窗口再发起查询，避免文件锁冲突。"}</p>
      <details class="profile-advanced">
        <summary>高级维护与诊断路径</summary>
        <div class="profile-kpis">
          <div><span>当前档案</span><strong>${escapeHtml(selected)}</strong></div>
          <div><span>档案模式</span><strong>${info.isRecovery ? "Recovery（备用）" : "Primary（主档案）"}</strong></div>
          <div><span>本地会话文件</span><strong>${item.storage_state_exists ? "已保存" : "未生成（使用持久档案）"}</strong></div>
        </div>
        <div class="profile-actions">${recoveryActions}</div>
        <div class="profile-path"><span>当前路径</span><code title="${escapeHtml(profile.selected_profile_path || profile.profile_path || "")}">${escapeHtml(profile.selected_profile_path || profile.profile_path || "")}</code></div>
        <div class="profile-rows">${profiles}</div>
      </details>
    </article>
  `;
}
