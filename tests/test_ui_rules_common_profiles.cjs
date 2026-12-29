const test = require('node:test');
const assert = require('node:assert/strict');
const { createEsmContext } = require('./esm_ui_harness.cjs');

function camelCaseDataKey(name) {
  return name.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
}

function parseAttributes(raw) {
  const out = {};
  const re = /([^\s=/>]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?/g;
  let m;
  while ((m = re.exec(raw || ''))) {
    out[m[1]] = m[2] ?? m[3] ?? m[4] ?? '';
  }
  return out;
}

function matchesCompound(el, compound) {
  if (!el || !el.tagName) return false;
  const tagMatch = compound.match(/^[a-zA-Z0-9]+|^\*/);
  if (tagMatch && tagMatch[0] !== '*' && el.tagName !== tagMatch[0].toUpperCase()) return false;
  const idMatches = [...compound.matchAll(/#([\w-]+)/g)];
  for (const m of idMatches) if (el.id !== m[1]) return false;
  const clsMatches = [...compound.matchAll(/\.([\w-]+)/g)];
  for (const m of clsMatches) {
    if (!String(el.className || '').split(/\s+/).includes(m[1])) return false;
  }
  const attrMatches = [...compound.matchAll(/\[([^\]=\s]+)(?:="([^"]*)"|='([^']*)'|=([^\]]+))?\]/g)];
  for (const m of attrMatches) {
    const attr = m[1];
    const val = m[2] ?? m[3] ?? m[4];
    if (attr === 'hidden') {
      if (val === undefined && !el.hidden) return false;
      continue;
    }
    const isData = attr.startsWith('data-');
    const present = isData
      ? Object.hasOwn(el.dataset, camelCaseDataKey(attr))
      : (attr in el.attributes || attr === 'disabled' && el.disabled);
    if (!present) return false;
    if (val !== undefined) {
      const actual = isData ? el.dataset[camelCaseDataKey(attr)] : el.getAttribute(attr);
      if (String(actual) !== val) return false;
    }
  }
  return true;
}

function matchesSelector(el, selector) {
  return String(selector || '').split(',').some((part) => {
    const parts = part.trim().split(/\s+/).filter(Boolean);
    if (!parts.length) return false;
    if (!matchesCompound(el, parts[parts.length - 1])) return false;
    let node = el.parentElement || el.parentNode;
    let idx = parts.length - 2;
    while (idx >= 0 && node) {
      if (matchesCompound(node, parts[idx])) idx -= 1;
      node = node.parentElement || node.parentNode;
    }
    return idx < 0;
  });
}

function decodeEntities(text) {
  return String(text || '')
    .replaceAll('&quot;', '"')
    .replaceAll('&#039;', "'")
    .replaceAll('&lt;', '<')
    .replaceAll('&gt;', '>')
    .replaceAll('&amp;', '&');
}

function makeDom({ seedIds = [], withBody = true } = {}) {
  const registry = new Map();
  class FakeElement {
    constructor(tag, doc) {
      this.tagName = String(tag || 'div').toUpperCase();
      this._doc = doc;
      this._id = '';
      this._className = '';
      this.attributes = {};
      this.dataset = {};
      this.style = {};
      this.hidden = false;
      this.disabled = false;
      this.isConnected = true;
      this.parentNode = null;
      this.parentElement = null;
      this.children = [];
      this._nodes = [];
      this._innerHTML = '';
      this.listeners = {};
      this.focusCalls = [];
      this.returnFocus = null;
    }
    get id() { return this._id; }
    set id(v) {
      this._id = String(v || '');
      if (this._id && this._doc) this._doc._byId.set(this._id, this);
    }
    get className() { return this._className; }
    set className(v) { this._className = String(v || ''); }
    get classList() {
      const self = this;
      const setOf = () => new Set(String(self.className || '').split(/\s+/).filter(Boolean));
      const write = (s) => { self.className = [...s].join(' '); };
      return {
        add(...names) { const s = setOf(); names.forEach((n) => s.add(n)); write(s); },
        remove(...names) { const s = setOf(); names.forEach((n) => s.delete(n)); write(s); },
        toggle(name, force) {
          const s = setOf();
          const on = force === undefined ? !s.has(name) : Boolean(force);
          if (on) s.add(name); else s.delete(name);
          write(s);
          return on;
        },
        contains(name) { return setOf().has(name); },
      };
    }
    get textContent() {
      return this._nodes.map((n) => (n.tagName ? n.textContent : n.textContent || '')).join('');
    }
    set textContent(v) {
      this._innerHTML = '';
      for (const c of this.children) { c.parentNode = null; c.parentElement = null; }
      this.children = [];
      this._nodes = [{ textContent: String(v ?? '') }];
    }
    get innerHTML() { return this._innerHTML; }
    set innerHTML(html) {
      this._innerHTML = String(html ?? '');
      this._innerHTMLWrites = (this._innerHTMLWrites || 0) + 1;
      for (const c of this.children) { c.parentNode = null; c.parentElement = null; }
      this.children = [];
      this._nodes = [];
      const tokens = this._innerHTML.match(/<!--[\s\S]*?-->|<[^>]+>|[^<]+/g) || [];
      const stack = [this];
      const voidTags = new Set(['INPUT', 'BR', 'HR', 'IMG', 'META', 'LINK']);
      for (const token of tokens) {
        if (token.startsWith('<!--')) continue;
        if (token.startsWith('</')) {
          const closeTag = token.slice(2, -1).trim().toUpperCase();
          for (let i = stack.length - 1; i > 0; i--) {
            if (stack[i].tagName === closeTag) { stack.length = i; break; }
          }
          continue;
        }
        if (token.startsWith('<')) {
          const openMatch = token.match(/^<([a-zA-Z0-9]+)([\s\S]*?)>$/);
          if (!openMatch) continue;
          const tagName = openMatch[1].toUpperCase();
          let attrRaw = openMatch[2] || '';
          const selfClosing = /\/\s*$/.test(attrRaw);
          if (selfClosing) attrRaw = attrRaw.replace(/\/\s*$/, '');
          const el = new FakeElement(tagName, this._doc);
          for (const [name, value] of Object.entries(parseAttributes(attrRaw))) {
            el.setAttribute(name, decodeEntities(value));
          }
          stack[stack.length - 1].appendChild(el);
          if (!selfClosing && !voidTags.has(tagName)) stack.push(el);
          continue;
        }
        const text = decodeEntities(token);
        if (text) stack[stack.length - 1]._appendText(text);
      }
    }
    _appendText(text) { this._nodes.push({ textContent: String(text) }); }
    setAttribute(name, value) {
      const str = String(value);
      this.attributes[name] = str;
      if (name === 'id') this.id = str;
      else if (name === 'class') this.className = str;
      else if (name === 'hidden') this.hidden = true;
      else if (name === 'disabled') this.disabled = true;
      else if (name.startsWith('data-')) this.dataset[camelCaseDataKey(name)] = str;
    }
    getAttribute(name) {
      if (name === 'id') return this.id || null;
      if (name === 'class') return this.className || null;
      if (name === 'hidden') return this.hidden ? '' : null;
      if (name.startsWith('data-')) {
        const k = camelCaseDataKey(name);
        return this.dataset[k] !== undefined ? String(this.dataset[k]) : null;
      }
      return Object.hasOwn(this.attributes, name) ? this.attributes[name] : null;
    }
    appendChild(child) {
      if (child.parentNode) child.parentNode.removeChild(child);
      child.parentNode = this;
      child.parentElement = this;
      child._doc = child._doc || this._doc;
      this.children.push(child);
      this._nodes.push(child);
      if (child.id && this._doc) this._doc._byId.set(child.id, child);
      return child;
    }
    insertBefore(child, ref) {
      if (!ref || !this.children.includes(ref)) return this.appendChild(child);
      if (child.parentNode) child.parentNode.removeChild(child);
      child.parentNode = this;
      child.parentElement = this;
      const idx = this.children.indexOf(ref);
      this.children.splice(idx, 0, child);
      this._nodes.splice(idx, 0, child);
      if (child.id && this._doc) this._doc._byId.set(child.id, child);
      return child;
    }
    insertAdjacentElement(position, el) {
      if (position === 'afterend') {
        const parent = this.parentNode || this._doc?.body;
        if (parent) parent.insertBefore(el, this);
      } else {
        this.appendChild(el);
      }
      return el;
    }
    removeChild(child) {
      const i = this.children.indexOf(child);
      if (i >= 0) this.children.splice(i, 1);
      const ni = this._nodes.indexOf(child);
      if (ni >= 0) this._nodes.splice(ni, 1);
      child.parentNode = null;
      child.parentElement = null;
      if (child.id && this._doc && this._doc._byId.get(child.id) === child) this._doc._byId.delete(child.id);
      return child;
    }
    addEventListener(type, fn) { (this.listeners[type] || (this.listeners[type] = [])).push(fn); }
    removeEventListener(type, fn) {
      if (this.listeners[type]) this.listeners[type] = this.listeners[type].filter((f) => f !== fn);
    }
    dispatchEvent(event) {
      event.target = event.target || this;
      event.preventDefault = event.preventDefault || (() => { event.defaultPrevented = true; });
      for (const fn of [...(this.listeners[event.type] || [])]) fn(event);
      return true;
    }
    focus(opts) {
      this.focusCalls.push(opts);
      if (this._doc) this._doc.activeElement = this;
    }
    contains(node) {
      let cur = node;
      while (cur) {
        if (cur === this) return true;
        cur = cur.parentElement || cur.parentNode;
      }
      return false;
    }
    closest(selector) {
      let node = this;
      while (node) {
        if (node.tagName && matchesSelector(node, selector)) return node;
        node = node.parentElement || node.parentNode;
      }
      return null;
    }
    matches(selector) { return matchesSelector(this, selector); }
    querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
    querySelectorAll(selector) {
      const out = [];
      const visit = (node) => {
        for (const child of node.children || []) {
          if (matchesSelector(child, selector)) out.push(child);
          visit(child);
        }
      };
      visit(this);
      return out;
    }
  }

  const docListeners = {};
  const doc = {
    _byId: registry,
    body: null,
    documentElement: null,
    activeElement: null,
    hidden: false,
    createElement: (tag) => new FakeElement(tag, doc),
    createTextNode: (text) => ({ textContent: String(text || '') }),
    getElementById: (id) => registry.get(id) || null,
    addEventListener(type, fn) { (docListeners[type] || (docListeners[type] = [])).push(fn); },
    removeEventListener(type, fn) {
      if (docListeners[type]) docListeners[type] = docListeners[type].filter((f) => f !== fn);
    },
    dispatchEvent(event) {
      event.preventDefault = event.preventDefault || (() => { event.defaultPrevented = true; });
      for (const fn of [...(docListeners[event.type] || [])]) fn(event);
      return true;
    },
    querySelector: (sel) => doc.body ? doc.body.querySelector(sel) : null,
    querySelectorAll: (sel) => doc.body ? doc.body.querySelectorAll(sel) : [],
  };
  doc.body = new FakeElement('body', doc);
  doc.body.id = '';
  doc.documentElement = new FakeElement('html', doc);
  doc.documentElement.appendChild(doc.body);
  for (const id of seedIds) {
    const el = new FakeElement('div', doc);
    el.id = id;
    el.hidden = false;
    doc.body.appendChild(el);
  }
  return { document: doc, registry, FakeElement };
}

function makeWindow() {
  let timerSeq = 1;
  return {
    innerWidth: 1280,
    innerHeight: 800,
    addEventListener() {},
    removeEventListener() {},
    setTimeout: () => timerSeq++,
    clearTimeout() {},
    confirm: () => true,
  };
}

async function makeProfilesContext(domExtra = {}) {
  const dom = makeDom({
    seedIds: ['workspaceTabs', 'browserProfileSummary', 'browserProfileList', 'loginGuideBanner', 'airchinaMonitorRecoveryBanner', ...((domExtra.seedIds) || [])],
  });
  dom.registry.get('loginGuideBanner').hidden = true;
  dom.registry.get('airchinaMonitorRecoveryBanner').hidden = true;
  const win = makeWindow();
  const made = await createEsmContext({
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    window: win,
    document: dom.document,
  }, ['app/store.js', 'app/common.js', 'app/browser_profiles.js', 'app/workspace.js']);
  return { ...made, dom, win };
}

function clickElement(dom, el) {
  const event = { type: 'click', target: el, preventDefault() {} };
  for (let node = el; node; node = node.parentElement || node.parentNode) {
    if (node.listeners && node.listeners.click) {
      for (const fn of [...node.listeners.click]) fn(event);
    }
  }
  dom.document.dispatchEvent(event);
}

test('common.js constants and confirmAction DOM hooks remain intact', async () => {
  const { ctx, cleanup } = await makeProfilesContext();
  try {
    assert.equal(ctx.STATUS_LABELS.ok[0], '已查询');
    assert.equal(ctx.STATUS_LABELS.ok[1], 'ok');
    assert.equal(ctx.STATUS_LABELS.error[0], '查询失败');
    assert.equal(ctx.CABIN_LABELS.economy, '经济舱');
    assert.equal(typeof ctx.closeActiveConfirm, 'function');
    assert.doesNotThrow(() => ctx.closeActiveConfirm());  } finally {
    cleanup();
  }
});

test('confirmAction closes open drawer, exposes single alertdialog and closeActiveConfirm resolves false', async () => {
  const { ctx, dom, cleanup } = await makeProfilesContext({ seedIds: ['taskDetailDrawer'] });
  try {
    const drawer = dom.registry.get('taskDetailDrawer');
    drawer.hidden = false;
    const trigger = dom.document.createElement('button');
    drawer.appendChild(trigger);
    trigger.focus();
    drawer.returnFocus = trigger;
    const beforeCalls = trigger.focusCalls.length;

    const promise = ctx.confirmAction('删除后不可恢复', { title: '删除航线', confirmText: '删除', danger: true });
    assert.equal(drawer.hidden, true, 'drawer hidden synchronously before confirm shows');
    assert.equal(drawer.returnFocus, null, 'drawer returnFocus cleared');
    const dialog = dom.document.getElementById('appConfirmDialog');
    assert.ok(dialog, '#appConfirmDialog created');
    assert.equal(dialog.className, 'app-confirm-overlay');
    assert.equal(dialog.hidden, false);
    assert.ok(dialog.querySelector('.app-confirm-panel'));
    assert.equal(dialog.querySelector('.app-confirm-panel').getAttribute('role'), 'alertdialog');
    assert.equal(dialog.querySelector('.app-confirm-panel').getAttribute('aria-modal'), 'true');
    assert.equal(dialog.querySelector('#appConfirmTitle').textContent, '删除航线');
    assert.equal(dialog.querySelector('#appConfirmMessage').textContent, '删除后不可恢复');
    assert.equal(dialog.querySelector('[data-confirm-ok]').textContent, '删除');
    assert.ok(dialog.querySelector('[data-confirm-cancel]'));

    ctx.closeActiveConfirm();
    assert.equal(await promise, false, 'closeActiveConfirm resolves pending promise with false');
    assert.equal(dialog.hidden, true);
    assert.doesNotThrow(() => ctx.closeActiveConfirm(), 'cleanup cleared after close (second call is a no-op)');
    assert.equal(trigger.focusCalls.length, beforeCalls, 'focus not restored into hidden drawer');

    const p2 = ctx.confirmAction('第二个确认', { title: '确认' });
    assert.equal(dialog.hidden, false);
    assert.equal(drawer.hidden, true);
    const okBtn = dialog.querySelector('[data-confirm-ok]');
    clickElement(dom, okBtn);
    assert.equal(await p2, true);
    assert.equal(dialog.hidden, true);
  } finally {
    cleanup();
  }
});

test('confirmAction focus trap, Escape and non-drawer focus restoration still work', async () => {
  const { ctx, dom, cleanup } = await makeProfilesContext({ seedIds: ['taskDetailDrawer'] });
  try {
    const outerBtn = dom.document.createElement('button');
    dom.document.body.appendChild(outerBtn);
    outerBtn.focus();

    const p = ctx.confirmAction('正文', { title: '标题', confirmText: '好' });
    const dialog = dom.document.getElementById('appConfirmDialog');
    const okBtn = dialog.querySelector('[data-confirm-ok]');
    const cancelBtn = dialog.querySelector('button[data-confirm-cancel]');
    assert.equal(dom.document.activeElement, okBtn, 'non-danger confirm focuses OK');

    dom.document.dispatchEvent({ type: 'keydown', key: 'Tab', shiftKey: false, preventDefault() {} });
    assert.equal(dom.document.activeElement, cancelBtn, 'Tab from last wraps to first');
    dom.document.dispatchEvent({ type: 'keydown', key: 'Tab', shiftKey: true, preventDefault() {} });
    assert.equal(dom.document.activeElement, okBtn, 'Shift+Tab from first wraps to last');

    dom.document.dispatchEvent({ type: 'keydown', key: 'Escape', preventDefault() {} });
    assert.equal(await p, false);
    assert.equal(dialog.hidden, true);
    assert.equal(dom.document.activeElement, outerBtn, 'focus restored to connected visible trigger');

    const drawer = dom.registry.get('taskDetailDrawer');
    drawer.hidden = false;
    const drawerBtn = dom.document.createElement('button');
    drawer.appendChild(drawerBtn);
    drawerBtn.focus();
    const before = drawerBtn.focusCalls.length;
    const pEscape = ctx.confirmAction('抽屉内触发', { title: '测试' });
    assert.equal(drawer.hidden, true);
    dom.document.dispatchEvent({ type: 'keydown', key: 'Escape', preventDefault() {} });
    assert.equal(await pEscape, false);
    assert.equal(drawerBtn.focusCalls.length, before, 'Escape close never focuses hidden drawer descendant');
  } finally {
    cleanup();
  }
});

test('resolveLoginGuide keeps titles and returns concise non-SMS descriptions without stepsExpanded', async () => {
  const { ctx, cleanup } = await makeProfilesContext();
  try {
    assert.equal('stepsExpanded' in ctx.loginGuideState, false);

    const ctripMissing = ctx.resolveLoginGuide({
      profiles: [{ provider: 'ctrip', chrome_enabled: true, login_state: 'missing', has_activity: true, chrome_profile: { selected_exists: false, selected_ok: false } }],
      enabledProviders: ['ctrip'],
    });
    assert.equal(ctripMissing.title, '携程尚未登录');
    assert.equal(ctripMissing.description, '登录后关闭 Chrome 窗口即自动恢复查询。');

    const ctripBlocked = ctx.resolveLoginGuide({
      profiles: [{ provider: 'ctrip', chrome_enabled: true, login_state: 'login_required', has_activity: true, chrome_profile: { selected_exists: true, selected_ok: true } }],
      hints: [{ provider: 'ctrip', needs_login: true, kind: 'login_required', has_activity: true }],
      enabledProviders: ['ctrip'],
    });
    assert.equal(ctripBlocked.title, '携程需要重新登录');
    assert.equal(ctripBlocked.description, '登录后关闭 Chrome 窗口即自动恢复查询。');

    const acMissing = ctx.resolveLoginGuide({
      profiles: [{ provider: 'airchina', chrome_enabled: true, login_state: 'missing', has_activity: true, chrome_profile: { selected_exists: false, selected_ok: false } }],
      enabledProviders: ['airchina'],
    });
    assert.equal(acMissing.title, '国航尚未准备浏览器档案');
    assert.equal(acMissing.description, '在窗口内完成验证后关闭窗口，页面会自动检测恢复。');
    assert.ok(!acMissing.description.includes('扫码'));

    const ctripWaiting = ctx.resolveLoginGuide({
      profiles: [{ provider: 'ctrip', chrome_enabled: true, login_state: 'locked', chrome_profile: { locked: true } }],
      enabledProviders: ['ctrip'],
    });
    assert.equal(ctripWaiting.mode, 'waiting');
    assert.equal(ctripWaiting.description, '在 Chrome 窗口完成登录后关闭窗口，页面会自动恢复。');

    const acWaiting = ctx.resolveLoginGuide({
      profiles: [{ provider: 'airchina', chrome_enabled: true, login_state: 'locked', chrome_profile: { locked: true }, active_session_kind: 'manual_profile' }],
      enabledProviders: ['airchina'],
    });
    assert.equal(acWaiting.mode, 'waiting');
    assert.equal(acWaiting.description, '窗口已打开，完成验证后按页面提示继续即可。');
    assert.ok(!acWaiting.description.includes('扫码'));
  } finally {
    cleanup();
  }
});

test('renderLoginGuideBanner renders compact single-line guide, dedups innerHTML and hides profiles button on profiles tab', async () => {
  const { ctx, dom, cleanup } = await makeProfilesContext();
  try {
    const banner = dom.registry.get('loginGuideBanner');
    ctx.dashboardState.data = {
      tasks: [{ provider: 'ctrip' }],
      routes: [],
      provider_options: ['ctrip'],
      session_hints: [{ provider: 'ctrip', needs_login: true, kind: 'missing', has_activity: true }],
    };
    ctx.browserProfileState.data = {
      providers: [{ provider: 'ctrip', chrome_enabled: true, login_state: 'missing', has_activity: true, chrome_profile: { selected_exists: false, selected_ok: false } }],
    };
    delete dom.document.body.dataset.workspace;

    ctx.renderLoginGuideBanner();
    assert.equal(banner.hidden, false);
    assert.equal(banner.dataset.mode, 'action');
    assert.ok(banner.innerHTML.includes('携程尚未登录'));
    assert.ok(banner.innerHTML.includes('<p class="login-guide-desc">登录后关闭 Chrome 窗口即自动恢复查询。</p>'));
    assert.ok(banner.innerHTML.includes('class="login-guide-icon"'));
    assert.ok(banner.innerHTML.includes('立即登录携程'));
    assert.ok(banner.innerHTML.includes('data-login-guide-action="open"'));
    assert.ok(banner.innerHTML.includes('data-login-guide-action="profiles">管理浏览器档案</button>'));
    assert.ok(banner.innerHTML.includes('data-login-guide-action="dismiss"'));
    assert.ok(banner.innerHTML.includes('aria-label="'));
    assert.ok(!banner.innerHTML.includes('login-guide-steps'));
    assert.ok(!banner.innerHTML.includes('toggle-steps'));
    assert.ok(!banner.innerHTML.includes('login-guide-expand-btn'));
    assert.ok(!banner.innerHTML.includes('login-guide-collapsible'));
    assert.ok(!banner.innerHTML.includes('操作步骤'));

    const writesAfterFirst = banner._innerHTMLWrites;
    ctx.renderLoginGuideBanner();
    assert.equal(banner._innerHTMLWrites, writesAfterFirst, 'identical guide skips innerHTML rewrite');

    dom.document.body.dataset.workspace = 'profiles';
    ctx.browserProfileState.data.providers[0].login_state = 'locked';
    ctx.browserProfileState.data.providers[0].chrome_profile.locked = true;
    ctx.renderLoginGuideBanner();
    assert.equal(banner.dataset.mode, 'waiting');
    assert.ok(banner.innerHTML.includes('重新打开登录窗口'));
    assert.ok(banner.innerHTML.includes('data-login-guide-action="refresh"'));
    assert.ok(banner.innerHTML.includes('登录后关闭窗口') || banner.innerHTML.includes('完成登录后关闭窗口'));
    assert.ok(!banner.innerHTML.includes('data-login-guide-action="profiles"'), 'profiles button omitted on profiles workspace');

    if (dom.document.body) delete dom.document.body.dataset.workspace;
    ctx.browserProfileState.data.providers[0].login_state = 'missing';
    ctx.browserProfileState.data.providers[0].chrome_profile.locked = false;
    dom.registry.get('airchinaMonitorRecoveryBanner').hidden = false;
    ctx.dashboardState.data.session_hints = [];
    ctx.browserProfileState.data.providers = [{ provider: 'airchina', chrome_enabled: true, login_state: 'missing', has_activity: true, chrome_profile: { selected_exists: false, selected_ok: false } }];
    ctx.dashboardState.data.session_hints = [{ provider: 'airchina', needs_login: true, kind: 'missing', has_activity: true }];
    ctx.dashboardState.data.provider_options = ['airchina'];
    ctx.renderLoginGuideBanner();
    assert.equal(banner.hidden, true);
    assert.equal(banner.innerHTML, '', 'hidden guide banner always clears innerHTML');
  } finally {
    cleanup();
  }
});

test('login guide click delegation keeps profiles, dismiss and refresh hooks and drops toggle-steps', async () => {
  const dom = makeDom({ seedIds: ['workspaceTabs'] });
  const { ctx, cleanup, setOverride } = await createEsmContext({
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    window: makeWindow(),
    document: dom.document,
  }, ['app/store.js', 'app/common.js', 'app/browser_profiles.js', 'app/workspace.js']);
  try {
    let workspaceTarget = null;
    setOverride('app/workspace.js', 'setWorkspaceTab', (tab) => { workspaceTarget = tab; });
    ctx.ensureLoginGuideBanner();
    assert.ok(dom.registry.get('loginGuideBanner'), 'ensureLoginGuideBanner creates banner and binds listener');
    ctx.dashboardState.data = {
      tasks: [{ provider: 'ctrip' }],
      routes: [],
      provider_options: ['ctrip'],
      session_hints: [{ provider: 'ctrip', needs_login: true, kind: 'missing', has_activity: true }],
    };
    ctx.browserProfileState.data = {
      providers: [{ provider: 'ctrip', chrome_enabled: true, login_state: 'missing', has_activity: true, chrome_profile: { selected_exists: false, selected_ok: false } }],
    };
    ctx.renderLoginGuideBanner();
    const banner = dom.registry.get('loginGuideBanner');
    assert.equal(banner.hidden, false);

    const toggleBtn = { dataset: { loginGuideAction: 'toggle-steps' } };
    dom.document.dispatchEvent({ type: 'click', target: { closest: (sel) => (sel === '[data-login-guide-action]' ? toggleBtn : null) } });
    assert.equal('stepsExpanded' in ctx.loginGuideState, false);

    const dismissBtn = { dataset: { loginGuideAction: 'dismiss' } };
    dom.document.dispatchEvent({ type: 'click', target: { closest: (sel) => (sel === '[data-login-guide-action]' ? dismissBtn : null) } });
    assert.equal(banner.hidden, true, 'dismiss action hides guide via signature');

    const profilesBtn = { dataset: { loginGuideAction: 'profiles' } };
    dom.document.dispatchEvent({ type: 'click', target: { closest: (sel) => (sel === '[data-login-guide-action]' ? profilesBtn : null) } });
    assert.equal(workspaceTarget, 'profiles');
  } finally {
    cleanup();
  }
});

test('renderLoginGuideBanner tolerates missing document.body without throwing', async () => {
  const { ctx, dom, cleanup } = await makeProfilesContext();
  try {
    ctx.dashboardState.data = {
      tasks: [{ provider: 'ctrip' }],
      routes: [],
      provider_options: ['ctrip'],
      session_hints: [{ provider: 'ctrip', needs_login: true, kind: 'missing', has_activity: true }],
    };
    ctx.browserProfileState.data = {
      providers: [{ provider: 'ctrip', chrome_enabled: true, login_state: 'missing', has_activity: true, chrome_profile: { selected_exists: false, selected_ok: false } }],
    };
    dom.document.body = undefined;
    assert.doesNotThrow(() => ctx.renderLoginGuideBanner());
    const banner = dom.registry.get('loginGuideBanner');
    assert.equal(banner.hidden, false);
    assert.ok(banner.innerHTML.includes('data-login-guide-action="profiles"'));
  } finally {
    cleanup();
  }
});

test('profileStateInfo maps plain/idle/warn tones and deployment labels per contract', async () => {
  const { ctx, cleanup } = await makeProfilesContext();
  try {
    const info = (item) => ctx.profileStateInfo(item);

    assert.deepEqual({ ...info({ provider: 'ctrip', login_state: 'disabled', chrome_profile: {} }) }, { label: '平台未启用', tone: 'idle', locked: false });

    const expectedActive = {
      formal_query: '自动查询运行中',
      experiment: '实验会话窗口打开中',
      manual_profile: '手动窗口打开中',
      monitor_verify: '验证恢复窗口打开中',
    };
    for (const [kind, label] of Object.entries(expectedActive)) {
      const got = info({ provider: 'airchina', login_state: 'locked', active_session_kind: kind, chrome_profile: { locked: true } });
      assert.equal(got.tone, 'plain');
      assert.equal(got.locked, true);
      assert.equal(got.label, label);
    }

    assert.equal(info({ provider: 'ctrip', login_state: 'locked', chrome_profile: { locked: true } }).tone, 'warn');
    assert.equal(info({ provider: 'ctrip', login_state: 'login_required', chrome_profile: { selected_exists: true, selected_ok: true } }).tone, 'warn');
    assert.equal(info({ provider: 'ctrip', login_state: 'ready', chrome_profile: { selected_exists: true, selected_ok: false } }).tone, 'warn');

    const switchCtrip = info({ provider: 'ctrip', login_state: 'missing', has_activity: true, chrome_profile: { selected_exists: false, selected_ok: false } });
    assert.equal(switchCtrip.label, '本机尚未登录');
    assert.equal(switchCtrip.tone, 'warn');
    const switchAc = info({ provider: 'airchina', login_state: 'missing', has_activity: true, chrome_profile: { selected_exists: false, selected_ok: false } });
    assert.equal(switchAc.label, '本机会话未就绪');
    assert.equal(switchAc.tone, 'warn');

    const notPrepared = info({ provider: 'ctrip', login_state: 'missing', has_activity: false, chrome_profile: { selected_exists: false, selected_ok: false } });
    assert.deepEqual({ ...notPrepared }, { label: '未准备', tone: 'idle', locked: false });

    assert.deepEqual({ ...info({ provider: 'ctrip', login_state: 'ready', chrome_profile: { selected_exists: true, selected_ok: true } }) }, { label: '已就绪', tone: 'plain', locked: false });
    assert.deepEqual({ ...info({ provider: 'airchina', login_state: 'ready', chrome_profile: { selected_exists: true, selected_ok: true } }) }, { label: '会话档案就绪', tone: 'plain', locked: false });
  } finally {
    cleanup();
  }
});

test('renderBrowserProfileCard keeps locked test strings and updates neutral and CTA copy', async () => {
  const { ctx, cleanup } = await makeProfilesContext();
  try {
    const ctripReady = ctx.renderBrowserProfileCard({ provider: 'ctrip', login_state: 'ready', chrome_enabled: true, chrome_profile: { selected_exists: true, selected_ok: true } });
    assert.ok(ctripReady.includes('打开浏览器登录'));
    assert.ok(ctripReady.includes('清除登录数据'));
    assert.ok(!ctripReady.includes('登录 / 打开浏览器'));
    assert.ok(!ctripReady.includes('清理并重新登录'));
    assert.ok(ctripReady.includes('profile-status plain'));
    assert.ok(ctripReady.includes('完成登录后请先关闭 Chrome 窗口，再发起查询。'));
    assert.ok(!ctripReady.includes('窗口打开期间档案被占用'));

    const ctripLocked = ctx.renderBrowserProfileCard({ provider: 'ctrip', login_state: 'locked', chrome_enabled: true, chrome_profile: { locked: true, selected_exists: true, selected_ok: true } });
    assert.ok(ctripLocked.includes('Chrome 打开中（请先关闭窗口）'));
    assert.ok(!ctripLocked.includes('完成登录后请先关闭 Chrome 窗口'));
    assert.ok(ctripLocked.includes('窗口打开期间档案被占用，关闭窗口后自动更新状态。'));

    const acFormal = ctx.renderBrowserProfileCard({ provider: 'airchina', login_state: 'locked', chrome_enabled: true, active_session_kind: 'formal_query', chrome_profile: { locked: true, selected_exists: true, selected_ok: true } });
    assert.ok(acFormal.includes('<p class="muted profile-open-guide is-neutral">国航自动查询正在使用该窗口，请勿关闭浏览器；查询完成后窗口会释放。</p>'));
    assert.ok(acFormal.includes('profile-status plain'));

    const acVerify = ctx.renderBrowserProfileCard({
      provider: 'airchina', login_state: 'ready', chrome_enabled: true,
      active_session_kind: 'monitor_verify', window_owner_label: '国航验证恢复窗口（请完成验证后回页面点击继续）',
      chrome_profile: { locked: true, selected_exists: true, selected_ok: true },
    });
    assert.ok(acVerify.includes('打开国航浏览器'));
    assert.ok(acVerify.includes('清理档案数据'));
    assert.ok(acVerify.includes('会话/验证状态'));
    assert.ok(acVerify.includes('国航公开查价无需账号密码，验证通过即可查询'));
    assert.ok(acVerify.includes('国航验证恢复窗口（请完成验证后回页面点击继续）'));
    assert.ok(acVerify.includes('无需关闭窗口'));
    assert.ok(acVerify.includes('<p class="profile-open-guide">国航验证恢复窗口已打开'));

    const disabled = ctx.renderBrowserProfileCard({ provider: 'ctrip', login_state: 'disabled', chrome_enabled: false, chrome_profile: {} });
    assert.ok(disabled.includes('<p class="muted profile-open-guide is-neutral">该平台当前已停用，可在「设置 → 查询平台启用」中开启。</p>'));
    assert.ok(disabled.includes('disabled'));
  } finally {
    cleanup();
  }
});

test('ensureBrowserProfilePanel renders non-interactive skeletons without inline styles or profile-card class', async () => {
  const { ctx, dom, cleanup } = await makeProfilesContext({ seedIds: ['tailDiscoveryPanel'] });
  try {
    ctx.ensureBrowserProfilePanel();
    const panel = dom.registry.get('browserProfilePanel');
    assert.ok(panel);
    assert.ok(panel.innerHTML.includes('<h2>浏览器档案</h2>'));
    assert.ok(!panel.innerHTML.includes('各平台登录用的 Chrome 窗口档案与状态。'));
    assert.ok(panel.innerHTML.includes('<h2>浏览器档案</h2>'));
    assert.ok(panel.innerHTML.includes('id="browserProfileRefreshBtn"'));

    const summary = panel.querySelector('#browserProfileSummary');
    assert.equal(summary.querySelectorAll('button').length, 0);
    assert.ok(summary.querySelectorAll('div[aria-hidden="true"]').length >= 2);
    assert.ok(!panel.innerHTML.includes('style='));

    const list = panel.querySelector('#browserProfileList');
    const skeletons = list.querySelectorAll('.profile-card-skeleton');
    assert.equal(skeletons.length, 2);
    for (const sk of skeletons) {
      assert.equal(sk.getAttribute('aria-hidden'), 'true');
      assert.ok(!sk.classList.contains('profile-card'));
      assert.ok(sk.querySelector('.profile-sk-head'));
      assert.ok(sk.querySelector('.profile-sk-body'));
      assert.equal(sk.querySelector('.profile-sk-actions').querySelectorAll('.sk-btn').length, 2);
      assert.equal(sk.querySelector('button'), null);
    }
  } finally {
    cleanup();
  }
});

test('renderBrowserProfiles dedups innerHTML, restores focused button and tolerates minimal mocks', async () => {
  const { ctx, dom, cleanup } = await makeProfilesContext();
  try {
    const summary = dom.registry.get('browserProfileSummary');
    const list = dom.registry.get('browserProfileList');
    const data = {
      default_backend: 'chrome',
      providers: [
        { provider: 'ctrip', login_state: 'ready', chrome_enabled: true, chrome_profile: { selected_exists: true, selected_ok: true } },
        { provider: 'airchina', login_state: 'ready', chrome_enabled: true, chrome_profile: { selected_exists: true, selected_ok: true } },
      ],
    };
    ctx.dashboardState.data = { provider_options: ['ctrip'] };
    ctx.renderBrowserProfiles(data);
    const summaryWrites = summary._innerHTMLWrites;
    const listWrites = list._innerHTMLWrites;
    ctx.renderBrowserProfiles(data);
    assert.equal(summary._innerHTMLWrites, summaryWrites);
    assert.equal(list._innerHTMLWrites, listWrites);

    const cleanBtn = list.querySelector('button[data-profile-action="clean"][data-provider="ctrip"]');
    assert.ok(cleanBtn);
    cleanBtn.focus();
    const nextData = { ...data, providers: data.providers.map((p) => (p.provider === 'ctrip' ? { ...p, login_state: 'login_required', chrome_profile: { selected_exists: true, selected_ok: false } } : p)) };
    ctx.renderBrowserProfiles(nextData);
    const focused = dom.document.activeElement;
    assert.ok(focused && focused !== cleanBtn, 'list innerHTML rebuilt');
    assert.equal(focused.dataset.profileAction, 'clean');
    assert.equal(focused.dataset.provider, 'ctrip');
    assert.deepEqual(focused.focusCalls.at(-1), { preventScroll: true });

    const outsideBtn = dom.document.createElement('button');
    dom.document.body.appendChild(outsideBtn);
    outsideBtn.focus();
    ctx.renderBrowserProfiles({ ...nextData, default_backend: 'chrome', providers: nextData.providers.map((p) => ({ ...p, has_activity: true })) });
    assert.equal(dom.document.activeElement, outsideBtn, 'focus outside list is untouched');

    list.contains = undefined;
    list.querySelector = undefined;
    assert.doesNotThrow(() => ctx.renderBrowserProfiles({ ...nextData, providers: [] }));
  } finally {
    cleanup();
  }
});

test('fetchBrowserProfiles failure records error, shows list error note when empty and rethrows; clean confirm uses unified copy', async () => {
  const { ctx, dom, cleanup, setOverride } = await makeProfilesContext();
  try {
    const list = dom.registry.get('browserProfileList');
    list.innerHTML = '<div class="profile-card-skeleton" aria-hidden="true"></div>';
    ctx.browserProfileState.data = { providers: [] };
    setOverride('app/api.js', 'fetchApi', async () => ({ ok: false, json: async () => ({ detail: 'boom' }) }));
    await assert.rejects(() => ctx.fetchBrowserProfiles(), /boom/);
    assert.ok(ctx.browserProfileState.error instanceof Error);
    assert.ok(list.innerHTML.includes('class="task-error-note"'));
    assert.ok(list.innerHTML.includes('档案状态读取失败'));

    list.innerHTML = '<article class="profile-card">cached</article>';
    ctx.browserProfileState.data = { providers: [{ provider: 'ctrip' }] };
    await assert.rejects(() => ctx.fetchBrowserProfiles(), /boom/);
    assert.ok(list.innerHTML.includes('cached'), 'cached cards are preserved on transient poll failure');
  } finally {
    cleanup();
  }

  const dom2 = makeDom({ seedIds: ['tailDiscoveryPanel'] });
  const made2 = await createEsmContext({
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    window: makeWindow(),
    document: dom2.document,
  }, ['app/store.js', 'app/common.js', 'app/browser_profiles.js', 'app/workspace.js']);
  try {
    let confirmArgs = null;
    let confirmResult = false;
    made2.setOverride('app/common.js', 'confirmAction', async (message, options) => {
      confirmArgs = { message, options };
      return confirmResult;
    });
    const posts = [];
    made2.setOverride('app/api.js', 'fetchApi', async (url, opts = {}) => {
      if (opts.method === 'POST') posts.push({ url, body: JSON.parse(opts.body || '{}') });
      return { ok: true, json: async () => ({ default_backend: 'chrome', providers: [] }) };
    });
    made2.ctx.ensureBrowserProfilePanel();
    const panel = dom2.registry.get('browserProfilePanel');
    const cleanBtn = { dataset: { profileAction: 'clean', provider: 'ctrip', profile: 'selected' } };
    await panel.listeners.click[0]({ target: { closest: () => cleanBtn } });
    assert.deepEqual(confirmArgs.options, { title: '清除登录数据', confirmText: '清除', danger: true });
    assert.equal(confirmArgs.message, '将删除 携程 的 Cookie 和缓存，清除后需重新登录。');
    assert.ok(!confirmArgs.message.includes('确定'));
    assert.equal(posts.length, 0, 'cancelled confirm does not call clean API');

    confirmResult = true;
    await panel.listeners.click[0]({ target: { closest: () => cleanBtn } });
    assert.equal(posts.length, 1);
    assert.equal(posts[0].url, '/api/browser-profiles/ctrip/clean');

    const acCleanBtn = { dataset: { profileAction: 'clean', provider: 'airchina', profile: 'selected' } };
    await panel.listeners.click[0]({ target: { closest: () => acCleanBtn } });
    assert.equal(confirmArgs.options.title, '清理档案数据');
    assert.equal(confirmArgs.options.confirmText, '清除');
    assert.equal(posts.length, 2);
    assert.equal(posts[1].url, '/api/browser-profiles/airchina/clean');
  } finally {
    made2.cleanup();
  }
});
