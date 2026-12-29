import { fetchApi, responseErrorMessage } from "./api.js";
import { escapeHtml, notifyComplete, confirmAction } from "./common.js";

let settingsData = null;
let editingCredentialProvider = "";

export function ensureSettingsPanel() {
  if (document.getElementById("settingsPanel")) return;
  const anchor = document.getElementById("browserProfilePanel") || document.querySelector(".route-grid");
  if (!anchor) return;
  const panel = document.createElement("section");
  panel.id = "settingsPanel";
  panel.className = "panel settings-panel";
  panel.innerHTML = `
    <div class="panel-head">
      <div>
        <h2>设置</h2>
      </div>
      <button id="settingsRefreshBtn" class="ghost" type="button">重新读取设置</button>
    </div>
    <div class="settings-grid">
      <section class="settings-card" aria-labelledby="settingsNotifyTitle">
        <div class="settings-card-head">
          <h3 id="settingsNotifyTitle">降价与达标通知</h3>
        </div>
        <form id="notifyForm" class="settings-form">
          <label class="inline-toggle">
            <input id="notifyEnabledInput" type="checkbox" />
            <span>启用通知</span>
          </label>
          <label>
            Bark 推送地址（iPhone）
            <input id="notifyBarkInput" type="url" placeholder="https://api.day.app/你的Key/" autocomplete="off" />
          </label>
          <div id="notifyBarkStatus" class="settings-field-meta"></div>
          <label>
            自定义 Webhook（POST JSON）
            <input id="notifyWebhookInput" type="url" placeholder="https://…（可选）" autocomplete="off" />
          </label>
          <div id="notifyWebhookStatus" class="settings-field-meta"></div>
          <label id="notifyMacosRow" class="inline-toggle">
            <input id="notifyMacosInput" type="checkbox" />
            <span>同时发送 macOS 本机通知</span>
          </label>
          <div class="settings-inline-fields">
            <label class="inline-toggle">
              <input id="notifyTargetHitInput" type="checkbox" checked />
              <span>低于或达到目标价</span>
            </label>
            <label class="inline-toggle">
              <input id="notifyPriceDropInput" type="checkbox" checked />
              <span>单次降价达到</span>
            </label>
            <label class="settings-drop-input">
              <span class="sr-only">降价提醒金额阈值</span>
              <input id="notifyMinDropInput" type="number" min="0" max="100000" step="10" value="50" />
              <span>元</span>
            </label>
          </div>
          <div class="actions">
            <button id="saveNotificationsBtn" class="primary compact" type="button">保存通知设置</button>
            <button id="testNotificationBtn" class="ghost compact" type="button">发送测试通知</button>
          </div>
          <p id="notificationFeedback" class="settings-feedback" role="status" hidden></p>
        </form>
      </section>

      <section class="settings-card" aria-labelledby="settingsPlatformToggleTitle">
        <div class="settings-card-head">
          <h3 id="settingsPlatformToggleTitle">查询平台启用</h3>
        </div>
        <p class="muted settings-card-note">开关立即生效 · 停用后不查价也不提示登录</p>
        <div id="platformToggleList" class="platform-toggle-list">
          <span class="platform-chip-skeleton" aria-hidden="true"></span><span class="platform-chip-skeleton" aria-hidden="true"></span><span class="platform-chip-skeleton" aria-hidden="true"></span><span class="platform-chip-skeleton" aria-hidden="true"></span>
        </div>
      </section>

      <section class="settings-card" aria-labelledby="settingsCredentialsTitle">
        <div class="settings-card-head">
          <h3 id="settingsCredentialsTitle">平台凭据</h3>
          <span id="masterKeyBadge" class="status-badge idle">读取中</span>
        </div>
        <div id="masterKeyBlock" class="settings-master-key">
          <div class="master-key-skeleton" aria-hidden="true"><span class="sk-label-bar"></span><div class="master-key-skeleton-row"><span class="sk-input-bar"></span><span class="sk-btn-bar"></span></div></div>
        </div>
        <div id="credentialList" class="credential-list">
          <div class="credential-row-skeleton" aria-hidden="true"><div class="credential-info"><span class="sk-line w-title"></span><span class="sk-line w-sub"></span></div><span class="row-chevron">›</span></div>
          <div class="credential-row-skeleton" aria-hidden="true"><div class="credential-info"><span class="sk-line w-title"></span><span class="sk-line w-sub"></span></div><span class="row-chevron">›</span></div>
        </div>
      </section>

      <section class="settings-card" aria-labelledby="settingsRuntimeTitle">
        <div class="settings-card-head">
          <h3 id="settingsRuntimeTitle">运行与自启</h3>
          <span id="schedulerBadge" class="status-badge idle">调度器</span>
        </div>
        <div class="settings-form">
          <div class="settings-switch-row">
            <div>
              <strong>开机自启</strong>
              <p id="autostartHint" class="muted">登录这台 Mac 后自动在后台启动本机服务（127.0.0.1:8765）。</p>
            </div>
            <button id="autostartSwitch" class="auto-switch" type="button" role="switch" aria-checked="false" aria-label="开机自动启动控制台">
              <span class="auto-switch-track" aria-hidden="true"><span class="auto-switch-thumb"></span></span>
              <span class="auto-switch-label"></span>
            </button>
          </div>
          <details class="settings-secondary">
            <summary>路径信息</summary>
            <div id="runtimeInfoList" class="runtime-info-list"></div>
          </details>
        </div>
      </section>
    </div>
  `;
  anchor.insertAdjacentElement("afterend", panel);

  document.getElementById("settingsRefreshBtn")?.addEventListener("click", async () => {
    if (notifyFormDirty || masterKeyFormDirty || credentialFormDirty || editingCredentialProvider) {
      const ok = await confirmAction("有未保存的修改，重新读取将放弃这些修改。", { title: "放弃未保存修改", confirmText: "放弃修改" });
      if (!ok) return;
      editingCredentialProvider = "";
      notifyFormDirty = false;
      masterKeyFormDirty = false;
      credentialFormDirty = false;
    }
    fetchSettings(true).catch(() => {});
  });
  document.getElementById("saveNotificationsBtn")?.addEventListener("click", () => {
    saveNotifications().catch((error) => showSettingsError(error));
  });
  document.getElementById("testNotificationBtn")?.addEventListener("click", () => {
    testNotification().catch((error) => showSettingsError(error));
  });
  document.getElementById("autostartSwitch")?.addEventListener("click", () => {
    toggleAutostart().catch((error) => showSettingsError(error));
  });
  const trackDirty = (event) => {
    const target = event.target;
    if (!target || target.closest?.("#platformToggleList")) return;
    if (target.closest?.("#notifyForm")) notifyFormDirty = true;
    else if (target.closest?.("#masterKeyForm")) masterKeyFormDirty = true;
    else if (target.closest?.(".credential-edit-form")) credentialFormDirty = true;
  };
  panel.addEventListener("input", trackDirty);
  panel.addEventListener("change", trackDirty);
  panel.addEventListener("click", (event) => handleSettingsClick(event).catch((error) => showSettingsError(error)));
  panel.addEventListener("keydown", (event) => {
    const row = event.target?.closest?.("[data-credential-open]");
    if (row && event.target === row && (event.key === "Enter" || event.key === " ")) {
      event.preventDefault();
      openCredentialEditor(row.dataset.credentialOpen || "");
      return;
    }
    const target = event.target;
    if (event.key === "Enter" && target?.closest?.("#notifyForm") && target.tagName === "INPUT" && target.type !== "checkbox") {
      event.preventDefault();
      saveNotifications().catch((error) => showSettingsError(error));
    }
  });
  panel.addEventListener("submit", (event) => {
    event.preventDefault();
    handleSettingsSubmit(event).catch((error) => showSettingsError(error));
  });
}

function showSettingsError(error) {
  notifyComplete(error?.message || "设置操作失败", { kind: "warning", durationMs: 4200 });
}

let notifyFormDirty = false;
let masterKeyFormDirty = false;
let credentialFormDirty = false;
let notifySaving = false;

function renderSettingsLoadError() {
  const badge = document.getElementById("masterKeyBadge");
  if (badge) {
    badge.className = "status-badge warning";
    badge.textContent = "读取失败";
  }
  const masterBlock = document.getElementById("masterKeyBlock");
  if (masterBlock) masterBlock.innerHTML = '<p class="task-error-note">设置读取失败，请点击右上角「重新读取设置」重试。</p>';
  const toggleList = document.getElementById("platformToggleList");
  if (toggleList) toggleList.innerHTML = "";
  const credentialList = document.getElementById("credentialList");
  if (credentialList) credentialList.innerHTML = "";
}

export async function fetchSettings(announce = false, options = {}) {
  ensureSettingsPanel();
  const force = options?.force === true || announce;
  let response;
  try {
    response = await fetchApi("/api/settings");
  } catch (error) {
    if (!settingsData) renderSettingsLoadError();
    throw error;
  }
  if (!response.ok) {
    if (!settingsData) renderSettingsLoadError();
    throw new Error(await responseErrorMessage(response, "读取设置失败"));
  }
  settingsData = await response.json();
  renderPlatformToggles(settingsData.platforms || []);
  renderRuntime(settingsData.runtime || {}, settingsData.autostart || {});
  if (force || !notifyFormDirty) renderNotificationInputs(settingsData.notifications || {}, true);
  if (force || !masterKeyFormDirty) renderMasterKey(settingsData.master_key || {});
  if (force || !credentialFormDirty) renderCredentials(settingsData.credentials || [], settingsData.platforms);
  if (force) {
    notifyFormDirty = false;
    masterKeyFormDirty = false;
    credentialFormDirty = false;
  }
  if (announce) notifyComplete("设置状态已刷新");
  return settingsData;
}

function renderEndpointStatus(el, configured, masked, provider) {
  if (!el) return;
  if (!configured) {
    el.innerHTML = "";
    return;
  }
  el.innerHTML = `<span class="muted">已配置 <code>${escapeHtml(masked)}</code></span>
    <label class="inline-toggle settings-clear-toggle"><input type="checkbox" id="clear_${provider}_endpoint" />清除已保存地址</label>`;
}

export function renderSettings(data, { force = false } = {}) {
  renderNotificationInputs(data.notifications || {}, force);
  renderMasterKey(data.master_key || {});
  renderPlatformToggles(data.platforms || []);
  renderCredentials(data.credentials || [], data.platforms);
  renderRuntime(data.runtime || {}, data.autostart || {});
}

function renderNotificationInputs(notify, force = false) {
  const enabledInput = document.getElementById("notifyEnabledInput");
  if (enabledInput) enabledInput.checked = Boolean(notify.enabled);
  const macosInput = document.getElementById("notifyMacosInput");
  if (macosInput) {
    macosInput.checked = Boolean(notify.macos_notify);
    macosInput.disabled = !notify.macos_supported;
  }
  const targetInput = document.getElementById("notifyTargetHitInput");
  if (targetInput) targetInput.checked = notify.notify_target_hit !== false;
  const dropInput = document.getElementById("notifyPriceDropInput");
  if (dropInput) dropInput.checked = notify.notify_price_drop !== false;
  const minDropInput = document.getElementById("notifyMinDropInput");
  if (minDropInput && (force || document.activeElement !== minDropInput)) minDropInput.value = String(notify.min_drop_amount ?? 50);

  const barkInput = document.getElementById("notifyBarkInput");
  const webhookInput = document.getElementById("notifyWebhookInput");
  if (barkInput && (force || document.activeElement !== barkInput)) {
    barkInput.value = "";
    barkInput.placeholder = notify.bark_configured ? "已保存，输入新地址可替换" : "https://api.day.app/你的Key/";
  }
  if (webhookInput && (force || document.activeElement !== webhookInput)) {
    webhookInput.value = "";
    webhookInput.placeholder = notify.webhook_configured ? "已保存，输入新地址可替换" : "https://…（可选）";
  }
  renderEndpointStatus(document.getElementById("notifyBarkStatus"), notify.bark_configured, notify.bark_masked, "bark");
  renderEndpointStatus(document.getElementById("notifyWebhookStatus"), notify.webhook_configured, notify.webhook_masked, "webhook");
}

function renderPlatformToggles(platforms) {
  const list = document.getElementById("platformToggleList");
  if (!list) return;
  list.innerHTML = platforms.map((item) => `
    <button type="button" class="platform-chip ${item.enabled ? "is-on" : ""}" role="switch" aria-checked="${item.enabled ? "true" : "false"}" data-platform-name="${escapeHtml(item.name)}" ${item.has_handler === false ? "disabled" : ""}>
      <span class="platform-chip-dot" aria-hidden="true"></span>${escapeHtml(item.label)}
    </button>
  `).join("");
}

function renderMasterKey(masterKey) {
  const badge = document.getElementById("masterKeyBadge");
  const block = document.getElementById("masterKeyBlock");
  if (!badge || !block) return;
  const decryptable = masterKey.can_decrypt_credentials || !masterKey.credentials_file_exists;
  if (masterKey.configured && decryptable) {
    badge.className = "status-badge ok";
    badge.textContent = "主密钥已配置";
    block.innerHTML = `
      <details class="settings-secondary">
        <summary>更换主密钥（自动重加密已有凭据）</summary>
        <form id="masterKeyForm">
          <label class="settings-field-label" for="masterKeyInput">新主密钥（8–128 位）</label>
          <div class="settings-inline-form">
            <input id="masterKeyInput" type="password" minlength="8" maxlength="128" placeholder="输入新主密钥" autocomplete="new-password" required />
            <button class="ghost compact" type="submit">更新主密钥</button>
          </div>
        </form>
      </details>
    `;
  } else {
    badge.className = masterKey.configured ? "status-badge error" : "status-badge warning";
    badge.textContent = masterKey.configured ? "主密钥无法解密旧凭据" : "未设置主密钥";
    block.innerHTML = `
      <form id="masterKeyForm">
        <label class="settings-field-label" for="masterKeyInput">本机主密钥（8–128 位）</label>
        <div class="settings-inline-form">
          <input id="masterKeyInput" type="password" minlength="8" maxlength="128" placeholder="输入主密钥" autocomplete="new-password" required />
          <button class="primary compact" type="submit">保存主密钥</button>
        </div>
      </form>
    `;
  }
}

function renderCredentials(credentials, platforms) {
  const list = document.getElementById("credentialList");
  if (!list) return;
  const sourcePlatforms = platforms || settingsData?.platforms || [];
  const disabledNames = new Set(sourcePlatforms.filter((item) => !item.enabled).map((item) => item.name));
  list.innerHTML = credentials.filter((item) => !disabledNames.has(item.provider)).map((item) => {
    const editing = editingCredentialProvider === item.provider;
    if (item.kind === "cli") {
      const cliReady = Boolean(item.cli_installed ?? item.configured);
      return `
        <div class="credential-row">
          <div class="credential-info">
            <strong>${escapeHtml(item.label)}</strong>
            <span class="muted">${escapeHtml(item.detail || "")}</span>
          </div>
          <span class="status-badge ${cliReady ? "ok" : "warning"}">${cliReady ? "CLI 已就绪" : "CLI 未安装"}</span>
        </div>
      `;
    }
    if (item.kind === "api_key") {
      const keyText = item.configured
        ? `API Key ${item.key_masked}${item.sign_secret_configured ? " · 含签名密钥" : ""}${item.source === "env" ? "（来自环境变量）" : ""}`
        : item.cli_installed
          ? "未配置 API Key，当前为体验模式（返回条数受限）"
          : "未配置 API Key，且未找到 flyai-cli";
      const cliText = item.cli_installed
        ? `<span class="credential-cli-path" title="${escapeHtml(item.cli_command || "")}"><code>${escapeHtml(item.cli_command || "")}</code></span>`
        : `<span class="muted">可安装 @fly-ai/flyai-cli，或在下方指定可执行文件路径</span>`;
      const infoHtml = `
        <div class="credential-info">
          <div class="credential-title-line">
            <strong>${escapeHtml(item.label)}</strong>
            <span class="status-badge ${item.cli_installed ? "ok" : "warning"}">${item.cli_installed ? "CLI 已就绪" : "CLI 未安装"}</span>
          </div>
          <span class="muted">${escapeHtml(keyText)}</span>
          ${cliText}
        </div>
      `;
      const singleAction = !item.configured || item.source === "env";
      const editLabel = item.configured ? `修改${item.label} API Key` : `配置${item.label} API Key`;
      const rowHtml = !singleAction
        ? `
          <div class="credential-row">
            ${infoHtml}
            <div class="actions">
              <button type="button" class="ghost compact" data-credential-action="edit" data-provider="${escapeHtml(item.provider)}">更新 API Key</button>
              ${item.source !== "env" ? `<button type="button" class="ghost compact danger subtle-action" data-credential-action="delete" data-provider="${escapeHtml(item.provider)}">删除</button>` : ""}
            </div>
          </div>
        `
        : editing
          ? `<div class="credential-row">${infoHtml}</div>`
          : `<div class="credential-row credential-row-action" data-credential-open="${escapeHtml(item.provider)}" tabindex="0" role="button" aria-label="${escapeHtml(editLabel)}">${infoHtml}<span class="row-chevron" aria-hidden="true">›</span></div>`;
      return `${rowHtml}
        ${editing ? `
          <form class="credential-edit-form" data-provider="${escapeHtml(item.provider)}" data-kind="api_key">
            <label>API Key<input name="api_key" type="password" placeholder="${item.configured ? `已保存 ${escapeHtml(item.key_masked)}，输入新 Key 可替换` : "粘贴 FLYAI_API_KEY"}" maxlength="256" autocomplete="off" /></label>
            <label>签名密钥（可选）<input name="sign_secret" type="password" placeholder="${item.sign_secret_configured ? "已保存，输入新值可替换" : "可选，一般留空"}" maxlength="256" autocomplete="off" /></label>
            <details class="settings-secondary">
              <summary>CLI 路径（${item.cli_installed ? "已自动识别" : "未识别，可手动指定"}）</summary>
              <label>CLI 路径<input name="cli_path" type="text" value="${escapeHtml(item.cli_path || "")}" placeholder="留空自动查找（或填 flyai 完整路径）" maxlength="500" autocomplete="off" /></label>
              <label class="inline-toggle settings-clear-toggle"><input type="checkbox" name="clear_cli_path" />清除自定义路径，恢复自动查找</label>
            </details>
            <div class="actions">
              <button type="submit" class="primary compact">保存 API Key</button>
              <button type="button" class="ghost compact" data-credential-action="cancel">取消</button>
            </div>
          </form>
        ` : ""}
      `;
    }
    const sourceText = item.source === "env" ? "来自 .env 环境变量" : item.username_masked ? `账号 ${item.username_masked}` : "未保存账号密码";
    const infoHtml = `
        <div class="credential-info">
          <strong>${escapeHtml(item.label)}</strong>
          <span class="muted">${escapeHtml(sourceText)}</span>
        </div>
      `;
    const singleAction = !item.configured || item.source === "env";
    const editLabel = item.configured ? `修改${item.label}账号密码` : `填写${item.label}账号密码`;
    const rowHtml = !singleAction
      ? `
        <div class="credential-row">
          ${infoHtml}
          <div class="actions">
            <button type="button" class="ghost compact" data-credential-action="edit" data-provider="${escapeHtml(item.provider)}">修改账号密码</button>
            ${item.source !== "env" ? `<button type="button" class="ghost compact danger subtle-action" data-credential-action="delete" data-provider="${escapeHtml(item.provider)}">删除</button>` : ""}
          </div>
        </div>
      `
      : editing
        ? `<div class="credential-row">${infoHtml}</div>`
        : `<div class="credential-row credential-row-action" data-credential-open="${escapeHtml(item.provider)}" tabindex="0" role="button" aria-label="${escapeHtml(editLabel)}">${infoHtml}<span class="row-chevron" aria-hidden="true">›</span></div>`;
    return `${rowHtml}
      ${editing ? `
        <form class="credential-edit-form" data-provider="${escapeHtml(item.provider)}">
          <label>登录账号<input name="username" placeholder="手机号 / 邮箱 / 账号" maxlength="200" autocomplete="off" required /></label>
          <label>登录密码<input name="password" type="password" placeholder="密码（保存后不回显）" maxlength="200" autocomplete="new-password" required /></label>
          <div class="actions">
            <button type="submit" class="primary compact">保存账号密码</button>
            <button type="button" class="ghost compact" data-credential-action="cancel">取消</button>
          </div>
        </form>
      ` : ""}
    `;
  }).join("");
}

function renderRuntime(runtime, autostart) {
  const badge = document.getElementById("schedulerBadge");
  if (badge) {
    badge.className = `status-badge ${runtime.scheduler_running ? "ok" : "warning"}`;
    badge.textContent = runtime.scheduler_running ? "自动调度运行中" : "调度器未运行";
  }
  const switchBtn = document.getElementById("autostartSwitch");
  const hint = document.getElementById("autostartHint");
  if (switchBtn) {
    const on = Boolean(autostart.installed);
    switchBtn.classList.toggle("is-on", on);
    switchBtn.setAttribute("aria-checked", String(on));
    switchBtn.disabled = !autostart.supported;
  }
  if (hint) {
    hint.textContent = !autostart.supported
      ? "当前系统仅支持手动运行 main.py serve-ui。"
      : autostart.installed
        ? `已启用开机自启（${autostart.running ? "服务已加载" : "下次登录生效"}），监听 127.0.0.1:8765。`
        : "登录这台 Mac 后自动在后台启动本机服务（127.0.0.1:8765）。";
  }
  const list = document.getElementById("runtimeInfoList");
  if (list) {
    list.innerHTML = `
      <div><span>时区</span><code>${escapeHtml(runtime.timezone || "Asia/Shanghai")}</code></div>
      <div><span>配置文件</span><code>${escapeHtml(runtime.config_path || "")}</code></div>
      <div><span>数据库</span><code>${escapeHtml(runtime.database_path || "")}</code></div>
    `;
  }
}

export function buildNotificationPayload() {
  return {
    enabled: Boolean(document.getElementById("notifyEnabledInput")?.checked),
    bark_url: document.getElementById("notifyBarkInput")?.value?.trim() || "",
    webhook_url: document.getElementById("notifyWebhookInput")?.value?.trim() || "",
    clear_bark: Boolean(document.getElementById("clear_bark_endpoint")?.checked),
    clear_webhook: Boolean(document.getElementById("clear_webhook_endpoint")?.checked),
    macos_notify: Boolean(document.getElementById("notifyMacosInput")?.checked),
    notify_target_hit: Boolean(document.getElementById("notifyTargetHitInput")?.checked),
    notify_price_drop: Boolean(document.getElementById("notifyPriceDropInput")?.checked),
    min_drop_amount: Number(document.getElementById("notifyMinDropInput")?.value || 50),
  };
}

async function saveNotifications() {
  if (notifySaving) return;
  notifySaving = true;
  const button = document.getElementById("saveNotificationsBtn");
  if (button) button.disabled = true;
  try {
    const response = await fetchApi("/api/settings/notifications", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(buildNotificationPayload()),
    });
    if (!response.ok) throw new Error(await responseErrorMessage(response, "保存通知设置失败"));
    const data = await response.json();
    if (settingsData) settingsData.notifications = data.notifications;
    notifyFormDirty = false;
    renderNotificationInputs(data.notifications || {}, true);
    const feedback = document.getElementById("notificationFeedback");
    if (feedback) {
      feedback.hidden = false;
      feedback.textContent = "通知设置已保存。";
    }
    notifyComplete("通知设置已保存");
  } finally {
    notifySaving = false;
    if (button) button.disabled = false;
  }
}

async function testNotification() {
  if (notifyFormDirty) {
    notifyComplete("请先保存通知设置，再发送测试通知", { kind: "warning" });
    return;
  }
  const button = document.getElementById("testNotificationBtn");
  const feedback = document.getElementById("notificationFeedback");
  if (button) button.disabled = true;
  try {
    const response = await fetchApi("/api/settings/notifications/test", { method: "POST" });
    if (!response.ok) throw new Error(await responseErrorMessage(response, "发送测试通知失败"));
    const result = await response.json();
    if (feedback) feedback.hidden = false;
    if (result.sent?.length) {
      const names = { bark: "Bark", webhook: "Webhook", macos: "macOS" };
      const okText = `测试通知已发送至：${result.sent.map((item) => names[item] || item).join("、")}`;
      if (feedback) feedback.textContent = result.errors?.length ? `${okText}；${result.errors.join("；")}` : okText;
      notifyComplete(okText);
    } else {
      const message = result.errors?.join("；") || "未发送通知";
      if (feedback) feedback.textContent = message;
      notifyComplete(message, { kind: "warning", durationMs: 4200 });
    }
  } finally {
    if (button) button.disabled = false;
  }
}

async function toggleAutostart() {
  const button = document.getElementById("autostartSwitch");
  if (!button || button.disabled) return;
  const next = button.getAttribute("aria-checked") !== "true";
  button.disabled = true;
  try {
    const response = await fetchApi("/api/settings/autostart", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled: next }),
    });
    if (!response.ok) throw new Error(await responseErrorMessage(response, "更新开机自启失败"));
    const data = await response.json();
    if (settingsData) settingsData.autostart = data.autostart;
    renderRuntime(settingsData?.runtime || {}, data.autostart);
    notifyComplete(next ? "已开启开机自启，控制台将在登录后自动运行" : "已关闭开机自启");
  } finally {
    button.disabled = !settingsData?.autostart?.supported;
  }
}

function openCredentialEditor(provider) {
  if (!provider) return;
  editingCredentialProvider = provider;
  credentialFormDirty = false;
  renderCredentials(settingsData?.credentials || []);
  const escapedProvider = typeof CSS !== "undefined" && typeof CSS.escape === "function" ? CSS.escape(provider) : provider;
  const selector = `.credential-edit-form[data-provider="${escapedProvider}"] input`;
  const input = document.getElementById("credentialList")?.querySelector?.(selector) || document.querySelector?.(selector);
  input?.focus?.({ preventScroll: true });
}

async function handleSettingsClick(event) {
  const platformBtn = event.target.closest("button[data-platform-name]");
  if (platformBtn) {
    const name = platformBtn.dataset.platformName || "";
    const enabled = platformBtn.getAttribute("aria-checked") !== "true";
    platformBtn.disabled = true;
    try {
      const response = await fetchApi("/api/settings/platforms", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ provider: name, enabled }),
      });
      if (!response.ok) throw new Error(await responseErrorMessage(response, "更新平台开关失败"));
      const data = await response.json();
      if (settingsData) settingsData.platforms = data.platforms;
      renderPlatformToggles(data.platforms || []);
      if (!credentialFormDirty) renderCredentials(settingsData?.credentials || []);
      const label = (data.platforms.find((item) => item.name === name) || {}).label || name;
      notifyComplete(`${label}已${enabled ? "启用" : "停用"}`);
      const { fetchDashboard } = await import("./dashboard.js");
      await fetchDashboard().catch(() => {});
      const { fetchBrowserProfiles, loginGuideState, renderLoginGuideBanner } = await import("./browser_profiles.js");
      if (!enabled && loginGuideState.awaitingProvider === name) loginGuideState.awaitingProvider = "";
      await fetchBrowserProfiles().catch(() => {});
      renderLoginGuideBanner();
      const { syncProviderCapabilities } = await import("./route_form.js");
      syncProviderCapabilities();
    } finally {
      platformBtn.disabled = false;
    }
    return;
  }
  const rowOpen = event.target.closest("[data-credential-open]");
  if (rowOpen && !event.target.closest("button, input, select, a")) {
    openCredentialEditor(rowOpen.dataset.credentialOpen || "");
    return;
  }
  const button = event.target.closest("button[data-credential-action]");
  if (!button) return;
  const action = button.dataset.credentialAction;
  if (action === "edit") {
    openCredentialEditor(button.dataset.provider || "");
  } else if (action === "cancel") {
    const cancelledProvider = button.dataset.provider || editingCredentialProvider || "";
    editingCredentialProvider = "";
    credentialFormDirty = false;
    renderCredentials(settingsData?.credentials || []);
    const escapedProvider = typeof CSS !== "undefined" && typeof CSS.escape === "function" ? CSS.escape(cancelledProvider) : cancelledProvider;
    const list = document.getElementById("credentialList");
    const focusTarget = list?.querySelector?.(`[data-credential-open="${escapedProvider}"]`)
      || list?.querySelector?.(`button[data-credential-action="edit"][data-provider="${escapedProvider}"]`);
    focusTarget?.focus?.({ preventScroll: true });
  } else if (action === "delete") {
    const provider = button.dataset.provider || "";
    const label = (settingsData?.credentials || []).find((item) => item.provider === provider)?.label || provider;
    const ok = await confirmAction(`删除后需重新填写 ${label} 凭据才能使用该账号查询。`, {
      title: "删除平台凭据",
      confirmText: "删除",
      danger: true,
    });
    if (!ok) return;
    const response = await fetchApi(`/api/settings/credentials/${encodeURIComponent(provider)}`, { method: "DELETE" });
    if (!response.ok) throw new Error(await responseErrorMessage(response, "删除凭据失败"));
    const data = await response.json();
    if (settingsData) settingsData.credentials = data.credentials;
    editingCredentialProvider = "";
    credentialFormDirty = false;
    renderCredentials(data.credentials);
    notifyComplete("已删除平台凭据");
  }
}

async function handleSettingsSubmit(event) {
  const form = event.target;
  if (form.id === "notifyForm") {
    await saveNotifications();
    return;
  }
  if (form.id === "masterKeyForm") {
    const input = document.getElementById("masterKeyInput");
    const passphrase = input?.value || "";
    const submitBtn = form.querySelector("button[type='submit']");
    if (submitBtn) submitBtn.disabled = true;
    try {
      const response = await fetchApi("/api/settings/master-key", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ passphrase }),
      });
      if (!response.ok) throw new Error(await responseErrorMessage(response, "保存主密钥失败"));
      if (input) input.value = "";
      masterKeyFormDirty = false;
      await fetchSettings(false);
      notifyComplete("主密钥已保存");
    } finally {
      if (submitBtn) submitBtn.disabled = false;
    }
    return;
  }
  const provider = form.dataset?.provider;
  if (provider && form.classList.contains("credential-edit-form") && form.dataset.kind === "api_key") {
    const apiKey = form.querySelector("[name='api_key']")?.value?.trim() || "";
    const signSecret = form.querySelector("[name='sign_secret']")?.value?.trim() || "";
    const cliPathInput = form.querySelector("[name='cli_path']");
    const cliPath = cliPathInput ? cliPathInput.value.trim() : null;
    const clearCliPath = Boolean(form.querySelector("[name='clear_cli_path']")?.checked);
    const currentCliPath = ((settingsData?.credentials || []).find((item) => item.provider === provider)?.cli_path) || "";
    const cliPathUnchanged = (cliPath || "") === currentCliPath;
    if (!apiKey && !signSecret && !clearCliPath && cliPathUnchanged) {
      notifyComplete("请粘贴 API Key 或修改配置后再保存", { kind: "warning", durationMs: 3600 });
      return;
    }
    const submitBtn = form.querySelector("button[type='submit']");
    if (submitBtn) submitBtn.disabled = true;
    try {
      const response = await fetchApi("/api/settings/feizhu", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ api_key: apiKey, sign_secret: signSecret, cli_path: cliPath, clear_cli_path: clearCliPath }),
      });
      if (!response.ok) throw new Error(await responseErrorMessage(response, "保存飞猪 API 配置失败"));
      const data = await response.json();
      editingCredentialProvider = "";
      credentialFormDirty = false;
      if (settingsData) settingsData.credentials = data.credentials;
      renderCredentials(data.credentials);
      notifyComplete("飞猪 API 配置已加密保存");
    } finally {
      if (submitBtn) submitBtn.disabled = false;
    }
    return;
  }
  if (provider && form.classList.contains("credential-edit-form")) {
    const username = form.querySelector("[name='username']")?.value?.trim() || "";
    const password = form.querySelector("[name='password']")?.value || "";
    const submitBtn = form.querySelector("button[type='submit']");
    if (submitBtn) submitBtn.disabled = true;
    try {
      const response = await fetchApi("/api/settings/credentials", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ provider, username, password }),
      });
      if (!response.ok) throw new Error(await responseErrorMessage(response, "保存凭据失败"));
      const data = await response.json();
      editingCredentialProvider = "";
      credentialFormDirty = false;
      if (settingsData) settingsData.credentials = data.credentials;
      renderCredentials(data.credentials);
      notifyComplete("平台凭据已加密保存");
    } finally {
      if (submitBtn) submitBtn.disabled = false;
    }
  }
}
