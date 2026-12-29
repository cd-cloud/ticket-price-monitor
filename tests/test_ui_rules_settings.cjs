const {test} = require('node:test');
const assert = require('node:assert/strict');
const {createEsmContext} = require('./esm_ui_harness.cjs');

const VOID_TAGS = new Set(['input', 'br', 'hr', 'img', 'meta', 'link', 'source', 'area', 'base', 'col', 'embed', 'param', 'track', 'wbr']);

function decodeEntities(text) {
  return String(text)
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>')
    .replace(/&amp;/g, '&');
}

function camelFromDataAttr(attr) {
  return attr.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
}

class FakeText {
  constructor(text, doc) {
    this.nodeType = 3;
    this.textContent = decodeEntities(text);
    this.parentNode = null;
    this.ownerDocument = doc;
  }
}

function splitSelectorList(selector) {
  const parts = [];
  let current = '';
  let depth = 0;
  let quote = null;
  for (const ch of String(selector)) {
    if (quote) {
      current += ch;
      if (ch === quote) quote = null;
      continue;
    }
    if (ch === '"' || ch === "'") { quote = ch; current += ch; continue; }
    if (ch === '[' || ch === '(') depth += 1;
    if (ch === ']' || ch === ')') depth -= 1;
    if (ch === ',' && depth === 0) {
      parts.push(current.trim());
      current = '';
    } else {
      current += ch;
    }
  }
  if (current.trim()) parts.push(current.trim());
  return parts;
}

function tokenizeComplexSelector(complex) {
  const tokens = [];
  let current = '';
  let depth = 0;
  let quote = null;
  for (const ch of complex.trim()) {
    if (quote) {
      current += ch;
      if (ch === quote) quote = null;
      continue;
    }
    if (ch === '"' || ch === "'") { quote = ch; current += ch; continue; }
    if (ch === '[' || ch === '(') depth += 1;
    if (ch === ']' || ch === ')') depth -= 1;
    if (/\s/.test(ch) && depth === 0) {
      if (current) { tokens.push(current); current = ''; }
    } else {
      current += ch;
    }
  }
  if (current) tokens.push(current);
  return tokens;
}

function matchesCompound(el, compound) {
  if (!el || el.nodeType !== 1) return false;
  const re = /([a-zA-Z][\w-]*|\*)|#([\w-]+)|\.([\w-]+)|\[([^\]]+)\]/g;
  let match;
  let matchedAny = false;
  while ((match = re.exec(compound))) {
    matchedAny = true;
    if (match[1]) {
      if (match[1] !== '*' && el.tagName !== match[1].toUpperCase()) return false;
    } else if (match[2]) {
      if (el.getAttribute('id') !== match[2]) return false;
    } else if (match[3]) {
      if (!el.classList.contains(match[3])) return false;
    } else if (match[4]) {
      const body = match[4].trim();
      const eq = body.match(/^([\w:-]+)\s*=\s*(?:"([^"]*)"|'([^']*)'|(.*))$/);
      if (!eq) {
        if (el.getAttribute(body) === null) return false;
      } else {
        const expected = eq[2] ?? eq[3] ?? eq[4] ?? '';
        if (el.getAttribute(eq[1]) !== expected) return false;
      }
    }
  }
  return matchedAny;
}

class FakeElement {
  constructor(tagName, doc) {
    this.nodeType = 1;
    this.tagName = String(tagName).toUpperCase();
    this.ownerDocument = doc;
    this.parentNode = null;
    this.childNodes = [];
    this.attributes = new Map();
    this.listeners = {};
    this.dataset = {};
    this.style = {};
    this.value = '';
    this.checked = false;
    this.disabled = false;
    this.hidden = false;
    this._rawHtml = null;
    const self = this;
    this.classList = {
      contains(name) {
        return (self.getAttribute('class') || '').split(/\s+/).filter(Boolean).includes(name);
      },
      add(...names) {
        const set = new Set((self.getAttribute('class') || '').split(/\s+/).filter(Boolean));
        names.forEach(n => set.add(n));
        self.setAttribute('class', [...set].join(' '));
      },
      remove(...names) {
        const set = new Set((self.getAttribute('class') || '').split(/\s+/).filter(Boolean));
        names.forEach(n => set.delete(n));
        self.setAttribute('class', [...set].join(' '));
      },
      toggle(name, force) {
        const has = this.contains(name);
        const next = force === undefined ? !has : Boolean(force);
        if (next) this.add(name);
        else this.remove(name);
        return next;
      },
    };
  }

  get className() { return this.getAttribute('class') || ''; }
  set className(value) { this.setAttribute('class', String(value)); }
  get id() { return this.getAttribute('id') || ''; }
  set id(value) { this.setAttribute('id', String(value)); }

  get labels() {
    const result = [];
    let p = this.parentNode;
    while (p) {
      if (p.nodeType === 1 && p.tagName === 'LABEL' && p.contains(this)) result.push(p);
      p = p.parentNode;
    }
    return result;
  }

  contains(node) {
    let cur = node;
    while (cur) {
      if (cur === this) return true;
      cur = cur.parentNode;
    }
    return false;
  }

  get textContent() {
    return this.childNodes.map(n => n.nodeType === 3 ? n.textContent : n.textContent).join('');
  }
  set textContent(value) {
    this.childNodes = [];
    if (value !== '' && value !== null && value !== undefined) {
      const t = new FakeText(String(value), this.ownerDocument);
      t.parentNode = this;
      this.childNodes.push(t);
    }
    this._rawHtml = null;
  }

  get innerHTML() {
    if (this._rawHtml !== null) return this._rawHtml;
    return this.childNodes.map(n => n.nodeType === 3 ? n.textContent : n.outerHTML).join('');
  }
  set innerHTML(value) {
    this._rawHtml = String(value);
    this.childNodes = [];
    parseHtmlInto(String(value), this, this.ownerDocument);
  }

  get outerHTML() {
    const attrs = [...this.attributes.entries()].map(([k, v]) => ` ${k}="${String(v).replace(/"/g, '&quot;')}"`).join('');
    if (VOID_TAGS.has(this.tagName.toLowerCase())) return `<${this.tagName.toLowerCase()}${attrs}>`;
    return `<${this.tagName.toLowerCase()}${attrs}>${this.innerHTML}</${this.tagName.toLowerCase()}>`;
  }

  get children() { return this.childNodes.filter(n => n.nodeType === 1); }

  setAttribute(name, value) {
    const str = String(value);
    this.attributes.set(name, str);
    if (name.startsWith('data-')) this.dataset[camelFromDataAttr(name)] = str;
    if (name === 'value') this.value = str;
    if (name === 'checked') this.checked = true;
    if (name === 'disabled') this.disabled = true;
  }
  getAttribute(name) { return this.attributes.has(name) ? this.attributes.get(name) : null; }
  hasAttribute(name) { return this.attributes.has(name); }
  removeAttribute(name) {
    this.attributes.delete(name);
    if (name.startsWith('data-')) delete this.dataset[camelFromDataAttr(name)];
  }

  appendChild(node) {
    if (node.parentNode) node.parentNode.removeChild(node);
    node.parentNode = this;
    this.childNodes.push(node);
    this._rawHtml = null;
    return node;
  }
  removeChild(node) {
    const i = this.childNodes.indexOf(node);
    if (i >= 0) this.childNodes.splice(i, 1);
    node.parentNode = null;
    this._rawHtml = null;
    return node;
  }

  insertAdjacentElement(position, el) {
    if (position === 'afterend' && this.parentNode) {
      const parent = this.parentNode;
      const idx = parent.childNodes.indexOf(this);
      if (el.parentNode) el.parentNode.removeChild(el);
      el.parentNode = parent;
      parent.childNodes.splice(idx + 1, 0, el);
      parent._rawHtml = null;
    }
    return el;
  }

  matches(selector) {
    return splitSelectorList(selector).some(part => {
      const tokens = tokenizeComplexSelector(part);
      if (!tokens.length || !matchesCompound(this, tokens[tokens.length - 1])) return false;
      let ancestor = this.parentNode;
      let idx = tokens.length - 2;
      while (idx >= 0 && ancestor) {
        if (ancestor.nodeType === 1 && matchesCompound(ancestor, tokens[idx])) idx -= 1;
        ancestor = ancestor.parentNode;
      }
      return idx < 0;
    });
  }

  closest(selector) {
    let cur = this;
    while (cur && cur.nodeType === 1) {
      if (cur.matches(selector)) return cur;
      cur = cur.parentNode;
    }
    return null;
  }

  querySelectorAll(selector) {
    const out = [];
    const visit = (node) => {
      for (const child of node.childNodes) {
        if (child.nodeType === 1) {
          if (child.matches(selector)) out.push(child);
          visit(child);
        }
      }
    };
    visit(this);
    return out;
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }

  addEventListener(type, fn) {
    if (!this.listeners[type]) this.listeners[type] = [];
    this.listeners[type].push(fn);
  }
  removeEventListener(type, fn) {
    if (this.listeners[type]) this.listeners[type] = this.listeners[type].filter(f => f !== fn);
  }

  dispatchEvent(event) {
    if (!event.target) event.target = this;
    const promises = [];
    let cur = this;
    while (cur) {
      event.currentTarget = cur;
      for (const fn of (cur.listeners[event.type] || [])) {
        try {
          const r = fn.call(cur, event);
          if (r && typeof r.then === 'function') promises.push(r);
        } catch (err) {
          promises.push(Promise.reject(err));
        }
      }
      if (event.bubbles === false || event._immediateStopped) break;
      cur = cur.parentNode;
    }
    event.currentTarget = null;
    return promises;
  }

  focus(options) {
    this.ownerDocument.activeElement = this;
    this.ownerDocument.lastFocusOptions = options;
  }
  click() {
    if (this.disabled) return;
    this.dispatchEvent({type: 'click', bubbles: true, target: this, preventDefault() { this.defaultPrevented = true; }, defaultPrevented: false});
  }
}

function parseHtmlInto(html, root, doc) {
  const tokenRe = /<!--[\s\S]*?-->|<\/([a-zA-Z][\w-]*)\s*>|<([a-zA-Z][\w-]*)((?:"[^"]*"|'[^']*'|[^'">])*)>|([^<]+)/g;
  const stack = [root];
  let m;
  while ((m = tokenRe.exec(html))) {
    if (m[0].startsWith('<!--')) continue;
    if (m[1]) {
      const tag = m[1].toUpperCase();
      for (let i = stack.length - 1; i > 0; i--) {
        if (stack[i].tagName === tag) {
          stack.length = i;
          break;
        }
      }
      continue;
    }
    if (m[2]) {
      const tagName = m[2].toLowerCase();
      const el = new FakeElement(tagName, doc);
      const attrStr = m[3] || '';
      const attrRe = /([a-zA-Z_:][\w:.-]*)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+)))?/g;
      let am;
      while ((am = attrRe.exec(attrStr))) {
        const val = decodeEntities(am[2] ?? am[3] ?? am[4] ?? '');
        el.setAttribute(am[1], val);
      }
      const parent = stack[stack.length - 1];
      el.parentNode = parent;
      parent.childNodes.push(el);
      const selfClosing = attrStr.trimEnd().endsWith('/') || VOID_TAGS.has(tagName);
      if (!selfClosing) stack.push(el);
      continue;
    }
    if (m[4] && m[4].trim()) {
      const textNode = new FakeText(m[4], doc);
      textNode.parentNode = stack[stack.length - 1];
      stack[stack.length - 1].childNodes.push(textNode);
    }
  }
}

function createFakeDocument() {
  const doc = {
    activeElement: null,
    lastFocusOptions: undefined,
    listeners: {},
    createElement(tag) { return new FakeElement(tag, doc); },
    getElementById(id) {
      if (!doc.documentElement) return null;
      return doc.documentElement.querySelector(`#${CSS_IDENT_ESCAPE(id)}`) || null;
    },
    querySelector(sel) { return doc.documentElement ? doc.documentElement.querySelector(sel) : null; },
    querySelectorAll(sel) { return doc.documentElement ? doc.documentElement.querySelectorAll(sel) : []; },
    addEventListener(type, fn) { (doc.listeners[type] ||= []).push(fn); },
    dispatchEvent(event) {
      for (const fn of doc.listeners[event.type] || []) fn(event);
      return [];
    },
  };
  const html = new FakeElement('html', doc);
  const body = new FakeElement('body', doc);
  html.appendChild(body);
  doc.documentElement = html;
  doc.body = body;
  return doc;
}

function CSS_IDENT_ESCAPE(value) {
  return String(value).replace(/(["\\])/g, '\\$1');
}

async function fire(el, type, props = {}) {
  const event = {
    type,
    bubbles: true,
    cancelable: true,
    defaultPrevented: false,
    preventDefault() { this.defaultPrevented = true; },
    ...props,
  };
  const promises = el.dispatchEvent(event);
  await Promise.all(promises);
  await new Promise(resolve => setTimeout(resolve, 10));
  return event;
}

function jsonResponse(body, ok = true) {
  return {ok, status: ok ? 200 : 400, json: async () => body, text: async () => JSON.stringify(body)};
}

function sampleSettingsData() {
  return {
    master_key: {configured: false, can_decrypt_credentials: false},
    notifications: {
      enabled: true, bark_configured: false, bark_masked: '',
      webhook_configured: false, webhook_masked: '', macos_notify: true, macos_supported: true,
      notify_target_hit: true, notify_price_drop: true, min_drop_amount: 50,
    },
    credentials: [
      {provider: 'ctrip', label: '携程', configured: false, username_masked: '', source: null, kind: 'password'},
      {provider: 'airchina', label: '国航', configured: false, username_masked: '', source: null, kind: 'password'},
      {
        provider: 'feizhu', label: '飞猪', configured: false, kind: 'api_key',
        key_masked: '', sign_secret_configured: false, source: null,
        cli_installed: true, cli_command: '/usr/local/bin/flyai', cli_path: '',
      },
    ],
    platforms: [
      {name: 'ctrip', label: '携程', enabled: true, has_handler: true},
      {name: 'airchina', label: '国航官网', enabled: true, has_handler: true},
      {name: 'feizhu', label: '飞猪', enabled: true, has_handler: true},
      {name: 'other', label: '其它', enabled: true, has_handler: false},
    ],
    runtime: {scheduler_running: false, timezone: 'Asia/Shanghai', config_path: '/tmp/config.json', database_path: '/tmp/db.sqlite'},
    autostart: {supported: true, installed: false, running: false},
  };
}

async function setupHarness(t, extraGlobals = {}) {
  const doc = createFakeDocument();
  const anchor = new FakeElement('div', doc);
  anchor.id = 'browserProfilePanel';
  doc.body.appendChild(anchor);

  const apiCalls = [];
  const notifications = [];
  const confirms = [];
  let confirmResult = true;
  let settingsResponseData = sampleSettingsData();
  let fetchApiHandler = async (url, options = {}) => {
    apiCalls.push({url, options});
    if (url === '/api/settings' && (!options.method || options.method === 'GET')) {
      return jsonResponse(settingsResponseData);
    }
    if (url === '/api/settings/notifications' && options.method === 'POST') {
      return jsonResponse({notifications: sampleSettingsData().notifications});
    }
    if (url === '/api/settings/notifications/test' && options.method === 'POST') {
      return jsonResponse({sent: ['bark'], errors: []});
    }
    if (url.startsWith('/api/settings/credentials/') && options.method === 'DELETE') {
      return jsonResponse({credentials: []});
    }
    if (url === '/api/settings/credentials' && options.method === 'POST') {
      const body = JSON.parse(options.body);
      settingsResponseData = {
        ...settingsResponseData,
        credentials: settingsResponseData.credentials.map(item => item.provider === body.provider
          ? {...item, configured: true, username_masked: '13****00', source: 'encrypted'}
          : item),
      };
      return jsonResponse({credentials: settingsResponseData.credentials});
    }
    if (url === '/api/settings/feizhu' && options.method === 'POST') {
      return jsonResponse({credentials: settingsResponseData.credentials});
    }
    return jsonResponse({});
  };

  const harness = await createEsmContext({
    document: doc,
    window: {},
    localStorage: {getItem: () => null, setItem() {}, removeItem() {}},
    ...extraGlobals,
  }, ['app/api.js', 'app/common.js', 'app/settings.js']);
  t.after(() => harness.cleanup());

  harness.ctx.fetchApi = (...args) => fetchApiHandler(...args);
  harness.ctx.notifyComplete = (message, options) => { notifications.push({message, options}); };
  harness.ctx.confirmAction = async (message, options) => {
    confirms.push({message, options});
    return typeof confirmResult === 'function' ? confirmResult(message, options) : confirmResult;
  };

  return {
    doc,
    ctx: harness.ctx,
    apiCalls,
    notifications,
    confirms,
    setConfirmResult(value) { confirmResult = value; },
    setFetchApi(fn) { fetchApiHandler = fn; },
    setSettingsResponse(data) { settingsResponseData = data; },
  };
}

test('settings panel renders 4 cards, keeps all ids/classes, skeletons and notify toggle placement', async (t) => {
  const {ctx, doc} = await setupHarness(t);
  ctx.ensureSettingsPanel();

  const panel = doc.getElementById('settingsPanel');
  assert.ok(panel, 'settingsPanel created');
  assert.ok(panel.classList.contains('settings-panel'));
  assert.ok(panel.classList.contains('panel'));
  assert.equal(panel.parentNode, doc.body);
  assert.equal(doc.getElementById('browserProfilePanel'), doc.body.children[doc.body.children.indexOf(panel) - 1]);

  const grid = panel.querySelector('.settings-grid');
  assert.ok(grid);
  const cards = grid.children.filter(el => el.classList.contains('settings-card'));
  assert.equal(cards.length, 4, 'exactly 4 settings-card sections');
  assert.equal(cards[0].querySelector('h3').textContent.trim(), '降价与达标通知');
  assert.equal(cards[1].querySelector('h3').textContent.trim(), '查询平台启用');
  assert.equal(cards[2].querySelector('h3').textContent.trim(), '平台凭据');
  assert.match(cards[3].querySelector('h3').textContent, /运行与自启/);

  const notifyCardHead = cards[0].querySelector('.settings-card-head');
  assert.ok(!notifyCardHead.querySelector('#notifyEnabledInput'), 'notify toggle removed from card head');
  const notifyForm = doc.getElementById('notifyForm');
  assert.ok(notifyForm, 'notify form exists');
  assert.ok(notifyForm.classList.contains('settings-form'));
  assert.ok(notifyForm.contains(doc.getElementById('notifyEnabledInput')));
  assert.ok(notifyForm.innerHTML.indexOf('id="notifyEnabledInput"') < notifyForm.innerHTML.indexOf('id="notifyBarkInput"'));
  const enabledLabel = doc.getElementById('notifyEnabledInput').closest('label');
  assert.ok(enabledLabel && enabledLabel.classList.contains('inline-toggle'));

  for (const id of [
    'notifyEnabledInput', 'notifyBarkInput', 'notifyBarkStatus', 'notifyWebhookInput', 'notifyWebhookStatus',
    'notifyMacosRow', 'notifyMacosInput', 'notifyTargetHitInput', 'notifyPriceDropInput', 'notifyMinDropInput',
    'saveNotificationsBtn', 'testNotificationBtn', 'notificationFeedback', 'settingsRefreshBtn',
    'platformToggleList', 'masterKeyBadge', 'masterKeyBlock', 'credentialList',
    'autostartHint', 'autostartSwitch', 'schedulerBadge', 'runtimeInfoList',
  ]) {
    assert.ok(doc.getElementById(id), `element #${id} exists after innerHTML`);
  }
  assert.equal(doc.getElementById('notifyMinDropInput').getAttribute('min'), '0');
  assert.equal(doc.getElementById('notifyMinDropInput').getAttribute('max'), '100000');
  assert.equal(doc.getElementById('saveNotificationsBtn').textContent.trim(), '保存通知设置');
  assert.equal(doc.getElementById('testNotificationBtn').textContent.trim(), '发送测试通知');

  const toggleList = doc.getElementById('platformToggleList');
  assert.ok(toggleList.classList.contains('platform-toggle-list'));
  assert.equal(toggleList.querySelectorAll('.platform-chip-skeleton').length, 4);
  assert.ok(toggleList.querySelectorAll('.platform-chip-skeleton').every(el => el.getAttribute('aria-hidden') === 'true' && el.tagName === 'SPAN'));
  const toggleCard = toggleList.closest('.settings-card');
  assert.ok(toggleCard !== cards[2], 'platform toggles in their own card, separate from credentials card');
  assert.match(toggleCard.querySelector('.settings-card-note').textContent, /开关立即生效 · 停用后不查价也不提示登录/);

  const masterBlock = doc.getElementById('masterKeyBlock');
  const credList = doc.getElementById('credentialList');
  assert.ok(masterBlock.classList.contains('settings-master-key'));
  assert.ok(credList.classList.contains('credential-list'));
  assert.ok(cards[2].contains(masterBlock) && cards[2].contains(credList));
  const cardChildren = cards[2].children;
  assert.ok(cardChildren.indexOf(masterBlock) < cardChildren.indexOf(credList), 'master key above credential list');
  assert.equal(masterBlock.querySelectorAll('.master-key-skeleton').length, 1);
  assert.equal(credList.querySelectorAll('.credential-row-skeleton').length, 2);
  assert.ok(credList.querySelectorAll('.credential-row-skeleton').every(el => el.getAttribute('aria-hidden') === 'true'));

  const switchBtn = doc.getElementById('autostartSwitch');
  assert.equal(switchBtn.getAttribute('role'), 'switch');
  assert.equal(switchBtn.getAttribute('aria-label'), '开机自动启动控制台');
  assert.equal(switchBtn.getAttribute('aria-checked'), 'false');
  assert.ok(switchBtn.classList.contains('auto-switch'));
  assert.ok(switchBtn.querySelector('.auto-switch-track'));
  assert.equal(switchBtn.querySelector('.auto-switch-label').textContent.trim(), '');

  const runtimeInfo = doc.getElementById('runtimeInfoList');
  assert.ok(runtimeInfo.classList.contains('runtime-info-list'));
  const details = runtimeInfo.closest('details');
  assert.ok(details && details.classList.contains('settings-secondary'));
  assert.notEqual(details.id, 'runtimeInfoList');
  assert.equal(details.querySelector('summary').textContent.trim(), '路径信息');
  assert.equal(panel.listeners.keydown?.length, 1, 'keydown bound on panel');
  assert.ok(doc.getElementById('settingsRefreshBtn').listeners.click?.length === 1);
  assert.ok(doc.getElementById('saveNotificationsBtn').listeners.click?.length === 1);
  assert.ok(doc.getElementById('testNotificationBtn').listeners.click?.length === 1);
  assert.ok(doc.getElementById('autostartSwitch').listeners.click?.length === 1);

  ctx.ensureSettingsPanel();
  assert.equal(doc.querySelectorAll('#settingsPanel').length, 1, 'idempotent ensureSettingsPanel');
});

test('renderSettings preserves platform switch contract and master key/runtime badges', async (t) => {
  const {ctx, doc} = await setupHarness(t);
  ctx.ensureSettingsPanel();
  const data = sampleSettingsData();
  ctx.renderSettings(data, {force: true});

  const toggleHtml = doc.getElementById('platformToggleList').innerHTML;
  assert.match(toggleHtml, /class="platform-chip is-on" role="switch" aria-checked="true" data-platform-name="airchina"/);
  assert.match(toggleHtml, /data-platform-name="other" disabled/);
  assert.ok(!doc.getElementById('platformToggleList').querySelector('.platform-chip-skeleton'), 'skeletons replaced after render');

  assert.equal(doc.getElementById('masterKeyBadge').className, 'status-badge warning');
  assert.equal(doc.getElementById('masterKeyBadge').textContent, '未设置主密钥');
  const mkBlock = doc.getElementById('masterKeyBlock');
  assert.ok(!mkBlock.innerHTML.includes('首次保存平台密码前'));
  assert.ok(mkBlock.querySelector('#masterKeyForm'));
  const mkInput = mkBlock.querySelector('#masterKeyInput');
  assert.ok(mkInput);
  assert.equal(mkInput.getAttribute('minlength'), '8');
  assert.equal(mkInput.getAttribute('maxlength'), '128');
  assert.equal(mkInput.getAttribute('autocomplete'), 'new-password');
  assert.equal(mkInput.getAttribute('type'), 'password');
  assert.ok(mkInput.labels.length > 0 || mkBlock.querySelector('label[for="masterKeyInput"]'), 'master key input has visible label');
  assert.ok(mkBlock.querySelector('label')?.textContent.includes('本机主密钥（8–128 位）'));
  assert.equal(mkBlock.querySelector('button[type="submit"]').textContent.trim(), '保存主密钥');

  ctx.renderSettings({...data, master_key: {configured: true, can_decrypt_credentials: false, credentials_file_exists: false}}, {force: true});
  assert.equal(doc.getElementById('masterKeyBadge').className, 'status-badge ok', 'configured master key without credential file is normal, not decrypt error');
  assert.equal(doc.getElementById('masterKeyBadge').textContent, '主密钥已配置');

  ctx.renderSettings({...data, master_key: {configured: true, can_decrypt_credentials: true}}, {force: true});
  assert.equal(doc.getElementById('masterKeyBadge').className, 'status-badge ok');
  assert.equal(doc.getElementById('masterKeyBadge').textContent, '主密钥已配置');
  assert.ok(!mkBlock.innerHTML.includes('主密钥保存在本机配置同目录'));
  assert.ok(mkBlock.querySelector('details.settings-secondary'));
  assert.equal(mkBlock.querySelector('summary').textContent.trim(), '更换主密钥（自动重加密已有凭据）');
  const rotateInput = mkBlock.querySelector('#masterKeyInput');
  assert.ok(rotateInput.labels.length > 0 || mkBlock.querySelector('label[for="masterKeyInput"]'), 'rotate input also has label');
  assert.equal(mkBlock.querySelector('button[type="submit"]').textContent.trim(), '更新主密钥');

  ctx.renderSettings({...data, master_key: {configured: true, can_decrypt_credentials: false, credentials_file_exists: true}}, {force: true});
  assert.equal(doc.getElementById('masterKeyBadge').className, 'status-badge error');

  assert.equal(doc.getElementById('schedulerBadge').className, 'status-badge warning');
  assert.equal(doc.getElementById('schedulerBadge').textContent, '调度器未运行');
  ctx.renderSettings({...data, runtime: {...data.runtime, scheduler_running: true}}, {force: true});
  assert.equal(doc.getElementById('schedulerBadge').className, 'status-badge ok');
  assert.equal(doc.getElementById('schedulerBadge').textContent, '自动调度运行中');
});

test('credential rows follow rule 8: cli read-only, unconfigured single-action rows, configured multi-action rows', async (t) => {
  const {ctx, doc} = await setupHarness(t);
  ctx.ensureSettingsPanel();
  const data = sampleSettingsData();
  data.credentials = [
    ...data.credentials.map(item => item.provider === 'airchina' ? {...item, configured: true, username_masked: 'a***', source: 'encrypted'} : item),
    {provider: 'ctrip_env', label: '环境凭据', configured: true, username_masked: 'e***', source: 'env', kind: 'password'},
    {provider: 'cli_ready', label: 'CLI A', configured: true, kind: 'cli', detail: '已就绪路径', cli_installed: true},
    {provider: 'cli_missing', label: 'CLI B', configured: false, kind: 'cli', detail: '未找到', cli_installed: false},
  ];
  ctx.renderSettings(data, {force: true});

  const html = doc.getElementById('credentialList').innerHTML;
  assert.match(html, /data-credential-open="ctrip_env"/);

  const ctripOpen = doc.getElementById('credentialList').querySelector('[data-credential-open="ctrip"]');
  assert.ok(ctripOpen);
  assert.ok(ctripOpen.classList.contains('credential-row') && ctripOpen.classList.contains('credential-row-action'));
  assert.equal(ctripOpen.getAttribute('tabindex'), '0');
  assert.equal(ctripOpen.getAttribute('role'), 'button');
  assert.equal(ctripOpen.getAttribute('aria-label'), '填写携程账号密码');
  const chevron = ctripOpen.querySelector('.row-chevron');
  assert.ok(chevron);
  assert.equal(chevron.textContent.trim(), '›');
  assert.equal(chevron.getAttribute('aria-hidden'), 'true');
  assert.equal(ctripOpen.querySelector('button'), null, 'no button inside unconfigured action row');
  assert.ok(!ctripOpen.innerHTML.includes('data-credential-action'));

  const fzOpen = doc.getElementById('credentialList').querySelector('[data-credential-open="feizhu"]');
  assert.ok(fzOpen);
  assert.equal(fzOpen.getAttribute('aria-label'), '配置飞猪 API Key');
  assert.ok(fzOpen.querySelector('.row-chevron'));
  assert.match(fzOpen.innerHTML, /CLI 已就绪/);
  assert.match(fzOpen.innerHTML, /\/usr\/local\/bin\/flyai/);

  const configuredFeizhuData = {...data, credentials: data.credentials.map(item => item.provider === 'feizhu' ? {...item, configured: true, key_masked: 'fz****ab'} : item)};
  ctx.renderSettings(configuredFeizhuData, {force: true});
  assert.match(doc.getElementById('credentialList').innerHTML, /data-credential-action="edit" data-provider="feizhu"/);
  assert.equal(doc.getElementById('credentialList').querySelector('[data-credential-open="feizhu"]'), null, 'configured api_key row has no data-credential-open');
  const configuredFzBtn = doc.getElementById('credentialList').querySelector('button[data-credential-action="edit"][data-provider="feizhu"]');
  assert.equal(configuredFzBtn.textContent.trim(), '更新 API Key');
  assert.ok(doc.getElementById('credentialList').querySelector('button[data-credential-action="delete"][data-provider="feizhu"]'));
  ctx.renderSettings(data, {force: true});

  const configuredRows = doc.getElementById('credentialList').querySelectorAll('.credential-row').filter(r => r.querySelector('button[data-credential-action="edit"]'));
  assert.ok(configuredRows.length >= 1);
  for (const row of configuredRows) {
    assert.equal(row.getAttribute('data-credential-open'), null);
    assert.equal(row.getAttribute('role'), null);
    assert.equal(row.querySelector('.row-chevron'), null);
  }
  const editButtons = doc.getElementById('credentialList').querySelectorAll('button[data-credential-action="edit"]');
  const texts = editButtons.map(b => b.textContent.trim());
  assert.ok(texts.includes('修改账号密码'));
  const envRow = doc.getElementById('credentialList').querySelector('[data-credential-open="ctrip_env"]');
  assert.ok(envRow, 'env credential row has only one action and is whole-row clickable');
  assert.equal(envRow.getAttribute('role'), 'button');
  assert.ok(envRow.querySelector('.row-chevron'));
  assert.equal(envRow.querySelector('button'), null);

  const cliRows = doc.getElementById('credentialList').children.filter(el => el.querySelector('strong')?.textContent.startsWith('CLI '));
  assert.equal(cliRows.length, 2);
  for (const row of cliRows) {
    assert.ok(row.classList.contains('credential-row'));
    assert.equal(row.getAttribute('data-credential-open'), null);
    assert.equal(row.querySelector('.row-chevron'), null);
    assert.equal(row.querySelector('button'), null);
    assert.equal(row.getAttribute('data-provider'), null);
    const badge = row.querySelector('.status-badge');
    if (badge.textContent.trim() === 'CLI 已就绪') assert.equal(badge.className, 'status-badge ok');
    else {
      assert.equal(badge.textContent.trim(), 'CLI 未安装');
      assert.equal(badge.className, 'status-badge warning');
    }
  }

  // Disabled platforms remain filtered out of credentialList.
  const platforms = data.platforms.map(p => p.name === 'airchina' ? {...p, enabled: false} : p);
  ctx.renderSettings({...data, platforms}, {force: true});
  assert.doesNotMatch(doc.getElementById('credentialList').innerHTML, /data-provider="airchina"/);
});

test('unconfigured row click and keyboard open inline labelled form with exact input names and submit payloads', async (t) => {
  const {ctx, doc, apiCalls, setSettingsResponse} = await setupHarness(t);
  ctx.ensureSettingsPanel();
  const data = sampleSettingsData();
  setSettingsResponse(data);
  await ctx.fetchSettings(false, {force: true});

  const list = doc.getElementById('credentialList');
  const row = list.querySelector('[data-credential-open="ctrip"]');
  await fire(row, 'click');

  const editingRow = list.children.find(el => el.classList?.contains('credential-row') && el.querySelector('strong')?.textContent === '携程');
  assert.ok(editingRow);
  assert.equal(editingRow.getAttribute('data-credential-open'), null);
  assert.equal(editingRow.getAttribute('role'), null);
  assert.equal(editingRow.getAttribute('tabindex'), null);
  assert.equal(editingRow.querySelector('.row-chevron'), null);

  const form = list.querySelector('form.credential-edit-form[data-provider="ctrip"]');
  assert.ok(form, 'inline form rendered');
  assert.ok(!form.matches('[role="dialog"]'), 'inline form is not a modal dialog');
  const username = form.querySelector('[name="username"]');
  const password = form.querySelector('[name="password"]');
  assert.ok(username && password);
  assert.equal(username.labels.length, 1);
  assert.equal(username.labels[0].textContent.includes('登录账号'), true);
  assert.equal(password.labels.length, 1);
  assert.equal(password.labels[0].textContent.includes('登录密码'), true);
  assert.equal(password.getAttribute('type'), 'password');
  assert.equal(password.getAttribute('autocomplete'), 'new-password');
  assert.ok(username.getAttribute('required') !== null && password.getAttribute('required') !== null);
  assert.equal(doc.activeElement, username, 'first input focused after opening');
  assert.deepEqual(doc.lastFocusOptions, {preventScroll: true});
  assert.equal(form.querySelector('button[type="submit"]').textContent.trim(), '保存账号密码');
  const cancel = form.querySelector('button[data-credential-action="cancel"]');
  assert.equal(cancel.textContent.trim(), '取消');
  assert.equal(cancel.getAttribute('type'), 'button');

  username.value = '13800138000';
  password.value = 'secret-pass';
  await fire(form, 'submit');
  const saveCall = apiCalls.find(c => c.url === '/api/settings/credentials');
  assert.ok(saveCall, 'credential POST issued on submit');
  assert.deepEqual(JSON.parse(saveCall.options.body), {provider: 'ctrip', username: '13800138000', password: 'secret-pass'});
  assert.equal(list.querySelector('[data-credential-open="ctrip"]'), null, 'saved credential becomes configured row');
  assert.ok(list.querySelector('button[data-credential-action="edit"][data-provider="ctrip"]'));

  // Keyboard: Space on row prevents scroll and opens feizhu api_key editor.
  const fzRow = list.querySelector('[data-credential-open="feizhu"]');
  const spaceEvent = await fire(fzRow, 'keydown', {key: ' ', target: fzRow});
  assert.equal(spaceEvent.defaultPrevented, true, 'Space preventDefault avoids page scroll');
  const fzForm = list.querySelector('form.credential-edit-form[data-provider="feizhu"]');
  assert.ok(fzForm);
  assert.equal(fzForm.dataset.kind, 'api_key');
  const keyInput = fzForm.querySelector('[name="api_key"]');
  const signInput = fzForm.querySelector('[name="sign_secret"]');
  const cliInput = fzForm.querySelector('[name="cli_path"]');
  assert.ok(keyInput.labels[0].textContent.includes('API Key'));
  assert.ok(signInput.labels[0].textContent.includes('签名密钥（可选）'));
  assert.ok(cliInput.labels[0].textContent.includes('CLI'));
  assert.equal(cliInput.getAttribute('placeholder'), '留空自动查找（或填 flyai 完整路径）');
  assert.equal(cliInput.getAttribute('name'), 'cli_path');
  assert.equal(keyInput.getAttribute('type'), 'password');
  assert.equal(signInput.getAttribute('type'), 'password');
  assert.equal(signInput.getAttribute('maxlength'), '256');
  assert.ok(!fzForm.innerHTML.includes('默认自动查找 flyai 命令'));
  assert.ok(fzForm.querySelector('[name="clear_cli_path"]'));
  assert.equal(fzForm.querySelector('button[type="submit"]').textContent.trim(), '保存 API Key');
  assert.ok(doc.activeElement === keyInput);

  // Enter key also opens (after cancel resets editing state).
  await fire(fzForm.querySelector('[data-credential-action="cancel"]'), 'click');
  assert.equal(list.querySelector('form.credential-edit-form'), null, 'cancel closes inline editor');
  const rowAgain = list.querySelector('[data-credential-open="airchina"]');
  const enterEvent = await fire(rowAgain, 'keydown', {key: 'Enter', target: rowAgain});
  assert.equal(enterEvent.defaultPrevented, true);
  assert.ok(list.querySelector('form.credential-edit-form[data-provider="airchina"]'));

  // api_key submit uses [name=...] unchanged.
  await fire(list.querySelector('form.credential-edit-form[data-provider="airchina"] [data-credential-action="cancel"]'), 'click');
  assert.equal(list.querySelector('form.credential-edit-form'), null);
  await fire(list.querySelector('[data-credential-open="feizhu"]'), 'click');
  const fzForm2 = list.querySelector('form.credential-edit-form[data-provider="feizhu"]');
  fzForm2.querySelector('[name="api_key"]').value = ' fz-new-key ';
  fzForm2.querySelector('[name="sign_secret"]').value = ' fz-sign ';
  await fire(fzForm2, 'submit');
  const fzCall = apiCalls.find(c => c.url === '/api/settings/feizhu');
  assert.ok(fzCall);
  const fzPayload = JSON.parse(fzCall.options.body);
  assert.equal(fzPayload.api_key, 'fz-new-key');
  assert.equal(fzPayload.sign_secret, 'fz-sign');
  assert.equal(fzPayload.cli_path, '');
});

test('configured edit/delete buttons keep working and delete uses unified confirm copy', async (t) => {
  const {ctx, doc, apiCalls, confirms, setConfirmResult, setSettingsResponse} = await setupHarness(t);
  ctx.ensureSettingsPanel();
  const data = sampleSettingsData();
  data.credentials = [
    {provider: 'ctrip', label: '携程', configured: true, username_masked: '138****8000', source: 'encrypted', kind: 'password'},
    {provider: 'feizhu', label: '飞猪', configured: true, kind: 'api_key', key_masked: 'fz****ab', sign_secret_configured: true, source: 'encrypted', cli_installed: true, cli_command: '/bin/flyai', cli_path: ''},
  ];
  setSettingsResponse(data);
  await ctx.fetchSettings(false, {force: true});
  const list = doc.getElementById('credentialList');

  const editBtn = list.querySelector('button[data-credential-action="edit"][data-provider="ctrip"]');
  assert.equal(editBtn.textContent.trim(), '修改账号密码');
  assert.equal(list.querySelector('[data-credential-open]'), null, 'configured rows are not data-credential-open rows');
  await fire(editBtn, 'click');
  assert.ok(list.querySelector('form.credential-edit-form[data-provider="ctrip"]'));
  await fire(list.querySelector('button[data-credential-action="cancel"]'), 'click');
  assert.equal(list.querySelector('form.credential-edit-form'), null);

  setConfirmResult(false);
  const delBtn = list.querySelector('button[data-credential-action="delete"][data-provider="ctrip"]');
  assert.equal(delBtn.textContent.trim(), '删除');
  await fire(delBtn, 'click');
  assert.equal(confirms.length, 1);
  assert.equal(confirms[0].message, '删除后需重新填写 携程 凭据才能使用该账号查询。');
  assert.equal(confirms[0].options.title, '删除平台凭据');
  assert.equal(confirms[0].options.confirmText, '删除');
  assert.equal(apiCalls.filter(c => c.options.method === 'DELETE').length, 0, 'cancelled confirm does not send DELETE');

  setConfirmResult(true);
  await fire(list.querySelector('button[data-credential-action="delete"][data-provider="ctrip"]'), 'click');
  const delCalls = apiCalls.filter(c => c.options.method === 'DELETE');
  assert.equal(delCalls.length, 1);
  assert.equal(delCalls[0].url, '/api/settings/credentials/ctrip');
});

test('testNotification blocks while notifyFormDirty and posts after save clears dirty', async (t) => {
  const {ctx, doc, apiCalls, notifications, setSettingsResponse} = await setupHarness(t);
  ctx.ensureSettingsPanel();
  setSettingsResponse(sampleSettingsData());
  await ctx.fetchSettings(false, {force: true});

  const bark = doc.getElementById('notifyBarkInput');
  await fire(bark, 'input', {target: bark});

  const testBtn = doc.getElementById('testNotificationBtn');
  await fire(testBtn, 'click');
  assert.equal(apiCalls.filter(c => c.url === '/api/settings/notifications/test').length, 0, 'dirty form blocks test POST');
  assert.ok(notifications.some(n => n.message === '请先保存通知设置，再发送测试通知' && n.options?.kind === 'warning'));
  assert.equal(testBtn.disabled, false, 'test button not left disabled when blocked');

  const saveBtn = doc.getElementById('saveNotificationsBtn');
  await fire(saveBtn, 'click');
  assert.equal(apiCalls.filter(c => c.url === '/api/settings/notifications' && c.options.method === 'POST').length, 1, 'save notifications POST sent');

  await fire(testBtn, 'click');
  assert.equal(apiCalls.filter(c => c.url === '/api/settings/notifications/test' && c.options.method === 'POST').length, 1, 'clean form allows test POST');
  assert.equal(testBtn.disabled, false);

  // Enter-key submit on notifyForm also saves and clears dirty.
  await fire(bark, 'input', {target: bark});
  await fire(testBtn, 'click');
  assert.equal(apiCalls.filter(c => c.url === '/api/settings/notifications/test').length, 1, 'dirty again blocks test');
  await fire(doc.getElementById('notifyForm'), 'submit');
  assert.equal(apiCalls.filter(c => c.url === '/api/settings/notifications' && c.options.method === 'POST').length, 2, 'notifyForm submit saves notifications');
  await fire(testBtn, 'click');
  assert.equal(apiCalls.filter(c => c.url === '/api/settings/notifications/test').length, 2, 'test allowed after notifyForm submit');
});

test('settingsRefreshBtn confirms before discarding dirty inputs or open credential editor', async (t) => {
  const {ctx, doc, apiCalls, confirms, setConfirmResult, setSettingsResponse} = await setupHarness(t);
  ctx.ensureSettingsPanel();
  setSettingsResponse(sampleSettingsData());
  await ctx.fetchSettings(false, {force: true});
  apiCalls.length = 0;

  // Clean state: refresh without confirmAction.
  await fire(doc.getElementById('settingsRefreshBtn'), 'click');
  assert.equal(confirms.length, 0);
  assert.equal(apiCalls.filter(c => c.url === '/api/settings').length, 1);

  // Dirty notification input: cancel confirmation prevents reload.
  apiCalls.length = 0;
  const bark = doc.getElementById('notifyBarkInput');
  await fire(bark, 'input', {target: bark});
  setConfirmResult(false);
  await fire(doc.getElementById('settingsRefreshBtn'), 'click');
  assert.equal(confirms.length, 1);
  assert.equal(confirms[0].message, '有未保存的修改，重新读取将放弃这些修改。');
  assert.equal(confirms[0].options.title, '放弃未保存修改');
  assert.equal(confirms[0].options.confirmText, '放弃修改');
  assert.equal(apiCalls.filter(c => c.url === '/api/settings').length, 0, 'cancel keeps unsaved input');

  // Confirm discard triggers reload.
  setConfirmResult(true);
  await fire(doc.getElementById('settingsRefreshBtn'), 'click');
  assert.equal(apiCalls.filter(c => c.url === '/api/settings').length, 1, 'confirmed refresh reloads settings');

  // Open credential editor alone (without dirty flag) also triggers confirm on refresh.
  apiCalls.length = 0;
  confirms.length = 0;
  await ctx.fetchSettings(false, {force: true});
  apiCalls.length = 0;
  await fire(doc.getElementById('credentialList').querySelector('[data-credential-open="ctrip"]'), 'click');
  setConfirmResult(false);
  await fire(doc.getElementById('settingsRefreshBtn'), 'click');
  assert.equal(confirms.length, 1, 'editingCredentialProvider also guarded');
  assert.equal(apiCalls.filter(c => c.url === '/api/settings').length, 0);
});

test('settings dirty flags are isolated per form and cancel/save never wipe other drafts', async (t) => {
  const {ctx, doc, apiCalls, notifications, confirms, setConfirmResult} = await setupHarness(t);
  ctx.ensureSettingsPanel();
  await ctx.fetchSettings(false, {force: true});

  const ctripRow = doc.getElementById('credentialList').querySelector('[data-credential-open="ctrip"]');
  await fire(ctripRow, 'click');
  let form = doc.getElementById('credentialList').querySelector('.credential-edit-form[data-provider="ctrip"]');
  const username = form.querySelector('[name="username"]');
  username.value = '13800138000';
  await fire(username, 'input', {target: username});

  const cancelBtn = form.querySelector('[data-credential-action="cancel"]');
  await fire(cancelBtn, 'click');
  assert.equal(doc.getElementById('credentialList').querySelector('.credential-edit-form'), null, 'cancel closes inline editor');

  await fire(doc.getElementById('testNotificationBtn'), 'click');
  assert.equal(apiCalls.filter(c => c.url === '/api/settings/notifications/test' && c.options.method === 'POST').length, 1, 'credential typing + cancel must not block test notification');
  assert.ok(!notifications.some(n => n.message === '请先保存通知设置，再发送测试通知'));

  await fire(doc.getElementById('settingsRefreshBtn'), 'click');
  assert.equal(confirms.length, 0, 'credential typing + cancel must not prompt discard confirm');

  const rowAgain = doc.getElementById('credentialList').querySelector('[data-credential-open="ctrip"]');
  await fire(rowAgain, 'click');
  form = doc.getElementById('credentialList').querySelector('.credential-edit-form[data-provider="ctrip"]');
  const credDraft = form.querySelector('[name="username"]');
  credDraft.value = 'keep-me-user';
  await fire(credDraft, 'input', {target: credDraft});

  const mkInput = doc.getElementById('masterKeyBlock').querySelector('#masterKeyInput');
  mkInput.value = 'master-draft-123';
  await fire(mkInput, 'input', {target: mkInput});

  await fire(doc.getElementById('saveNotificationsBtn'), 'click');
  const liveFormAfterNotify = doc.getElementById('credentialList').querySelector('.credential-edit-form[data-provider="ctrip"]');
  assert.ok(liveFormAfterNotify);
  assert.equal(liveFormAfterNotify.querySelector('[name="username"]').value, 'keep-me-user', 'saving notifications must not wipe credential draft');
  assert.equal(doc.getElementById('masterKeyBlock').querySelector('#masterKeyInput').value, 'master-draft-123', 'saving notifications must not wipe master key draft');

  const notifyEnabled = doc.getElementById('notifyEnabledInput');
  notifyEnabled.checked = false;
  await fire(notifyEnabled, 'change', {target: notifyEnabled});

  const masterForm = doc.getElementById('masterKeyForm');
  await fire(masterForm, 'submit');
  assert.equal(doc.getElementById('notifyEnabledInput').checked, false, 'saving master key must not revert unsaved notify draft');
  const liveFormAfterMk = doc.getElementById('credentialList').querySelector('.credential-edit-form[data-provider="ctrip"]');
  assert.ok(liveFormAfterMk);
  assert.equal(liveFormAfterMk.querySelector('[name="username"]').value, 'keep-me-user', 'master key save keeps credential draft');

  const cancel2 = doc.getElementById('credentialList').querySelector('.credential-edit-form[data-provider="ctrip"] [data-credential-action="cancel"]');
  await fire(cancel2, 'click');
  setConfirmResult(false);
  await fire(doc.getElementById('settingsRefreshBtn'), 'click');
  assert.equal(confirms.length, 1, 'only remaining unsaved notify draft triggers discard confirm');
});
