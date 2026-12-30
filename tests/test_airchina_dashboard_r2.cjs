const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { createEsmContext } = require('./esm_ui_harness.cjs');

function jsonResponse(body, { ok = true, status = 200 } = {}) {
  const text = JSON.stringify(body);
  return { ok, status, json: async () => JSON.parse(text), text: async () => text };
}

function makeVirtualClock() {
  let now = 1700000000000;
  let seq = 1;
  const timers = new Map();
  const scheduledDelays = [];
  const fakeWindow = {
    timers,
    scheduledDelays,
    innerWidth: 1280,
    innerHeight: 900,
    location: { replace() {}, href: 'http://127.0.0.1/' },
    setTimeout(fn, ms = 0) {
      const id = seq++;
      const delay = Math.max(0, Number(ms) || 0);
      timers.set(id, { fn, ms: delay, due: now + delay });
      scheduledDelays.push(delay);
      return id;
    },
    clearTimeout(id) { timers.delete(id); },
    setInterval(fn, ms = 0) { return fakeWindow.setTimeout(fn, ms); },
    clearInterval(id) { fakeWindow.clearTimeout(id); },
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent() { return true; },
    matchMedia: () => ({ matches: false }),
    scrollTo() {},
  };
  async function flush(rounds = 6) {
    for (let i = 0; i < rounds; i++) {
      await new Promise((r) => setImmediate(r));
    }
  }
  async function advance(ms) {
    const target = now + Math.max(0, Number(ms) || 0);
    let guard = 0;
    while (true) {
      if (++guard > 20000) throw new Error('virtual clock guard exceeded');
      await flush(3);
      const due = [...timers.entries()]
        .filter(([, t]) => t.due <= target)
        .sort((a, b) => a[1].due - b[1].due || a[0] - b[0]);
      if (!due.length) break;
      const [id, t] = due[0];
      timers.delete(id);
      now = t.due;
      t.fn();
      await flush(3);
    }
    now = target;
    await flush(4);
  }
  async function settle(promise, maxMs = 15000) {
    let done = false;
    let value;
    let error;
    Promise.resolve(promise).then(
      (v) => { done = true; value = v; },
      (e) => { done = true; error = e; },
    );
    let elapsed = 0;
    while (!done && elapsed < maxMs) {
      await advance(20);
      elapsed += 20;
    }
    if (!done) throw new Error(`promise did not settle within ${maxMs}ms virtual time`);
    if (error) throw error;
    return value;
  }
  const after = (ms, body) => new Promise((resolve) => {
    fakeWindow.setTimeout(() => resolve(jsonResponse(typeof body === 'function' ? body() : body)), ms);
  });
  return { fakeWindow, advance, flush, settle, after, now: () => now, timers, scheduledDelays };
}

function camelCaseDataKey(attr) {
  return attr.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
}

function parseAttributes(raw) {
  const attrs = {};
  const re = /([a-zA-Z_:][\w:.-]*)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?/g;
  let m;
  while ((m = re.exec(raw))) {
    const name = m[1];
    const value = m[2] !== undefined ? m[2] : m[3] !== undefined ? m[3] : m[4] !== undefined ? m[4] : '';
    attrs[name] = value;
  }
  return attrs;
}

function decodeEntities(text) {
  return String(text || '')
    .replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>')
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&amp;/g, '&');
}

function selectorMatches(el, selector) {
  if (!el || !el.tagName || !selector) return false;
  const sel = selector.trim();
  if (!sel) return false;
  // Support comma-separated selectors at top level (none of our selectors contain commas inside brackets).
  if (sel.includes(',')) return sel.split(',').some((part) => selectorMatches(el, part));
  // Handle descendant/child combinators simply by matching rightmost compound against el and walking ancestors for prefixes.
  const parts = sel.split(/\s*>\s*|\s+/).filter(Boolean);
  if (parts.length > 1) {
    if (!selectorMatches(el, parts[parts.length - 1])) return false;
    let cur = el.parentElement;
    let idx = parts.length - 2;
    while (cur && idx >= 0) {
      if (selectorMatches(cur, parts[idx])) idx -= 1;
      cur = cur.parentElement;
    }
    return idx < 0;
  }
  const tagMatch = sel.match(/^([a-zA-Z][\w-]*|\*)/);
  if (tagMatch && tagMatch[1] !== '*' && el.tagName !== tagMatch[1].toUpperCase()) return false;
  const idMatch = sel.match(/#([\w-]+)/);
  if (idMatch && el.id !== idMatch[1]) return false;
  const classRe = /\.([\w-]+)/g;
  let cm;
  while ((cm = classRe.exec(sel))) {
    if (!el.classList.contains(cm[1])) return false;
  }
  const attrRe = /\[([a-zA-Z_:][\w:-]*)(?:([*]?=)"([^"]*)"|[*]?='([^']*)'|[*]?=([^\]]+))?\]/g;
  let am;
  while ((am = attrRe.exec(sel))) {
    const name = am[1];
    const expected = am[3] !== undefined ? am[3] : am[4] !== undefined ? am[4] : am[5];
    let actual = null;
    if (name.startsWith('data-')) {
      const dsKey = camelCaseDataKey(name);
      actual = el.dataset[dsKey] !== undefined ? String(el.dataset[dsKey]) : el.getAttribute(name);
    } else {
      actual = el.getAttribute(name);
      if (actual === null && (name in el) && typeof el[name] !== 'object' && typeof el[name] !== 'function') actual = String(el[name]);
    }
    if (actual === null || actual === undefined) return false;
    if (expected !== undefined && String(actual) !== String(expected)) return false;
  }
  if (sel.includes(':checked') && !el.checked) return false;
  if (sel.includes(':not(:disabled)') && el.disabled) return false;
  if (sel.includes(':not(:checked)') && el.checked) return false;
  if (sel.includes(':disabled') && !sel.includes(':not(:disabled)') && !el.disabled) return false;
  return true;
}

function makeDom({ seedIds = [] } = {}) {
  const registry = new Map();

  class FakeElement {
    constructor(tag = 'div', doc = null) {
      this.tagName = String(tag).toUpperCase();
      this._doc = doc;
      this._id = '';
      this._innerHTML = '';
      this._className = '';
      this._nodes = [];
      this._text = '';
      this.value = '';
      this.defaultValue = '';
      this.title = '';
      this.hidden = false;
      this.disabled = false;
      this.checked = false;
      this.required = false;
      this.open = false;
      this.type = '';
      this.dataset = {};
      this.style = { setProperty() {}, removeProperty() {} };
      this.parentNode = null;
      this.parentElement = null;
      this.attributes = {};
      this.listeners = {};
      this.options = [];
      this.children = [];
      this.scrollTop = 0;
      this.isConnected = true;
      this.focusCalls = [];
      this.classList = {
        add: (...names) => {
          const set = new Set(this.className.split(/\s+/).filter(Boolean));
          names.forEach((n) => set.add(n));
          this._className = [...set].join(' ');
        },
        remove: (...names) => {
          const set = new Set(this.className.split(/\s+/).filter(Boolean));
          names.forEach((n) => set.delete(n));
          this._className = [...set].join(' ');
        },
        toggle: (name, force) => {
          const set = new Set(this.className.split(/\s+/).filter(Boolean));
          const on = force === undefined ? !set.has(name) : Boolean(force);
          if (on) set.add(name); else set.delete(name);
          this._className = [...set].join(' ');
          return on;
        },
        contains: (name) => this.className.split(/\s+/).includes(name),
      };
    }

    get className() { return this._className; }
    set className(v) { this._className = String(v || ''); }

    get id() { return this._id; }
    set id(v) {
      this._id = String(v || '');
      if (this._id && this._doc) this._doc._register(this);
    }

    get nextSibling() {
      if (!this.parentNode) return null;
      const siblings = this.parentNode._nodes || this.parentNode.children || [];
      const idx = siblings.indexOf(this);
      return idx >= 0 ? (siblings[idx + 1] || null) : null;
    }
    get nextElementSibling() {
      let cur = this.nextSibling;
      while (cur && !cur.tagName) cur = cur.nextSibling;
      return cur;
    }

    get textContent() {
      return this._nodes.map((n) => n.tagName ? n.textContent : (n.textContent || '')).join('');
    }
    _detachAllChildren() {
      for (const child of this.children) {
        child.parentNode = null;
        child.parentElement = null;
      }
    }

    set textContent(v) {
      this._innerHTML = '';
      this._detachAllChildren();
      this.children = [];
      this._nodes = [{ textContent: String(v ?? '') }];
    }

    get innerHTML() { return this._innerHTML; }
    set innerHTML(html) {
      this._innerHTML = String(html ?? '');
      this._detachAllChildren();
      this.children = [];
      this._nodes = [];
      if (this.tagName === 'SELECT') this.options = [];
      const tokens = this._innerHTML.match(/<!--[\s\S]*?-->|<[^>]+>|[^<]+/g) || [];
      const stack = [this];
      const voidTags = new Set(['INPUT', 'BR', 'HR', 'IMG', 'META', 'LINK']);
      for (const token of tokens) {
        if (token.startsWith('<!--')) continue;
        if (token.startsWith('</')) {
          const closeTag = token.slice(2, -1).trim().toUpperCase();
          for (let i = stack.length - 1; i > 0; i--) {
            if (stack[i].tagName === closeTag) {
              stack.length = i;
              break;
            }
          }
          continue;
        }
        if (token.startsWith('<')) {
          const openMatch = token.match(/^<([a-zA-Z0-9]+)([\s\S]*?)>$/);
          if (!openMatch) continue;
          const tagName = openMatch[1].toUpperCase();
          const attrRaw = openMatch[2] || '';
          const selfClosing = /\/\s*$/.test(attrRaw);
          const attrs = parseAttributes(selfClosing ? attrRaw.replace(/\/\s*$/, '') : attrRaw);
          const el = new FakeElement(tagName, this._doc);
          for (const [name, value] of Object.entries(attrs)) {
            el.setAttribute(name, decodeEntities(value));
          }
          const parent = stack[stack.length - 1];
          parent.appendChild(el);
          if (tagName === 'OPTION' && parent.tagName === 'SELECT') parent.options.push(el);
          if (!selfClosing && !voidTags.has(tagName)) stack.push(el);
          continue;
        }
        const text = decodeEntities(token);
        if (text) stack[stack.length - 1]._appendText(text);
      }
    }

    _appendText(text) {
      this._nodes.push({ textContent: String(text) });
    }

    setAttribute(name, value) {
      const str = String(value);
      this.attributes[name] = str;
      if (name === 'id') this.id = str;
      else if (name === 'class') this.className = str;
      else if (name === 'hidden') this.hidden = true;
      else if (name === 'disabled') this.disabled = true;
      else if (name === 'checked') this.checked = true;
      else if (name === 'open') this.open = true;
      else if (name === 'value') this.value = str;
      else if (name === 'type') this.type = str;
      else if (name.startsWith('data-')) this.dataset[camelCaseDataKey(name)] = str;
    }
    getAttribute(name) {
      if (name === 'id') return this.id || null;
      if (name === 'class') return this.className || null;
      if (name === 'disabled') return this.disabled ? '' : null;
      if (name === 'hidden') return this.hidden ? '' : null;
      if (name.startsWith('data-')) {
        const dsKey = camelCaseDataKey(name);
        if (this.dataset[dsKey] !== undefined) return String(this.dataset[dsKey]);
      }
      return Object.hasOwn(this.attributes, name) ? this.attributes[name] : null;
    }
    removeAttribute(name) {
      delete this.attributes[name];
      if (name.startsWith('data-')) delete this.dataset[camelCaseDataKey(name)];
      if (name === 'disabled') this.disabled = false;
      if (name === 'hidden') this.hidden = false;
    }

    appendChild(child) {
      if (child.parentNode && Array.isArray(child.parentNode._nodes)) {
        const oldIdx = child.parentNode._nodes.indexOf(child);
        if (oldIdx >= 0) child.parentNode._nodes.splice(oldIdx, 1);
        const oldChildIdx = child.parentNode.children.indexOf(child);
        if (oldChildIdx >= 0) child.parentNode.children.splice(oldChildIdx, 1);
      }
      child.parentNode = this;
      child.parentElement = this;
      child._doc = child._doc || this._doc;
      this._nodes.push(child);
      this.children.push(child);
      return child;
    }
    insertBefore(child, ref) {
      if (!ref || !this.children.includes(ref)) return this.appendChild(child);
      if (child.parentNode && child.parentNode !== this) child.parentNode.removeChild?.(child);
      child.parentNode = this;
      child.parentElement = this;
      const idx = this.children.indexOf(ref);
      const nodeIdx = this._nodes.indexOf(ref);
      this.children.splice(idx, 0, child);
      this._nodes.splice(nodeIdx >= 0 ? nodeIdx : this._nodes.length, 0, child);
      if (child.id && this._doc) this._doc._register(child);
      return child;
    }
    insertAdjacentElement(position, el) {
      if (position === 'afterend' || position === 'beforebegin') {
        const parent = this.parentNode || this._doc?.body;
        if (parent) parent.insertBefore(el, position === 'afterend' ? this.nextSibling : this);
        else this.appendChild(el);
      } else {
        this.appendChild(el);
        if (position === 'afterbegin') {
          this.children.splice(this.children.indexOf(el), 1);
          this.children.unshift(el);
          this._nodes.splice(this._nodes.indexOf(el), 1);
          this._nodes.unshift(el);
        }
      }
      if (el.id && this._doc) this._doc._register(el);
      return el;
    }
    removeChild(child) {
      const i = this.children.indexOf(child);
      if (i >= 0) this.children.splice(i, 1);
      const ni = this._nodes.indexOf(child);
      if (ni >= 0) this._nodes.splice(ni, 1);
      child.parentNode = null;
      child.parentElement = null;
      return child;
    }
    remove() {
      if (this.parentNode) this.parentNode.removeChild(this);
      if (this._id && this._doc && this._doc._byId.get(this._id) === this) this._doc._byId.delete(this._id);
      this.isConnected = false;
    }

    addEventListener(type, fn) {
      (this.listeners[type] || (this.listeners[type] = [])).push(fn);
    }
    removeEventListener(type, fn) {
      if (!this.listeners[type]) return;
      this.listeners[type] = this.listeners[type].filter((fnItem) => fnItem !== fn);
    }
    dispatchEvent(event) {
      event.target = event.target || this;
      event.preventDefault = event.preventDefault || (() => { event.defaultPrevented = true; });
      for (const fn of (this.listeners[event.type] || [])) fn(event);
      return true;
    }

    focus(options) {
      this.focusCalls.push(options);
      if (this._doc) this._doc.activeElement = this;
    }
    blur() {
      if (this._doc && this._doc.activeElement === this) this._doc.activeElement = null;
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
        if (node.tagName && selectorMatches(node, selector)) return node;
        node = node.parentElement || node.parentNode;
      }
      return null;
    }
    matches(selector) { return selectorMatches(this, selector); }
    scrollIntoView() { this.scrolledIntoView = true; }
    getClientRects() { return [1]; }
    getBoundingClientRect() { return { top: 0, bottom: 0, left: 0, right: 0, width: 0, height: 0 }; }
    querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
    querySelectorAll(selector) {
      const out = [];
      const visit = (node) => {
        for (const child of node.children || []) {
          if (selectorMatches(child, selector)) out.push(child);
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
    _register(el) { registry.set(el.id, el); },
    body: null,
    documentElement: null,
    activeElement: null,
    hidden: false,
    createElement: (tag) => new FakeElement(tag, doc),
    createTextNode: (text) => ({ textContent: String(text || '') }),
    getElementById: (id) => registry.get(id) || null,
    addEventListener(type, fn) { (docListeners[type] || (docListeners[type] = [])).push(fn); },
    removeEventListener() {},
    dispatchEvent(event) {
      for (const fn of (docListeners[event.type] || [])) fn(event);
      return true;
    },
    querySelector: (sel) => {
      if (sel === '.shell') return doc.body;
      return doc.body ? doc.body.querySelector(sel) : null;
    },
    querySelectorAll: (sel) => (doc.body ? doc.body.querySelectorAll(sel) : []),
    _listeners: docListeners,
  };
  doc.body = new FakeElement('body', doc);
  doc.documentElement = new FakeElement('html', doc);

  for (const id of seedIds) {
    const el = new FakeElement('div', doc);
    el.id = id;
    el.parentNode = doc.body;
    el.parentElement = doc.body;
    doc.body.children.push(el);
    doc.body._nodes.push(el);
  }
  return { document: doc, registry, FakeElement };
}

function baseAirchinaTask(extra = {}) {
  return {
    status: 'error', provider: 'airchina',
    route_key: 'RK-A', route_type: 'one_way',
    origin: 'PEK', destination: 'SHA', departure_date: '2099-05-01',
    cabin: 'economy', transfer_policy: 'any', preferred_airlines: [], passengers: 1,
    currency: 'CNY', latest_price: null, is_expired: false, date_snapshot_mismatch: false,
    target_price: null, target_price_hit: false, auto_query_enabled: false,
    recovery_mode: 'verify_in_session', error_kind: 'verify', retry_after_seconds: 0,
    last_error: '国航安全验证未通过', last_error_at: null,
    quote_terms: { currency: 'CNY', tax_included: false, price_basis: 'per_person', priced_passengers: 1 },
    price_kind: 'starting_fare',
    ...extra,
  };
}

async function makeRecoveryHarness({ clock, fetchHandler, tasks = [], extraSeedIds = [], toasts = [], overrides = {} } = {}) {
  const dom = makeDom({
    seedIds: [
      'providerFilter', 'cabinFilter', 'routeSearchInput', 'providerCheckboxes', 'cabinSelect',
      'monitorMetrics', 'taskTableBody', 'taskSummary', 'runProgressSummary', 'cancelRunBtn',
      'resultChangeSummary', 'routeList', 'globalRunStatus', 'runAllBtn', 'reloadBtn', 'tailProviderSelect',
      'workspaceTabs', 'airchinaGateBanner', 'loginGuideBanner', 'browserProfilePanel',
      'browserProfileSummary', 'browserProfileList', 'dashboardOverviewDetails', 'dashboardOverviewSummary',
      ...extraSeedIds,
    ],
  });
  for (const id of ['providerFilter', 'cabinFilter', 'routeSearchInput', 'cabinSelect', 'tailProviderSelect']) {
    const el = dom.registry.get(id);
    el.tagName = 'SELECT';
    el.value = id === 'tailProviderSelect' ? 'both' : '';
  }
  dom.registry.get('loginGuideBanner').hidden = true;
  const workspaceTabs = dom.registry.get('workspaceTabs');
  workspaceTabs.querySelector = () => null;
  workspaceTabs.querySelectorAll = () => [];

  const { ctx, cleanup, setOverride } = await createEsmContext({
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    window: clock.fakeWindow,
    document: dom.document,
  });
  ctx.dashboardState.data = {
    tasks: tasks.map((t) => ({ ...t })),
    routes: [], provider_options: ['airchina'], cabin_options: ['economy'],
    snapshots: [], provider_registry: [{ name: 'airchina' }],
    last_run: { running: false, errors: [] },
    run_feedback: { progress: { running: false, errors: [], current_stage: '' }, changes: {} },
    session_hints: [],
  };
  ctx.workspaceState.activeTab = 'tasks';
  setOverride('app/common.js', 'notifyComplete', (msg, opts) => toasts.push({ msg, opts }));
  setOverride('app/api.js', 'fetchApi', (url, options = {}) => fetchHandler(url, options, dom));
  for (const [rel, map] of Object.entries(overrides)) {
    for (const [name, fn] of Object.entries(map)) setOverride(rel, name, fn);
  }
  return { ctx, cleanup, dom, toasts, setOverride };
}

function findByAction(dom, action, key) {
  const body = dom.registry.get('taskTableBody');
  return body.querySelectorAll('button[data-task-action]').find((el) => (
    el.dataset.taskAction === action && (key === undefined || el.dataset.key === key)
  )) || null;
}

// ============================================================================
// Group A: Monitor recovery polling chain & state machine (Contract §1)
// ============================================================================

test('R2 P1-1: slow in-flight status across continue gen bump never breaks chain, never overlaps requests or multiplies timers', async () => {
  const clock = makeVirtualClock();
  const origNow = Date.now;
  Date.now = clock.now;
  const keyA = 'RK-A';
  let tasks = [baseAirchinaTask({ route_key: keyA })];
  let monitor = { state: 'waiting_user', active: false, run_seq: 0, message: '窗口等待验证' };
  let hangNextStatus = false;
  let inFlightStatus = 0;
  let maxConcurrentStatus = 0;
  const statusCallTimes = [];
  const toasts = [];

  const { ctx, cleanup, dom } = await makeRecoveryHarness({
    clock, tasks, toasts,
    fetchHandler: (url) => {
      if (url.endsWith('/prepare')) {
        return clock.after(10, { started: true, state: 'waiting_user', active: false, run_seq: monitor.run_seq, message: monitor.message });
      }
      if (url.endsWith('/status')) {
        statusCallTimes.push(clock.now());
        inFlightStatus += 1;
        maxConcurrentStatus = Math.max(maxConcurrentStatus, inFlightStatus);
        const respond = (payload, delay) => new Promise((resolve) => {
          clock.fakeWindow.setTimeout(() => {
            inFlightStatus -= 1;
            resolve(jsonResponse(typeof payload === 'function' ? payload() : payload));
          }, delay);
        });
        if (hangNextStatus) {
          hangNextStatus = false;
          return respond({ state: 'waiting_user', active: false, run_seq: 0, message: '陈旧慢快照不应应用' }, 5000);
        }
        return respond(() => ({ state: monitor.state, active: monitor.active, run_seq: monitor.run_seq, message: monitor.message }), 20);
      }
      if (url.endsWith('/continue')) {
        monitor = { state: 'running', active: true, run_seq: 1, message: '国航：后台恢复查询中' };
        clock.fakeWindow.setTimeout(() => {
          monitor = { state: 'ready', active: false, run_seq: 1, message: '本轮后台查询已结束' };
          tasks = [baseAirchinaTask({ route_key: keyA, status: 'ok', last_error: null, last_error_at: null, error_kind: '', recovery_mode: '', latest_price: 460 })];
        }, 9000);
        return clock.after(20, { started: true, route_keys: [keyA], run_seq: 1, message: '已开始继续查询 1 条国航航线' });
      }
      if (url === '/api/dashboard') {
        return clock.after(30, () => ({
          tasks, routes: [], provider_options: ['airchina'], cabin_options: ['economy'], snapshots: [], provider_registry: [{ name: 'airchina' }],
          last_run: { running: monitor.active, errors: [] },
          run_feedback: { progress: { running: monitor.active, errors: [], current_stage: monitor.active ? '国航：后台恢复查询中' : '' }, changes: {} },
          session_hints: [],
        }));
      }
      if (url === '/api/log') return clock.after(5, { lines: [] });
      if (url === '/api/browser-profiles') return clock.after(5, { default_backend: 'chrome', providers: [] });
      return clock.after(5, {});
    },
  });

  try {
    await clock.settle(ctx.handleAirchinaMonitorAction('airchina-recover', keyA));
    hangNextStatus = true;
    const hangingPoll = ctx.pollAirchinaMonitorSessionStatus();
    await clock.advance(40);
    assert.equal(inFlightStatus, 1, 'slow old-gen status is in flight');

    const pContinue = ctx.handleAirchinaMonitorAction('continue');
    await clock.advance(150);
    await pContinue;
    assert.equal(ctx.airchinaRecoverySnapshot().continuing, true, 'continue entered tracking without waiting for 5s old status');
    assert.equal(ctx.airchinaRecoverySnapshot().hasTimer, true, 'timer scheduled while old status still in flight');

    // Advance 6s: old slow status resolves during this window; chain must keep polling afterwards.
    await clock.advance(6000);
    assert.equal(ctx.airchinaRecoverySnapshot().hasTimer, true, 'timer still scheduled after old gen response settled');
    const callsAt6s = statusCallTimes.length;
    await clock.advance(4000);
    assert.ok(statusCallTimes.length > callsAt6s, 'status polling chain still issuing fresh requests after stale slow response');

    // Batch finishes at +9s from continue -> status poll observes active:false and finalizes via trackedRouteKeys.
    await clock.advance(6000);
    const snap = ctx.airchinaRecoverySnapshot();
    assert.equal(snap.continuing, false, 'batch completed and continuing cleared');
    assert.equal(dom.registry.get('airchinaMonitorRecoveryBanner').hidden, true, 'banner collapsed after verified full recovery');
    assert.ok(toasts.some((t) => t.msg === '国航恢复查询已完成'), 'completion toast emitted');
    assert.equal(snap.hasTimer, false, 'polling timer stopped after banner auto-collapsed');
    assert.equal(maxConcurrentStatus, 1, 'never more than one status request in flight');
    assert.equal(snap.finalizing, false, 'finalizing flag reset after finalize');
    await clock.settle(hangingPoll, 5000);
  } finally {
    Date.now = origNow;
    cleanup();
  }
});

test('R2 P1-1 H2 variant: dismiss during hanging old-gen status then recover another route keeps chain alive and ignores stale response', async () => {
  const clock = makeVirtualClock();
  const origNow = Date.now;
  Date.now = clock.now;
  const keyA = 'RK-A', keyB = 'RK-B';
  const tasks = [baseAirchinaTask({ route_key: keyA }), baseAirchinaTask({ route_key: keyB, origin: 'SHA', destination: 'PEK' })];
  let monitorState = { state: 'waiting_user', active: false, run_seq: 0, message: 'A窗口等待验证' };
  let hangNextStatus = false;

  const { ctx, cleanup, dom } = await makeRecoveryHarness({
    clock, tasks, toasts: [],
    fetchHandler: (url) => {
      if (url.endsWith('/prepare')) {
        monitorState = { state: 'preparing', active: false, run_seq: monitorState.run_seq, message: '正在打开 B' };
        clock.fakeWindow.setTimeout(() => {
          monitorState = { state: 'waiting_user', active: false, run_seq: monitorState.run_seq, message: 'B窗口已就绪可验证' };
        }, 400);
        return clock.after(60, { started: true, state: 'preparing', message: '正在后台准备', active: false, run_seq: monitorState.run_seq });
      }
      if (url.endsWith('/status')) {
        if (hangNextStatus) {
          hangNextStatus = false;
          return clock.after(5000, { state: 'closed', active: false, run_seq: 0, message: '陈旧关闭快照不可应用' });
        }
        return clock.after(20, () => ({ state: monitorState.state, active: monitorState.active, run_seq: monitorState.run_seq, message: monitorState.message }));
      }
      if (url === '/api/dashboard') {
        return clock.after(20, () => ({ tasks, routes: [], provider_options: ['airchina'], cabin_options: ['economy'], snapshots: [], last_run: { running: false }, run_feedback: { progress: { running: false } } }));
      }
      if (url === '/api/browser-profiles') return clock.after(5, { default_backend: 'chrome', providers: [] });
      return clock.after(5, {});
    },
  });

  try {
    await clock.settle(ctx.handleAirchinaMonitorAction('airchina-recover', keyA));
    hangNextStatus = true;
    void ctx.pollAirchinaMonitorSessionStatus();
    await clock.advance(50);

    await clock.settle(ctx.handleAirchinaMonitorAction('dismiss'));
    assert.equal(ctx.airchinaRecoverySnapshot().hasTimer, false);

    await clock.settle(ctx.handleAirchinaMonitorAction('airchina-recover', keyB));
    await clock.advance(60000);

    const snap = ctx.airchinaRecoverySnapshot();
    const text = dom.registry.get('airchinaMonitorRecoveryText').textContent;
    assert.equal(snap.routeKey, keyB);
    assert.equal(snap.active, true);
    assert.equal(snap.preparing, false);
    assert.equal(snap.preparingSession, false);
    assert.equal(snap.hasTimer, true, 'polling chain still alive 60s later');
    assert.equal(dom.registry.get('airchinaMonitorContinueBtn').disabled, false, 'continue enabled once B session ready');
    assert.ok(text.includes('B窗口已就绪可验证'), text);
    assert.ok(!text.includes('陈旧关闭快照'), text);
  } finally {
    Date.now = origNow;
    cleanup();
  }
});

test('Contract §1: fast batch already finished before first status -> immediate active:false finalizes success without fake startup timeout', async () => {
  const clock = makeVirtualClock();
  const origNow = Date.now;
  Date.now = clock.now;
  const keyA = 'RK-A';
  const initialTask = baseAirchinaTask({ route_key: keyA });
  let tasks = [initialTask];
  let activeObservedCount = 0;
  let statusStartedAfterContinue = null;
  let continueDoneAt = null;
  const toasts = [];

  const { ctx, cleanup, dom } = await makeRecoveryHarness({
    clock, tasks, toasts,
    fetchHandler: (url) => {
      if (url.endsWith('/prepare')) {
        return clock.after(10, { started: true, state: 'waiting_user', message: '可继续查询', active: false, run_seq: 4 });
      }
      if (url.endsWith('/status')) {
        if (continueDoneAt !== null && statusStartedAfterContinue === null) statusStartedAfterContinue = clock.now() - continueDoneAt;
        return clock.after(10, () => {
          // Never active at status fetch completion: batch finished within milliseconds after continue POST.
          return { state: 'ready', active: false, run_seq: 5, message: '国航监控会话可用，可继续复用' };
        });
      }
      if (url.endsWith('/continue')) {
        // Backend contract: run finishes in milliseconds and task A is recovered by the time first status is served.
        tasks = [baseAirchinaTask({ route_key: keyA, status: 'ok', last_error: null, last_error_at: null, error_kind: '', recovery_mode: '', latest_price: 450 })];
        clock.fakeWindow.setTimeout(() => { continueDoneAt = clock.now(); }, 5);
        return clock.after(5, { started: true, route_keys: [keyA], run_seq: 5, message: '已开始继续查询 1 条国航航线' });
      }
      if (url === '/api/dashboard') {
        // Dashboard is slower than status: continue must not block first status poll behind fetchDashboard().
        return clock.after(600, () => ({
          tasks, routes: [], provider_options: ['airchina'], cabin_options: ['economy'], snapshots: [], provider_registry: [{ name: 'airchina' }],
          last_run: { running: false }, run_feedback: { progress: { running: false, errors: [], current_stage: '' }, changes: {} },
        }));
      }
      if (url === '/api/browser-profiles') return clock.after(5, { default_backend: 'chrome', providers: [] });
      return clock.after(5, {});
    },
  });

  try {
    await clock.settle(ctx.handleAirchinaMonitorAction('airchina-recover', keyA));
    await clock.settle(ctx.handleAirchinaMonitorAction('continue'));
    // Track statusActiveObserved via poll of status history: first status poll after continue returned active:false.
    assert.equal(activeObservedCount, 0);
    assert.ok(statusStartedAfterContinue !== null, 'status polled after continue');
    assert.ok(statusStartedAfterContinue < 100, `first status started immediately after continue without waiting for 600ms dashboard (actual ${statusStartedAfterContinue}ms)`);

    const snap = ctx.airchinaRecoverySnapshot();
    assert.equal(snap.continuing, false, 'continuing cleared immediately after active:false finalize');
    assert.equal(snap.sawRunning, false, 'batch never needed to be observed active');
    assert.equal(dom.registry.get('airchinaMonitorRecoveryBanner').hidden, true, 'recovered fast batch auto-collapses banner');
    assert.ok(toasts.some((t) => t.msg === '国航恢复查询已完成'), 'completion toast emitted');
    assert.ok(!toasts.some((t) => /未在预期时间内启动|启动重查超时/.test(t.msg)), 'no fake startup timeout warning toast');
    assert.equal(snap.hasTimer, false);
  } finally {
    Date.now = origNow;
    cleanup();
  }
});

test('R2 P1-3: partial finalize sets summaryTextHold, survives >10s of generic status messages, and clears on new user action', async () => {
  const clock = makeVirtualClock();
  const origNow = Date.now;
  Date.now = clock.now;
  const keyA = 'RK-A', keyB = 'RK-B';
  let tasks = [
    baseAirchinaTask({ route_key: keyA }),
    baseAirchinaTask({ route_key: keyB, origin: 'SHA', destination: 'PEK' }),
  ];
  let statusMode = 'initial';
  const toasts = [];
  let statusCallsAfterFinalize = 0;
  let finalized = false;

  const { ctx, cleanup, dom } = await makeRecoveryHarness({
    clock, tasks, toasts,
    fetchHandler: (url) => {
      if (url.endsWith('/prepare')) return clock.after(10, { started: true, state: 'waiting_user', active: false, run_seq: 1, message: '请在窗口完成验证' });
      if (url.endsWith('/status')) {
        if (finalized) statusCallsAfterFinalize += 1;
        if (statusMode === 'generic') {
          return clock.after(10, { state: 'ready', active: false, run_seq: 2, message: '国航监控会话可用，可继续复用' });
        }
        if (statusMode === 'done') {
          return clock.after(10, { state: 'ready', active: false, run_seq: 2, message: '国航监控会话可用，可继续复用' });
        }
        return clock.after(10, { state: 'waiting_user', active: false, run_seq: 1, message: '请在窗口完成验证' });
      }
      if (url.endsWith('/continue')) {
        // Run completes almost immediately (before first status sees running).
        tasks = [
          baseAirchinaTask({ route_key: keyA, status: 'ok', last_error: null, last_error_at: null, error_kind: '', recovery_mode: '', latest_price: 450 }),
          tasks[1],
        ];
        statusMode = 'done';
        return clock.after(10, { started: true, route_keys: [keyA], run_seq: 2 });
      }
      if (url === '/api/dashboard') {
        return clock.after(10, () => ({
          tasks, routes: [], provider_options: ['airchina'], cabin_options: ['economy'], snapshots: [], provider_registry: [{ name: 'airchina' }],
          last_run: { running: false }, run_feedback: { progress: { running: false, errors: [], current_stage: '' }, changes: {} },
        }));
      }
      if (url === '/api/browser-profiles') return clock.after(5, { default_backend: 'chrome', providers: [] });
      return clock.after(5, {});
    },
  });

  try {
    await clock.settle(ctx.handleAirchinaMonitorAction('airchina-recover', keyA));
    await clock.settle(ctx.handleAirchinaMonitorAction('continue', keyA));
    finalized = true;
    statusMode = 'generic';

    const banner = dom.registry.get('airchinaMonitorRecoveryBanner');
    const textEl = dom.registry.get('airchinaMonitorRecoveryText');
    const partialText = textEl.textContent;
    assert.equal(banner.hidden, false);
    assert.ok(partialText.includes('已恢复 1 条，剩余 1 条未恢复（原因：'), partialText);
    assert.ok(partialText.includes('国航安全验证未通过'), partialText);
    assert.equal(ctx.airchinaRecoverySnapshot().summaryTextHold, partialText);
    assert.equal(ctx.airchinaRecoverySnapshot().continuing, false);

    const statusBefore = statusCallsAfterFinalize;
    await clock.advance(12500); // >10s of normal 3s polling cycles, generic message says session reusable
    assert.ok(statusCallsAfterFinalize - statusBefore >= 3, `polling kept running during hold (saw ${statusCallsAfterFinalize - statusBefore} extra polls)`);
    assert.equal(textEl.textContent, partialText, 'partial summary text still intact after >10s of generic status messages');
    assert.equal(banner.hidden, false, 'banner stays open on partial recovery');

    // New user action re-open/recover clears summaryTextHold.
    statusMode = 'initial';
    await clock.settle(ctx.handleAirchinaMonitorAction('reopen'));
    assert.equal(ctx.airchinaRecoverySnapshot().summaryTextHold, null, 'reopen action clears summaryTextHold');
    await clock.settle(ctx.handleAirchinaMonitorAction('dismiss'));
    assert.equal(ctx.airchinaRecoverySnapshot().summaryTextHold, null, 'dismiss keeps summaryTextHold cleared');
    assert.equal(banner.hidden, true);
  } finally {
    Date.now = origNow;
    cleanup();
  }
});

test('Contract §1: /status.active is sole completion authority; stale dashboard running:false never finalizes early; hidden tab keeps timer', async () => {
  const clock = makeVirtualClock();
  const origNow = Date.now;
  Date.now = clock.now;
  const keyA = 'RK-A';
  let tasks = [baseAirchinaTask({ route_key: keyA })];
  let statusDelayMs = 5;
  let statusCalls = 0;
  let backendRunning = false;
  let dashboardRunning = false;
  let runSeq = 8;

  const { ctx, cleanup, dom } = await makeRecoveryHarness({
    clock, tasks, toasts: [],
    fetchHandler: (url) => {
      if (url.endsWith('/prepare')) return clock.after(5, { started: true, state: 'waiting_user', active: false, run_seq: 8, message: '窗口可验证' });
      if (url.endsWith('/status')) {
        statusCalls += 1;
        return clock.after(statusDelayMs, () => ({
          state: backendRunning ? 'running' : 'waiting_user',
          active: backendRunning,
          run_seq: runSeq,
          message: backendRunning ? '国航：正在查询' : '窗口可验证',
        }));
      }
      if (url.endsWith('/continue')) {
        backendRunning = true;
        runSeq = 9;
        return clock.after(5, { started: true, route_keys: [keyA], run_seq: 9 });
      }
      if (url === '/api/dashboard') {
        return clock.after(5, () => ({
          tasks, routes: [], provider_options: ['airchina'], cabin_options: ['economy'], snapshots: [],
          last_run: { running: dashboardRunning }, run_feedback: { progress: { running: dashboardRunning, current_stage: dashboardRunning ? '国航：阶段A' : '' } },
        }));
      }
      if (url === '/api/browser-profiles') return clock.after(5, { default_backend: 'chrome', providers: [] });
      return clock.after(5, {});
    },
  });

  try {
    await clock.settle(ctx.handleAirchinaMonitorAction('airchina-recover', keyA));
    await clock.settle(ctx.handleAirchinaMonitorAction('continue'));
    assert.equal(ctx.airchinaRecoverySnapshot().continuing, true);
    assert.equal(ctx.airchinaRecoverySnapshot().sawRunning, true, 'immediate status poll already saw running=true');
    statusDelayMs = 30000; // subsequent /status calls hang: run is still active on backend

    // Startup-window race: concurrent dashboard fetch returns stale run_summary.running=false
    // even though monitor active=true already started. Must NEVER finalize from stale dashboard.
    dashboardRunning = false;
    ctx.renderDashboard({
      tasks, routes: [], provider_options: ['airchina'], cabin_options: ['economy'], snapshots: [],
      last_run: { running: false }, run_feedback: { progress: { running: false, current_stage: '' } },
    });
    ctx.syncAirchinaRecoveryAfterDashboard();
    await clock.advance(200);
    assert.equal(ctx.airchinaRecoverySnapshot().continuing, true, 'stale dashboard running:false must never finalize an active batch early');
    assert.equal(dom.registry.get('airchinaMonitorRecoveryBanner').hidden, false);

    // Running dashboard updates stage text only.
    dashboardRunning = true;
    ctx.renderDashboard({
      tasks, routes: [], provider_options: ['airchina'], cabin_options: ['economy'], snapshots: [],
      last_run: { running: true }, run_feedback: { progress: { running: true, current_stage: '国航：阶段A' } },
    });
    assert.equal(ctx.airchinaRecoverySnapshot().sawRunning, true);

    // Once authoritative /status reports active:false after real finish, finalize succeeds.
    statusDelayMs = 5;
    tasks = [baseAirchinaTask({ route_key: keyA, status: 'ok', last_error: null, last_error_at: null, error_kind: '', recovery_mode: '', latest_price: 470 })];
    backendRunning = false;
    dashboardRunning = false;
    await clock.advance(32000);
    const snap = ctx.airchinaRecoverySnapshot();
    assert.equal(snap.continuing, false, 'authoritative /status active:false finalizes completed batch');
    assert.equal(dom.registry.get('airchinaMonitorRecoveryBanner').hidden, true);

    // document.hidden: timer chain continues but skips /status HTTP requests.
    await clock.settle(ctx.handleAirchinaMonitorAction('dismiss'));
    dom.document.hidden = true;
    statusDelayMs = 10;
    await clock.settle(ctx.handleAirchinaMonitorAction('airchina-recover', keyA));
    const midCalls = statusCalls;
    await clock.advance(8000);
    assert.equal(statusCalls, midCalls, 'document.hidden skips /status requests');
    assert.equal(ctx.airchinaRecoverySnapshot().hasTimer, true, 'timer chain continues while document.hidden');
    dom.document.hidden = false;
    await clock.advance(4000);
    assert.ok(statusCalls > midCalls, 'status requests resume after tab becomes visible');
  } finally {
    Date.now = origNow;
    cleanup();
  }
});

test('Contract §1: finalizeAirchinaContinueBatch finalizing guard deduplicates concurrent finalize calls and side effects', async () => {
  const clock = makeVirtualClock();
  const origNow = Date.now;
  Date.now = clock.now;
  const keyA = 'RK-A';
  let tasks = [baseAirchinaTask({ route_key: keyA })];
  let running = false;
  let dashboardCalls = 0;
  const toasts = [];

  const { ctx, cleanup, dom } = await makeRecoveryHarness({
    clock, tasks, toasts,
    fetchHandler: (url) => {
      if (url.endsWith('/prepare')) return clock.after(5, { started: true, state: 'waiting_user', active: false, run_seq: 1, message: '可验证' });
      if (url.endsWith('/status')) return clock.after(5, () => ({ state: running ? 'running' : 'waiting_user', active: running, run_seq: running ? 2 : 1, message: running ? '国航查询中' : '可验证' }));
      if (url.endsWith('/continue')) {
        running = true;
        return clock.after(5, { started: true, route_keys: [keyA], run_seq: 2 });
      }
      if (url === '/api/dashboard') {
        dashboardCalls += 1;
        return clock.after(120, () => ({
          tasks, routes: [], provider_options: ['airchina'], cabin_options: ['economy'], snapshots: [],
          last_run: { running: false }, run_feedback: { progress: { running: false }, changes: {} },
        }));
      }
      if (url === '/api/browser-profiles') return clock.after(5, { default_backend: 'chrome', providers: [] });
      return clock.after(5, {});
    },
  });

  try {
    await clock.settle(ctx.handleAirchinaMonitorAction('airchina-recover', keyA));
    await clock.settle(ctx.handleAirchinaMonitorAction('continue', keyA));
    assert.equal(ctx.airchinaRecoverySnapshot().continuing, true);

    const gen = ctx.airchinaRecoverySnapshot().gen;
    const beforeDash = dashboardCalls;
    const p1 = ctx.finalizeAirchinaContinueBatch(gen);
    const p2 = ctx.finalizeAirchinaContinueBatch(gen);
    assert.equal(ctx.airchinaRecoverySnapshot().finalizing, true, 'finalizing flag set synchronously');
    await clock.advance(500);
    await Promise.all([p1, p2]);
    assert.equal(dashboardCalls - beforeDash, 1, 're-entrant finalize skipped duplicate fetchDashboard');
    assert.equal(ctx.airchinaRecoverySnapshot().finalizing, false, 'finalizing reset after completion');
    assert.equal(ctx.airchinaRecoverySnapshot().continuing, false);
    assert.equal(toasts.filter((t) => t.msg === '部分国航航线未恢复，请查看恢复横幅').length, 1, 'partial warning toast emitted once');
    assert.equal(dom.registry.get('airchinaMonitorRecoveryBanner').hidden, false);
  } finally {
    Date.now = origNow;
    cleanup();
  }
});

test('Contract §1: persistent non-timeout status network errors retry via timer then hit Chinese timeout without marking recovered', async () => {
  const clock = makeVirtualClock();
  const origNow = Date.now;
  Date.now = clock.now;
  const keyA = 'RK-A';
  const task = baseAirchinaTask({ route_key: keyA });
  let failStatus = false;
  let statusCalls = 0;
  const toasts = [];

  const { ctx, cleanup, dom } = await makeRecoveryHarness({
    clock, tasks: [task], toasts,
    fetchHandler: (url) => {
      if (url.endsWith('/prepare')) return clock.after(5, { started: true, state: 'waiting_user', active: false, run_seq: 1, message: '可验证' });
      if (url.endsWith('/status')) {
        statusCalls += 1;
        if (failStatus) return new Promise((_, reject) => clock.fakeWindow.setTimeout(() => reject(new TypeError('Failed to fetch')), 10));
        return clock.after(5, { state: 'waiting_user', active: false, run_seq: 1, message: '可验证' });
      }
      if (url.endsWith('/continue')) return clock.after(5, { started: true, route_keys: [keyA], run_seq: 2 });
      if (url === '/api/dashboard') {
        return clock.after(5, () => ({
          tasks: [task], routes: [], provider_options: ['airchina'], cabin_options: ['economy'], snapshots: [],
          last_run: { running: false }, run_feedback: { progress: { running: false } },
        }));
      }
      if (url === '/api/browser-profiles') return clock.after(5, { default_backend: 'chrome', providers: [] });
      return clock.after(5, {});
    },
  });

  try {
    await clock.settle(ctx.handleAirchinaMonitorAction('airchina-recover', keyA));
    failStatus = true;
    await clock.settle(ctx.handleAirchinaMonitorAction('continue', keyA));
    assert.equal(ctx.airchinaRecoverySnapshot().continuing, true, 'first network failure keeps tracking and retrying');

    const callsBefore = statusCalls;
    await clock.advance(10000); // <20s: timer chain must keep retrying status
    assert.ok(statusCalls > callsBefore + 2, 'timer chain kept retrying status after network failures');
    assert.equal(ctx.airchinaRecoverySnapshot().hasTimer, true);
    assert.equal(ctx.airchinaRecoverySnapshot().continuing, true);

    await clock.advance(12000); // total >20s of continuous failure
    const snap = ctx.airchinaRecoverySnapshot();
    const text = dom.registry.get('airchinaMonitorRecoveryText').textContent;
    assert.equal(snap.continuing, false);
    assert.ok(/超时|网络/.test(text), text);
    assert.ok(!text.includes('Failed to fetch'), text);
    assert.equal(dom.registry.get('airchinaMonitorRecoveryBanner').hidden, false);
    assert.ok(!toasts.some((t) => t.msg === '国航恢复查询已完成'), 'never reports completion on network failure');
    assert.ok(snap.hasTimer, 'timer chain still alive to recover once network returns');
    failStatus = false;
    await clock.advance(3000);
    const recoveredText = dom.registry.get('airchinaMonitorRecoveryText').textContent;
    assert.equal(recoveredText, '可验证', `timeout hold cleared and fresh status message shown once network recovers: ${recoveredText}`);
  } finally {
    Date.now = origNow;
    cleanup();
  }
});

// ============================================================================
// Group B: Rate-limit recover button & app.js airchina-resume-retry delegation (Contract §5)
// ============================================================================

test('Contract §5: renderAirchinaRecoverButton hides resume button under non-rate_limited pause and survives null dashboardState.data', async () => {
  const clock = makeVirtualClock();
  const { ctx, cleanup } = await makeRecoveryHarness({ clock, fetchHandler: () => clock.after(5, {}), toasts: [] });
  try {
    const task = baseAirchinaTask({ route_key: 'RK-RATE', recovery_mode: 'rate_limit_wait', error_kind: 'rate_limit', retry_after_seconds: 0 });
    ctx.dashboardState.data.airchina_query_policy = { paused: true, pause_reason: 'needs_verification', retry_after_seconds: 0 };
    assert.equal(ctx.renderAirchinaRecoverButton(task), '', 'non-rate_limited pause hides row resume button (gate banner handles it)');

    ctx.dashboardState.data.airchina_query_policy = { paused: true, pause_reason: 'blocked', retry_after_seconds: 0 };
    assert.equal(ctx.renderAirchinaRecoverButton(task), '');

    ctx.dashboardState.data.airchina_query_policy = { paused: true, pause_reason: 'rate_limited', retry_after_seconds: 0 };
    const rateHtml = ctx.renderAirchinaRecoverButton(task);
    assert.ok(rateHtml.includes('解除限流暂停并重查') && rateHtml.includes('data-task-action="airchina-resume-retry"'));

    ctx.dashboardState.data.airchina_query_policy = { paused: false, pause_reason: null, retry_after_seconds: 0 };
    const notPausedHtml = ctx.renderAirchinaRecoverButton(task);
    assert.ok(notPausedHtml.includes('data-task-action="airchina-resume-retry"'));

    const coolingHtml = ctx.renderAirchinaRecoverButton({ ...task, retry_after_seconds: 12 });
    assert.ok(coolingHtml.includes('限流冷却中') && coolingHtml.includes('disabled') && !coolingHtml.includes('airchina-resume-retry'));

    const savedData = ctx.dashboardState.data;
    ctx.dashboardState.data = null;
    assert.doesNotThrow(() => ctx.renderAirchinaRecoverButton(task));
    const nullDataHtml = ctx.renderAirchinaRecoverButton(task);
    assert.ok(nullDataHtml.includes('data-task-action="airchina-resume-retry"'), 'null dashboardState.data falls back to rendering retry button safely');
    ctx.dashboardState.data = savedData;
  } finally {
    cleanup();
  }
});

function loadRealAppJsWithStubs({ policy, resumeOk = true }) {
  const code = fs.readFileSync(path.join(__dirname, '..', 'static', 'app.js'), 'utf8')
    .replace(/^import\s+\{([\s\S]*?)\}\s+from\s+["']([^"']+)["'];?\s*$/gm, (_m, names, spec) => `const {${names}} = __deps[${JSON.stringify(spec)}];`)
    .replace(/^export\s+/gm, '')
    .replace(/import\(["']\.\/airchina_experiment\.js["']\)/g, 'Promise.resolve({})');

  const elements = new Map();
  const makeEl = (id) => ({
    id,
    dataset: {},
    style: { setProperty() {} },
    classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
    listeners: {},
    hidden: false,
    disabled: false,
    value: '',
    innerHTML: '',
    textContent: '',
    open: false,
    addEventListener(type, fn) { (this.listeners[type] || (this.listeners[type] = [])).push(fn); },
    removeEventListener() {},
    querySelector: () => null,
    querySelectorAll: () => [],
    closest: () => null,
    contains: () => false,
    focus() {},
    scrollIntoView() {},
    setAttribute() {},
    getAttribute: () => null,
    appendChild(child) { return child; },
  });
  const doc = {
    hidden: false,
    activeElement: null,
    body: makeEl('body'),
    getElementById: (id) => {
      if (!elements.has(id)) elements.set(id, makeEl(id));
      return elements.get(id);
    },
    querySelector: () => null,
    querySelectorAll: () => [],
    createElement: (tag) => makeEl(`created-${tag}`),
    addEventListener() {},
    removeEventListener() {},
  };

  const events = [];
  const toasts = [];
  const resumeBodies = [];
  const runSingleCalls = [];
  let fetchDashboardCalls = 0;

  const noop = () => {};
  const asyncNoop = async () => ({});
  const dashboardState = {
    data: policy === undefined ? null : { tasks: [], routes: [], airchina_query_policy: policy },
  };
  const deps = {
    './airport_ui.js': { enhanceAirportInputs: noop },
    './app/api.js': {
      responseErrorMessage: async (_resp, fallback) => fallback || '请求失败',
      fetchApi: async (url, options = {}) => {
        if (url === '/api/experiments/airchina/policy/resume') {
          events.push('resume');
          resumeBodies.push(options.body ? JSON.parse(options.body) : null);
          return { ok: resumeOk, status: resumeOk ? 200 : 409, json: async () => ({}) };
        }
        return { ok: true, status: 200, json: async () => ({}) };
      },
    },
    './app/store.js': { dashboardState, workspaceState: { activeTab: 'tasks' }, tailState: { results: { loaded: false, items: [] }, job: { items: [] } } },
    './app/common.js': { notifyComplete: (msg, opts) => toasts.push({ msg, opts }), confirmAction: async () => true },
    './app/route_form.js': {
      renderRouteExpansionPreview: noop, addSegmentRow: noop, renderSegmentRows: noop, renumberSegments: noop,
      syncRouteFormRequirements: noop, syncRouteFormVisibility: noop, formatDateInputValue: () => '',
      syncRoundTripDateBounds: noop, syncProviderCapabilities: noop, syncRouteResetButton: noop, syncRouteTypeMode: noop,
      syncAirportInputDisplays: noop, resetRouteForm: noop, fillRouteForm: noop, fillRouteGroupForm: noop,
      submitRouteForm: asyncNoop, deleteRoute: asyncNoop, deleteRouteGroup: asyncNoop, runRouteGroup: asyncNoop,
      toggleAutoQuery: asyncNoop, toggleGroupAutoQuery: asyncNoop,
      runSingleRoute: async (key, provider) => { events.push('runSingle'); runSingleCalls.push([key, provider]); },
      setTripMode: noop, syncTripModeUI: noop, applyQuickDepartureDate: noop, swapRouteAirports: noop,
    },
    './app/dashboard.js': {
      showTaskDetail: noop, toggleTaskGroupExpanded: noop, renderTasks: noop,
      fetchDashboard: async () => { fetchDashboardCalls += 1; },
      renderLogLines: noop, fetchLog: asyncNoop, runAction: asyncNoop, runAsyncQuery: asyncNoop,
      scheduleDashboardPolling: noop, handleAirchinaMonitorAction: asyncNoop,
    },
    './app/browser_profiles.js': { fetchBrowserProfiles: asyncNoop },
    './app/tail_jobs.js': { tailBusy: () => false, initializeTailWorkspace: asyncNoop, showTailError: noop },
    './app/tail_results.js': { renderTailResults: noop },
    './app/workspace.js': { organizeDashboardLayout: noop, setWorkspaceTab: noop },
  };

  const quietConsole = { log: noop, warn: noop, error: noop, info: noop };
  const sandbox = {
    __deps: deps,
    document: doc,
    window: { addEventListener: noop, removeEventListener: noop, setTimeout, clearTimeout, location: { replace: noop }, matchMedia: () => ({ matches: false }), innerWidth: 1280, innerHeight: 900 },
    localStorage: { getItem: () => null, setItem: noop, removeItem: noop },
    setTimeout, clearTimeout,
    setInterval: () => 1,
    clearInterval: noop,
    console: quietConsole,
    Promise, Date, JSON, Number, String, Array, Object,
  };
  const context = vm.createContext(sandbox);
  vm.runInContext(code, context, { filename: 'static/app.js' });

  const table = doc.getElementById('taskTableBody');
  const clickListeners = table.listeners.click || [];
  assert.equal(clickListeners.length, 1, 'app.js registered exactly one click delegation listener on #taskTableBody');

  async function clickResumeRetry(key = 'RK-CLICK') {
    const btn = makeEl('resumeBtn');
    btn.dataset = { taskAction: 'airchina-resume-retry', key };
    btn.disabled = false;
    btn.closest = (sel) => (sel === 'button[data-task-action]' ? btn : null);
    let prevented = false;
    await clickListeners[0]({
      target: btn,
      preventDefault() { prevented = true; },
    });
    return { btn, prevented };
  }

  return { clickResumeRetry, events, toasts, resumeBodies, runSingleCalls, getFetchDashboardCalls: () => fetchDashboardCalls };
}

test('Contract §5 / R2 P1-6: real app.js taskTableBody click airchina-resume-retry under needs_verification pause never resumes or queries', async () => {
  const app = loadRealAppJsWithStubs({ policy: { paused: true, pause_reason: 'needs_verification', retry_after_seconds: 0 } });
  const { btn, prevented } = await app.clickResumeRetry('RK-VERIFY');
  assert.equal(prevented, true);
  assert.equal(app.resumeBodies.length, 0, 'no policy/resume POST issued for non-rate_limited pause');
  assert.equal(app.runSingleCalls.length, 0, 'runSingleRoute NOT called for non-rate_limited pause');
  assert.equal(app.events.length, 0);
  assert.ok(app.toasts.some((t) => t.opts?.kind === 'warning' && String(t.msg).includes('非限流暂停')), JSON.stringify(app.toasts));
  assert.ok(app.getFetchDashboardCalls() >= 1, 'dashboard refreshed after blocked attempt');
  assert.equal(btn.disabled, false, 'button re-enabled after handler');
});

test('Contract §5 / R2 P1-6: real app.js click under rate_limited pause resumes confirmed:true then runSingleRoute; resume failure blocks query', async () => {
  const app = loadRealAppJsWithStubs({ policy: { paused: true, pause_reason: 'rate_limited', retry_after_seconds: 0 } });
  const { btn } = await app.clickResumeRetry('RK-RATE-1');
  assert.deepEqual(app.events, ['resume', 'runSingle'], 'resume happens before single-route query');
  assert.deepEqual(app.resumeBodies, [{ confirmed: true }]);
  assert.deepEqual(app.runSingleCalls, [['RK-RATE-1', 'airchina']]);
  assert.equal(btn.disabled, false);

  const failingResume = loadRealAppJsWithStubs({ policy: { paused: true, pause_reason: 'rate_limited', retry_after_seconds: 0 }, resumeOk: false });
  await failingResume.clickResumeRetry('RK-RATE-2');
  assert.deepEqual(failingResume.events, ['resume'], 'failed resume response prevents runSingleRoute');
  assert.equal(failingResume.runSingleCalls.length, 0);
  assert.ok(failingResume.toasts.some((t) => t.opts?.kind === 'warning'));
});

test('Contract §5: real app.js click when !policy.paused (or null data) calls runSingleRoute directly without resume POST', async () => {
  for (const policy of [{ paused: false, pause_reason: null, retry_after_seconds: 0 }, undefined, null]) {
    const app = loadRealAppJsWithStubs({ policy });
    await app.clickResumeRetry('RK-DIRECT');
    assert.equal(app.resumeBodies.length, 0, 'no resume POST when policy not paused');
    assert.deepEqual(app.runSingleCalls, [['RK-DIRECT', 'airchina']]);
  }
});

// ============================================================================
// Group C: browserProfileState cache refresh & login guide defense (R2 P1-5)
// ============================================================================

test('R2 P1-5: profiles refreshed on recover open, session state/active change and finalize; stale cache cannot show contradicting guide; close restores guide logic', async () => {
  const clock = makeVirtualClock();
  const origNow = Date.now;
  Date.now = clock.now;
  const keyA = 'RK-PROF';
  const acTask = baseAirchinaTask({ route_key: keyA });
  let monitorMode = 'missing'; // missing -> monitor_verify -> closed
  let sessionStatus = { state: 'waiting_user', active: false, run_seq: 0, message: '请在国航窗口完成验证后点击继续' };
  let profileFetches = 0;

  const profilePayload = () => {
    if (monitorMode === 'monitor_verify') {
      return {
        default_backend: 'chrome',
        providers: [{
          provider: 'airchina', login_state: 'locked', chrome_enabled: true,
          active_session_kind: 'monitor_verify',
          window_owner_label: '国航验证恢复窗口（请完成验证后回页面点击继续）',
          chrome_profile: { locked: true, selected_exists: true, selected_ok: true },
          activity: {},
        }],
      };
    }
    return {
      default_backend: 'chrome',
      providers: [{
        provider: 'airchina', login_state: 'missing', chrome_enabled: true,
        active_session_kind: 'none',
        window_owner_label: '',
        chrome_profile: { locked: false, selected_exists: false, selected_ok: false },
        activity: { has_activity: true },
      }],
    };
  };

  const buildDash = () => ({
    tasks: [acTask], routes: [], provider_options: ['airchina', 'ctrip'], provider_registry: [{ name: 'airchina' }], cabin_options: ['economy'], snapshots: [],
    session_hints: monitorMode === 'monitor_verify' ? [] : [{ provider: 'airchina', kind: 'missing', needs_login: true, reason: 'profile not created yet', has_activity: true, message: '当前部署环境尚未登录国航' }],
    last_run: { running: sessionStatus.active }, run_feedback: { progress: { running: sessionStatus.active } },
  });

  const { ctx, cleanup, dom } = await makeRecoveryHarness({
    clock, tasks: [acTask], toasts: [],
    fetchHandler: (url) => {
      if (url === '/api/browser-profiles') {
        profileFetches += 1;
        return clock.after(10, profilePayload);
      }
      if (url.endsWith('/prepare')) {
        monitorMode = 'monitor_verify';
        sessionStatus = { state: 'waiting_user', active: false, run_seq: 0, message: '请在国航窗口完成验证后点击继续' };
        return clock.after(10, { started: true, state: 'waiting_user', active: false, run_seq: 0, message: sessionStatus.message });
      }
      if (url.endsWith('/status')) return clock.after(10, () => sessionStatus);
      if (url === '/api/dashboard') return clock.after(10, buildDash);
      return clock.after(5, {});
    },
  });

  try {
    // Startup: stale profile cache says missing/none and login guide is visible.
    await clock.settle(ctx.fetchBrowserProfiles());
    ctx.renderDashboard(buildDash());
    await clock.advance(50);
    const loginBanner = dom.registry.get('loginGuideBanner');
    assert.equal(loginBanner.hidden, false, 'initial missing profile shows airchina login guide');
    assert.ok(loginBanner.innerHTML.includes('国航尚未准备浏览器档案'), loginBanner.innerHTML);
    const fetchesAtStartup = profileFetches;

    // Open recovery banner via row recover action: prepare opens monitor_verify on backend.
    await clock.settle(ctx.handleAirchinaMonitorAction('airchina-recover', keyA));
    await clock.advance(100); // let best-effort profile refresh promises settle
    const recoveryBanner = dom.registry.get('airchinaMonitorRecoveryBanner');
    assert.equal(recoveryBanner.hidden, false, 'recovery banner open');
    assert.ok(profileFetches > fetchesAtStartup, `/api/browser-profiles refetched on recover/status state change (fetches=${profileFetches}, startup=${fetchesAtStartup})`);
    assert.equal(loginBanner.hidden, true, 'airchina login guide hidden while monitor_verify recovery banner open');
    assert.equal(!loginBanner.hidden && !recoveryBanner.hidden, false, 'two banners never coexist');
    assert.equal(loginBanner.innerHTML.includes('国航尚未准备浏览器档案'), false);
    assert.ok(dom.registry.get('browserProfileList').innerHTML.includes('验证恢复窗口打开中'), 'profile card updated from monitor_verify cache');

    // State/active change only triggers refetch when changed (not on identical repeated polls).
    sessionStatus = { state: 'running', active: true, run_seq: 3, message: '国航后台恢复查询中' };
    const fetchesBeforeRunning = profileFetches;
    await clock.settle(ctx.pollAirchinaMonitorSessionStatus());
    await clock.advance(50);
    const fetchesAfterRunning = profileFetches;
    assert.ok(fetchesAfterRunning > fetchesBeforeRunning, 'active/state transition waiting_user->running triggers profile refresh');

    await clock.settle(ctx.pollAirchinaMonitorSessionStatus());
    await clock.advance(50);
    assert.equal(profileFetches, fetchesAfterRunning, 'unchanged running status on manual poll does not spam /api/browser-profiles');

    // Force stale cache + session_hints contradiction while DOM recovery banner is open: DOM defense still hides airchina guide.
    ctx.browserProfileState.data = { providers: profilePayload().providers.map((p) => ({ ...p, active_session_kind: 'none', login_state: 'missing', chrome_profile: { locked: false, selected_exists: false, selected_ok: false } })) };
    ctx.dashboardState.data.session_hints = [{ provider: 'airchina', kind: 'missing', needs_login: true, has_activity: true }];
    ctx.renderLoginGuideBanner();
    assert.equal(loginBanner.hidden, true, 'open DOM recovery banner forces skipping airchina login guide even with stale cache');

    // Close session: status becomes closed/inactive -> profile refresh; dismiss banner -> login guide logic restored (shows missing guide again).
    monitorMode = 'missing';
    sessionStatus = { state: 'closed', active: false, run_seq: 3, message: '国航验证窗口已关闭' };
    const fetchesBeforeClose = profileFetches;
    await clock.settle(ctx.pollAirchinaMonitorSessionStatus());
    await clock.advance(50);
    assert.ok(profileFetches > fetchesBeforeClose, 'session state/active transition to closed refreshes profiles');

    await ctx.handleAirchinaMonitorAction('dismiss');
    assert.equal(recoveryBanner.hidden, true);
    assert.equal(loginBanner.hidden, false, 'after recovery banner closed and session closed, genuine missing profile guide logic works again');
    assert.equal(ctx.resolveLoginGuide({ profiles: [], hints: [], enabledProviders: ['airchina'], tasks: [] })?.provider ?? null, null);
  } finally {
    Date.now = origNow;
    cleanup();
  }
});

test('R2 P1-5 extra: finalize completion refreshes profiles and monitor_verify profile.active_session_kind alone skips guide', async () => {
  const clock = makeVirtualClock();
  const origNow = Date.now;
  Date.now = clock.now;
  const keyA = 'RK-FIN';
  let tasks = [baseAirchinaTask({ route_key: keyA })];
  let profileFetches = 0;
  let profileReady = false;

  const { ctx, cleanup, dom } = await makeRecoveryHarness({
    clock, tasks, toasts: [],
    fetchHandler: (url) => {
      if (url === '/api/browser-profiles') {
        profileFetches += 1;
        return clock.after(5, {
          default_backend: 'chrome',
          providers: [{
            provider: 'airchina', login_state: profileReady ? 'ready' : 'locked', chrome_enabled: true,
            active_session_kind: profileReady ? 'none' : 'monitor_verify',
            chrome_profile: { locked: !profileReady, selected_exists: true, selected_ok: true }, activity: {},
          }],
        });
      }
      if (url.endsWith('/prepare')) return clock.after(5, { started: true, state: 'waiting_user', active: false, run_seq: 0, message: '可验证' });
      if (url.endsWith('/status')) return clock.after(5, { state: 'ready', active: false, run_seq: 1, message: '完成' });
      if (url.endsWith('/continue')) {
        profileReady = true;
        tasks = [baseAirchinaTask({ route_key: keyA, status: 'ok', last_error: null, last_error_at: null, recovery_mode: '', error_kind: '', latest_price: 430 })];
        return clock.after(5, { started: true, route_keys: [keyA], run_seq: 1 });
      }
      if (url === '/api/dashboard') {
        return clock.after(5, () => ({
          tasks, routes: [], provider_options: ['airchina'], cabin_options: ['economy'], snapshots: [],
          last_run: { running: false }, run_feedback: { progress: { running: false } },
          session_hints: [],
        }));
      }
      return clock.after(5, {});
    },
  });

  try {
    await clock.settle(ctx.handleAirchinaMonitorAction('airchina-recover', keyA));
    const beforeFinalize = profileFetches;
    await clock.settle(ctx.handleAirchinaMonitorAction('continue', keyA));
    await clock.advance(50);
    assert.ok(profileFetches > beforeFinalize, 'finalize completion refreshes /api/browser-profiles');
    assert.equal(dom.registry.get('airchinaMonitorRecoveryBanner').hidden, true);

    // monitor_verify active_session_kind alone (with DOM banner absent) skips airchina guide.
    const guide = ctx.resolveLoginGuide({
      profiles: [{ provider: 'airchina', login_state: 'locked', chrome_enabled: true, active_session_kind: 'monitor_verify', chrome_profile: { locked: true } }],
      hints: [], tasks: [], enabledProviders: ['airchina'],
    });
    assert.equal(guide, null);

    // Airchina waiting guide description no longer contains Ctrip 扫码 wording.
    const waitingGuide = ctx.resolveLoginGuide({
      profiles: [{ provider: 'airchina', login_state: 'locked', chrome_enabled: true, active_session_kind: 'manual_profile', chrome_profile: { locked: true } }],
      hints: [], tasks: [], enabledProviders: ['airchina'],
    });
    assert.equal(waitingGuide?.mode, 'waiting');
    assert.ok(!waitingGuide.description.includes('扫码'), waitingGuide.description);
  } finally {
    Date.now = origNow;
    cleanup();
  }
});

test('Item 10: login guide refresh toast uses actual provider label (no hardcoded 携程) with generic fallback', async () => {
  const clock = makeVirtualClock();
  const origNow = Date.now;
  Date.now = clock.now;

  async function runRefreshClick(providerForButton) {
    const dom = makeDom({ seedIds: ['workspaceTabs', 'browserProfilePanel', 'browserProfileSummary', 'browserProfileList'] });
    const tabs = dom.registry.get('workspaceTabs');
    tabs.querySelector = () => null;
    tabs.querySelectorAll = () => [];
    const toasts = [];
    let profileReady = false;
    const { ctx, cleanup, setOverride } = await createEsmContext({
      localStorage: { getItem: () => null, setItem() {} },
      window: clock.fakeWindow,
      document: dom.document,
    });
    setOverride('app/common.js', 'notifyComplete', (msg, opts) => toasts.push({ msg, opts }));
    setOverride('app/api.js', 'fetchApi', async (url) => {
      if (url === '/api/browser-profiles') {
        return jsonResponse({
          default_backend: 'chrome',
          providers: [{
            provider: 'airchina', login_state: profileReady ? 'ready' : 'missing', chrome_enabled: true, active_session_kind: 'none',
            chrome_profile: { locked: false, selected_exists: profileReady, selected_ok: profileReady }, activity: {},
          }],
        });
      }
      return jsonResponse({});
    });
    try {
      ctx.ensureLoginGuideBanner();
      ctx.dashboardState.data = { tasks: [], routes: [], provider_options: ['airchina'], session_hints: [], last_run: { running: false }, run_feedback: { progress: {} } };
      profileReady = true; // after refresh profile is ready -> guide null
      const refreshBtn = { dataset: { loginGuideAction: 'refresh', ...(providerForButton ? { provider: providerForButton } : {}) } };
      const event = {
        type: 'click',
        target: { closest: (sel) => (sel === '[data-login-guide-action]' ? refreshBtn : null) },
      };
      dom.document.dispatchEvent(event);
      await clock.advance(100);
      return toasts.map((t) => t.msg);
    } finally {
      cleanup();
    }
  }

  const acMsgs = await runRefreshClick('airchina');
  assert.ok(acMsgs.some((m) => m === '国航登录档案已就绪，可以开始查询了'), JSON.stringify(acMsgs));
  assert.ok(!acMsgs.some((m) => m.includes('携程')), 'no hardcoded Ctrip in airchina ready toast');

  const unknownMsgs = await runRefreshClick('');
  assert.ok(unknownMsgs.some((m) => m === '登录档案状态已刷新'), JSON.stringify(unknownMsgs));
});

// ============================================================================
// Group D: Sparkline scope, target hit, monitor metrics & change summary (Contract §3)
// ============================================================================

function sparklinePointCount(html) {
  const m = String(html || '').match(/<polyline[^>]*points="([^"]+)"/);
  if (!m) return 0;
  return m[1].trim().split(/\s+/).filter(Boolean).length;
}

test('Contract §3: renderMiniSparkline with real backend price_kind/raw_payload shapes and strict tax/currency/kind/date scope', async () => {
  const clock = makeVirtualClock();
  const { ctx, cleanup } = await makeRecoveryHarness({ clock, fetchHandler: () => clock.after(5, {}), toasts: [] });
  try {
    const depDate = '2099-05-01';
    const acTask = {
      provider: 'airchina', route_key: 'AC-SK-1', departure_date: depDate, currency: 'CNY',
      price_kind: 'starting_fare',
      quote_terms: { currency: 'CNY', tax_included: false, price_basis: 'per_person', priced_passengers: 1 },
    };
    const acRow = (price, rawKind, qt, rawExtra = {}, useString = true) => {
      const rawPayload = { price_kind: rawKind, quote_terms: qt, ...rawExtra };
      return {
        provider: 'airchina', route_key: acTask.route_key, price, currency: 'CNY', departure_date: depDate,
        observed_at: `2099-01-0${Math.min(9, price % 10 || 1)}T00:00:00Z`,
        raw_payload: useString ? JSON.stringify(rawPayload) : rawPayload,
      };
    };
    const startingQt = { currency: 'CNY', tax_included: false, price_basis: 'per_person', priced_passengers: 1 };
    ctx.dashboardState.data.snapshots = [
      acRow(650, 'starting_fare', startingQt, {}, true),
      acRow(630, 'starting_fare', startingQt, {}, false),
      acRow(620, 'starting_fare', startingQt, {}, true),
      // Non-matching companions that must be excluded:
      acRow(999, 'quote', { ...startingQt, tax_included: true }), // tax mismatch
      { provider: 'airchina', route_key: acTask.route_key, price: 610, currency: 'CNY', departure_date: depDate, observed_at: '2099-01-05T00:00:00Z', quote_terms: { ...startingQt }, price_kind: 'quote' }, // kind mismatch despite same tax=false
      { provider: 'airchina', route_key: acTask.route_key, price: 50, currency: 'USD', departure_date: depDate, observed_at: '2099-01-06T00:00:00Z', raw_payload: JSON.stringify({ price_kind: 'starting_fare', quote_terms: startingQt }) }, // currency mismatch (USD point priced 50 would skew y scale if included)
      { provider: 'airchina', route_key: acTask.route_key, price: 10, currency: 'CNY', departure_date: '2099-06-01', observed_at: '2099-01-07T00:00:00Z', raw_payload: JSON.stringify({ price_kind: 'starting_fare', quote_terms: startingQt }) }, // date mismatch
    ];
    const html = ctx.renderMiniSparkline(acTask);
    assert.ok(html.includes('<svg') && html.includes('task-sparkline down'), html);
    assert.equal(sparklinePointCount(html), 3, 'exactly 3 in-scope starting_fare CNY untaxed same-date points plotted');
    assert.ok(html.includes('（3 次记录）'), 'title count reflects 3 points');

    // Fallback when task.price_kind omitted (airchina defaults to starting_fare per contract).
    const { price_kind: _omit, ...legacyAcTask } = acTask;
    ctx.dashboardState.data.snapshots = [acRow(650, 'starting_fare', startingQt), acRow(640, 'starting_fare', startingQt)];
    assert.ok(ctx.renderMiniSparkline(legacyAcTask).includes('<svg'), 'task.price_kind fallback to starting_fare works for airchina');

    // Strict tax three-branch: task tax=true must NOT mix tax_included=null rows.
    const ctTask = {
      provider: 'ctrip', route_key: 'CT-1', departure_date: depDate, currency: 'CNY',
      quote_terms: { tax_included: true, price_basis: 'per_person' },
    };
    const ctRow = (price, tax, cur = 'CNY') => ({
      provider: 'ctrip', route_key: 'CT-1', departure_date: depDate, currency: cur, price, observed_at: `2027-01-0${price % 10}T00:00:00Z`,
      raw_payload: JSON.stringify({ quote_terms: { tax_included: tax, price_basis: 'per_person' } }),
    });
    ctx.dashboardState.data.snapshots = [ctRow(800, true), ctRow(790, true), ctRow(600, null), ctRow(590, null)];
    assert.equal(sparklinePointCount(ctx.renderMiniSparkline(ctTask)), 2, 'tax=null rows excluded when task tax=true');

    ctx.dashboardState.data.snapshots = [ctRow(800, true), ctRow(600, null)];
    assert.equal(ctx.renderMiniSparkline(ctTask), '', 'only 1 matching point after excluding tax=null -> no sparkline');

    // Currency mismatch never mixes into CNY task.
    ctx.dashboardState.data.snapshots = [ctRow(800, true, 'CNY'), ctRow(750, true, 'USD')];
    assert.equal(ctx.renderMiniSparkline(ctTask), '', 'USD row excluded from CNY task sparkline');

    // date_snapshot_mismatch task never draws misleading current-date sparkline.
    ctx.dashboardState.data.snapshots = [ctRow(800, true), ctRow(790, true)];
    assert.equal(ctx.renderMiniSparkline({ ...ctTask, date_snapshot_mismatch: true }), '');
  } finally {
    cleanup();
  }
});

test('Contract §3: isTaskTargetHit uses backend target_price_hit with price_kind/tax guards', async () => {
  const clock = makeVirtualClock();
  const { ctx, cleanup } = await makeRecoveryHarness({ clock, fetchHandler: () => clock.after(5, {}), toasts: [] });
  try {
    const acLegacyNoTerms = { provider: 'airchina', target_price_hit: true, quote_terms: null, target_price: 600, latest_price: 590 };
    assert.equal(ctx.isTaskTargetHit(acLegacyNoTerms), false, 'airchina without confirmed tax_included=true never green target hit');

    assert.equal(ctx.isTaskTargetHit({ ...acLegacyNoTerms, price_kind: 'starting_fare', quote_terms: { tax_included: false } }), false);
    assert.equal(ctx.isTaskTargetHit({ provider: 'airchina', target_price_hit: true, price_kind: 'starting_fare', quote_terms: { tax_included: true } }), false);
    assert.equal(ctx.isTaskTargetHit({ provider: 'airchina', target_price_hit: true, price_kind: 'quote', quote_terms: { tax_included: true } }), true, 'confirmed tax-included airchina quote can hit');
    assert.equal(ctx.isTaskTargetHit({ provider: 'ctrip', target_price_hit: true, quote_terms: { tax_included: false, price_kind: 'starting_fare' } }), false);
    assert.equal(ctx.isTaskTargetHit({ provider: 'ctrip', target_price_hit: true, quote_terms: { tax_included: true } }), true);
    assert.equal(ctx.isTaskTargetHit({ provider: 'ctrip', target_price_hit: true, quote_terms: { tax_included: true }, date_snapshot_mismatch: true }), false);
  } finally {
    cleanup();
  }
});

test('R2 P1-5 metrics: renderMonitorMetrics 当前最低 only counts tax_included===true and uses honest sub copy', async () => {
  const clock = makeVirtualClock();
  const { ctx, cleanup, dom } = await makeRecoveryHarness({ clock, fetchHandler: () => clock.after(5, {}), toasts: [] });
  try {
    const metricsEl = dom.registry.get('monitorMetrics');
    const untaxedFalse = { ...baseAirchinaTask({ route_key: 'R-UNTAX', latest_price: 400, quote_terms: { tax_included: false } }) };
    const unknownNull = { ...baseAirchinaTask({ route_key: 'R-NULL', latest_price: 500, quote_terms: { tax_included: null } }) };
    const undefinedTax = { ...baseAirchinaTask({ route_key: 'R-UNDEF', latest_price: 450, quote_terms: {} }) };
    const noTerms = { ...baseAirchinaTask({ route_key: 'R-NOTERMS', latest_price: 420, quote_terms: undefined }) };

    ctx.renderMonitorMetrics([untaxedFalse, unknownNull, undefinedTax, noTerms]);
    let cards = metricsEl.innerHTML.match(/<div class="metric-card[^"]*">[\s\S]*?<\/div>/g);
    assert.ok(cards && cards.length === 4, 'four metric cards rendered with unchanged structure');
    assert.ok(cards[1].includes('当前最低'));
    assert.ok(cards[1].includes('metric-value">—<'), cards[1]);
    assert.ok(cards[1].includes('含税口径 · 暂无已确认含税报价'), cards[1]);
    assert.ok(!cards[1].includes('¥400') && !cards[1].includes('¥450') && !cards[1].includes('暂无含税报价'));

    // Add valid CNY tax=true tasks; mismatch & non-CNY excluded from lowest.
    const taxedHigh = { provider: 'ctrip', route_key: 'CT-H', origin: 'PEK', destination: 'CAN', departure_date: '2099-05-01', currency: 'CNY', latest_price: 850, quote_terms: { tax_included: true } };
    const taxedLower = { provider: 'ctrip', route_key: 'CT-L', origin: 'SHA', destination: 'PEK', departure_date: '2099-05-01', currency: 'CNY', latest_price: 760, quote_terms: { tax_included: true } };
    const mismatchCheap = { ...taxedLower, route_key: 'CT-M', latest_price: 300, date_snapshot_mismatch: true };
    const usdCheap = { ...taxedLower, route_key: 'CT-USD', latest_price: 90, currency: 'USD' };
    const legacyCheap = { ...taxedLower, route_key: 'CT-OLD', latest_price: 50, legacy_reference: true };
    ctx.renderMonitorMetrics([untaxedFalse, unknownNull, taxedHigh, taxedLower, mismatchCheap, usdCheap, legacyCheap]);
    cards = metricsEl.innerHTML.match(/<div class="metric-card[^"]*">[\s\S]*?<\/div>/g);
    assert.ok(cards[1].includes('¥760'), cards[1]);
    assert.ok(!cards[1].includes('¥300') && !cards[1].includes('¥90'));
    assert.ok(cards[1].includes('含税口径 · '), cards[1]);
  } finally {
    cleanup();
  }
});

test('Contract §3: renderResultChangeSummary skips incomparable/non-finite deltas, shows 不可比 count and priceTaxSuffix from item quote_terms/price_kind', async () => {
  const clock = makeVirtualClock();
  const { ctx, cleanup, dom } = await makeRecoveryHarness({ clock, fetchHandler: () => clock.after(5, {}), toasts: [] });
  try {
    const container = dom.registry.get('resultChangeSummary');
    const feedback = {
      changes: {
        total_saved_pairs: 6,
        counts: { down: 1, up: 1, same: 0, new: 0, incomparable: 3 },
        top_down: [
          {
            provider: 'ctrip', route_key: 'D1', route_display: '北京 PEK → 上海 SHA', currency: 'CNY',
            previous_price: 900, latest_price: 850, delta_amount: -50, direction: 'down',
            quote_terms: { tax_included: true }, price_kind: 'quote',
          },
          {
            provider: 'ctrip', route_key: 'INC1', route_display: '跨日期航线', currency: 'CNY',
            previous_price: 500, latest_price: 480, delta_amount: null, direction: 'incomparable',
          },
          {
            provider: 'ctrip', route_key: 'BAD-DELTA', route_display: '异常 delta', currency: 'CNY',
            previous_price: 700, latest_price: 650, delta_amount: Number.NaN, direction: 'down',
          },
        ],
        top_up: [
          {
            provider: 'airchina', route_key: 'U1', route_display: '上海 SHA → 成都 TFU', currency: 'CNY',
            previous_price: 400, latest_price: 430, delta_amount: 30, direction: 'up',
            quote_terms: { tax_included: false }, price_kind: 'starting_fare',
          },
          {
            provider: 'ctrip', route_key: 'NULLUP', route_display: '空涨跌', currency: 'CNY',
            previous_price: 200, latest_price: 260, delta_amount: null, direction: 'up',
          },
        ],
      },
    };
    ctx.renderResultChangeSummary(feedback);
    const html = container.innerHTML;
    assert.ok(html.includes('不可比 3 条（跨口径/改期不比较）'), html);
    assert.ok(html.includes('(-50)'), html);
    assert.ok(html.includes('(+30)'), html);
    assert.ok(html.includes('（不含税起价）'), 'priceTaxSuffix applies to item quote_terms/price_kind starting_fare');
    assert.ok(!html.includes('500') || !html.includes('480'), 'incomparable 500->480 pair must not render');
    assert.ok(!html.includes('(-20)') && !html.includes('(-0)'), 'no fake delta arrow for incomparable/null delta');
    assert.ok(!html.includes('异常 delta') && !html.includes('空涨跌') && !html.includes('跨日期航线'), 'incomparable and non-finite delta items skipped');
    // KPI card ids/classes untouched:
    assert.ok(html.includes('<div class="change-kpis">'));

    // A ctrip item with tax_included=false (non-airchina) also gets suffix via quote_terms.
    ctx.renderResultChangeSummary({
      changes: {
        total_saved_pairs: 1,
        counts: { down: 1, up: 0, same: 0, new: 0, incomparable: 0 },
        top_down: [{ provider: 'ctrip', route_key: 'T1', route_display: 'T1', currency: 'CNY', previous_price: 700, latest_price: 600, delta_amount: -100, direction: 'down', quote_terms: { tax_included: false }, price_kind: 'starting_fare' }],
        top_up: [],
      },
    });
    assert.ok(container.innerHTML.includes('¥700 → ¥600（不含税起价） (-100)'), container.innerHTML);
    assert.ok(!container.innerHTML.includes('不可比'));

    // Pure incomparable lists still render card with empty-list placeholder instead of fake arrows.
    ctx.renderResultChangeSummary({
      changes: {
        total_saved_pairs: 2,
        counts: { down: 0, up: 0, same: 0, new: 0, incomparable: 2 },
        top_down: [{ provider: 'ctrip', route_key: 'I1', route_display: 'I1', previous_price: 500, latest_price: 480, currency: 'CNY', delta_amount: null, direction: 'incomparable' }],
        top_up: [],
      },
    });
    assert.ok(container.innerHTML.includes('不可比 2 条（跨口径/改期不比较）'));
    assert.ok(container.innerHTML.includes('这一轮没有出现明显降价。'));
    assert.ok(!container.innerHTML.includes('(-'));
  } finally {
    cleanup();
  }
});

// ============================================================================
// Group E: Polling cadence, focus restore & group row recover button (Items 9, 10)
// ============================================================================

test('R2 P2-3: pollDashboardLoop schedules 1000ms during airchina rate-limit cooldown and 8000ms otherwise', async () => {
  const clock = makeVirtualClock();
  let currentPayload = {
    tasks: [], routes: [], provider_options: ['airchina'], cabin_options: ['economy'], snapshots: [],
    last_run: { running: false }, run_feedback: { progress: { running: false }, changes: {} },
    airchina_query_policy: { paused: false, pause_reason: null, retry_after_seconds: 0 },
  };

  const { ctx, cleanup } = await makeRecoveryHarness({
    clock, toasts: [],
    fetchHandler: (url) => {
      if (url === '/api/log') return clock.after(5, { lines: [] });
      if (url === '/api/browser-profiles') return clock.after(5, { default_backend: 'chrome', providers: [] });
      return clock.after(5, () => currentPayload);
    },
  });

  const currentPollDelay = () => {
    const id = ctx.dashboardState.pollTimer;
    const entry = clock.timers.get(id);
    return entry ? entry.ms : null;
  };

  try {
    ctx.workspaceState.activeTab = 'tasks';
    ctx.dashboardState.data = currentPayload;

    // 1. Cooling task via recovery_mode + retry_after_seconds > 0 -> 1000ms
    currentPayload = {
      ...currentPayload,
      tasks: [{ provider: 'airchina', route_key: 'RK-C', recovery_mode: 'rate_limit_wait', retry_after_seconds: 42 }],
    };
    await clock.settle(ctx.pollDashboardLoop());
    assert.equal(currentPollDelay(), 1000, 'cooling task triggers 1000ms poll');

    // 2. Policy rate_limited paused with retry_after_seconds > 0 (no cooling tasks) -> 1000ms
    currentPayload = {
      ...currentPayload,
      tasks: [],
      airchina_query_policy: { paused: true, pause_reason: 'rate_limited', retry_after_seconds: 20 },
    };
    await clock.settle(ctx.pollDashboardLoop());
    assert.equal(currentPollDelay(), 1000, 'rate_limited policy cooldown triggers 1000ms poll');

    // 3. Non-rate_limited pause with 0 retry seconds -> back to 8000ms
    currentPayload = {
      ...currentPayload,
      airchina_query_policy: { paused: true, pause_reason: 'needs_verification', retry_after_seconds: 0 },
      tasks: [{ provider: 'airchina', route_key: 'RK-C', recovery_mode: 'rate_limit_wait', retry_after_seconds: 0 }],
    };
    await clock.settle(ctx.pollDashboardLoop());
    assert.equal(currentPollDelay(), 8000, 'non-rate-limit pause does not force 1000ms; idle dashboard polls at 8000ms');

    // 4. Cooldown finished -> 8000ms.
    currentPayload = {
      ...currentPayload,
      airchina_query_policy: { paused: false, pause_reason: null, retry_after_seconds: 0 },
      tasks: [],
    };
    await clock.settle(ctx.pollDashboardLoop());
    assert.equal(currentPollDelay(), 8000, 'after cooldown ends poll interval returns to 8000ms');

    // 5. runningNow branch (non-dashboard tab with runningNow) also uses 1000ms during cooldown.
    ctx.workspaceState.activeTab = 'profiles';
    currentPayload = {
      ...currentPayload,
      last_run: { running: true },
      run_feedback: { progress: { running: true }, changes: {} },
      tasks: [{ provider: 'airchina', route_key: 'RK-C', recovery_mode: 'rate_limit_wait', retry_after_seconds: 9 }],
    };
    ctx.dashboardState.data = currentPayload;
    await clock.settle(ctx.pollDashboardLoop());
    assert.equal(currentPollDelay(), 1000, 'cooldown uses 1000ms on runningNow branch as well');
  } finally {
    cleanup();
  }
});

test('R2 P2-3: renderTasks restores keyboard focus to matching rebuilt action button with preventScroll', async () => {
  const clock = makeVirtualClock();
  const keyA = 'RK-FOCUS-A', keyB = 'RK-FOCUS-B';
  let tasks = [
    baseAirchinaTask({ route_key: keyA }),
    baseAirchinaTask({ route_key: keyB, origin: 'SHA', destination: 'PEK' }),
  ];
  const { ctx, cleanup, dom } = await makeRecoveryHarness({ clock, tasks, fetchHandler: () => clock.after(5, {}), toasts: [] });

  try {
    const body = dom.registry.get('taskTableBody');
    ctx.renderTasks(tasks);

    const runBtn = findByAction(dom, 'run-route', keyB);
    assert.ok(runBtn, 'initial run-route button rendered in parsed DOM tree');
    runBtn.focus();

    // Mutate data so taskRenderSignature changes and body.innerHTML rebuild happens.
    tasks = tasks.map((t) => (t.route_key === keyB ? { ...t, latest_price: 512, status: 'ok', last_error: null, recovery_mode: '' } : t));
    ctx.dashboardState.data.tasks = tasks;
    ctx.renderTasks(tasks);

    const active1 = dom.document.activeElement;
    assert.ok(active1 && active1 !== runBtn, 'new DOM element focused (old detached button not reused)');
    assert.equal(body.contains(active1), true, 'focused element is inside rebuilt taskTableBody');
    assert.equal(active1.dataset.taskAction, 'run-route');
    assert.equal(active1.dataset.key, keyB);
    assert.deepEqual(active1.focusCalls.at(-1), { preventScroll: true }, 'focus restored without scrolling page');

    // Recover button (which has data-key but no data-provider) also restores focus.
    const recoverBtn = findByAction(dom, 'airchina-recover', keyA);
    assert.ok(recoverBtn);
    recoverBtn.focus();
    tasks = tasks.map((t) => (t.route_key === keyA ? { ...t, last_error: '国航安全验证仍未通过，请重试' } : t));
    ctx.dashboardState.data.tasks = tasks;
    ctx.renderTasks(tasks);
    const active2 = dom.document.activeElement;
    assert.equal(active2?.dataset?.taskAction, 'airchina-recover');
    assert.equal(active2?.dataset?.key, keyA);

    // activeElement outside table is left untouched.
    const outsideBtn = dom.document.createElement('button');
    dom.document.body.appendChild(outsideBtn);
    outsideBtn.focus();
    tasks = tasks.map((t) => (t.route_key === keyA ? { ...t, last_error: '国航安全验证再次变化' } : t));
    ctx.dashboardState.data.tasks = tasks;
    ctx.renderTasks(tasks);
    assert.equal(dom.document.activeElement, outsideBtn, 'focus outside task table is not stolen');

    // Missing/null activeElement safe.
    dom.document.activeElement = null;
    tasks = tasks.map((t) => (t.route_key === keyA ? { ...t, last_error: '国航安全验证第三次变化' } : t));
    ctx.dashboardState.data.tasks = tasks;
    assert.doesNotThrow(() => ctx.renderTasks(tasks));
  } finally {
    cleanup();
  }
});

test('Item 10: renderTaskGroupRow renders recover button in action stack when exactly 1 airchina verify task, no column change', async () => {
  const clock = makeVirtualClock();
  const keyA = 'RK-GRP-A';
  const acVerify = baseAirchinaTask({ route_key: keyA, recovery_mode: 'verify_in_session', error_kind: 'verify' });
  const ctripOk = { provider: 'ctrip', route_key: 'RK-GRP-C', status: 'ok', latest_price: 500, currency: 'CNY', cabin: 'economy', departure_date: '2099-05-01' };
  const { ctx, cleanup } = await makeRecoveryHarness({ clock, fetchHandler: () => clock.after(5, {}), toasts: [] });
  try {
    const row = ctx.renderTaskGroupRow({ key: 'g1::airchina', group_id: 'g1', group_label: '组1', provider: 'airchina', tasks: [acVerify, ctripOk] });
    const html = row.innerHTML;
    assert.equal((html.match(/<td\b/g) || []).length, 9, 'group row keeps 9 td columns');
    const stack = html.match(/<div class="task-action-stack">([\s\S]*?)<\/div>\s*<\/td>/)?.[1] || '';
    assert.ok(stack.includes('data-task-action="airchina-recover"'), stack);
    assert.ok(stack.includes(`data-key="${keyA}"`), stack);
    assert.ok(stack.includes('data-task-action="run-group"'), 'existing run-group button selector preserved');

    const rowTwo = ctx.renderTaskGroupRow({
      key: 'g2::airchina', group_id: 'g2', group_label: '组2', provider: 'airchina',
      tasks: [acVerify, { ...acVerify, route_key: 'RK-GRP-B' }],
    }).innerHTML;
    const stackTwo = rowTwo.match(/<div class="task-action-stack">([\s\S]*?)<\/div>\s*<\/td>/)?.[1] || '';
    assert.ok(!stackTwo.includes('airchina-recover'), 'multiple verify tasks do not add ambiguous group-level recover button');
    assert.equal((rowTwo.match(/<td\b/g) || []).length, 9);
  } finally {
    cleanup();
  }
});

// ============================================================================
// Group J: Auto-continue after human passes verification in Chrome window
// ============================================================================

function makeAutoVerifyFetch({ clock, keyA, keyB, getCleared, state }) {
  return (url, options = {}) => {
    if (url.endsWith('/prepare')) {
      return clock.after(10, { started: true, state: 'waiting_user', active: false, run_seq: state.monitor.run_seq, message: '窗口等待验证' });
    }
    if (url.endsWith('/status')) {
      return clock.after(5, { ...state.monitor });
    }
    if (url.endsWith('/verify-probe')) {
      state.probeCalls += 1;
      const v = getCleared();
      const isC = typeof v === 'object' ? Boolean(v.cleared) : Boolean(v);
      const ps = typeof v === 'object' ? (v.page_state || (isC ? 'query_page_unverified' : 'needs_verification')) : (isC ? 'query_page_unverified' : 'needs_verification');
      return clock.after(10, {
        cleared: isC,
        page_state: ps,
        pending_route_keys: isC ? [keyA, keyB] : [],
        message: isC ? '验证已通过' : '仍在验证页',
      });
    }
    if (url.endsWith('/monitor-session/continue')) {
      state.continueAttempts = (state.continueAttempts || 0) + 1;
      if (state.rejectContinueStatus) {
        const code = state.rejectContinueStatus;
        return new Promise((resolve) => {
          clock.fakeWindow.setTimeout(() => resolve(jsonResponse({ detail: '已有查询正在运行，请稍后重试' }, { ok: false, status: code })), 10);
        });
      }
      const body = JSON.parse(options.body || '{}');
      state.continueBodies.push(body.route_keys || []);
      const runSeq = (state.monitor.run_seq || 0) + 1;
      state.monitor = { state: 'running', active: true, run_seq: runSeq, message: '正在后台继续查询' };
      clock.fakeWindow.setTimeout(() => {
        state.monitor = {
          state: state.keepUnrecovered ? 'waiting_user' : 'ready',
          active: false, run_seq: runSeq,
          message: state.keepUnrecovered ? '仍在验证' : '国航监控会话可用，可继续复用',
        };
        if (!state.keepUnrecovered) {
          state.tasks = state.tasks.map((t) => (t.provider === 'airchina' ? { ...t, last_error: null, status: 'ok', error_kind: '', recovery_mode: '', latest_price: 700 } : t));
        }
      }, state.batchMs ?? 120);
      return clock.after(15, { started: true, message: '已开始继续查询', route_keys: body.route_keys, run_seq: runSeq });
    }
    if (url === '/api/dashboard') {
      return clock.after(5, {
        tasks: state.tasks, routes: [], provider_options: ['airchina'], cabin_options: ['economy'], snapshots: [],
        last_run: { running: state.monitor.active, current_stage: '' },
        run_feedback: { progress: { running: state.monitor.active, current_stage: '', errors: [] }, changes: {} },
      });
    }
    if (url === '/api/browser-profiles') return clock.after(5, { default_backend: 'chrome', providers: [] });
    return clock.after(5, {});
  };
}

test('auto-continue after verify: two clean probes >=2.5s apart trigger one continue for all pending keys and auto-hide banner', async () => {
  const clock = makeVirtualClock();
  const origNow = Date.now;
  Date.now = clock.now;
  const keyA = 'RK-AUTO-A';
  const keyB = 'RK-AUTO-B';
  const taskA = baseAirchinaTask({ route_key: keyA });
  const taskB = baseAirchinaTask({ route_key: keyB });
  const state = {
    monitor: { state: 'waiting_user', active: false, run_seq: 0, message: '请在窗口完成验证' },
    tasks: [taskA, taskB],
    probeCalls: 0,
    continueBodies: [],
  };
  let clearedNow = false;
  const toasts = [];
  const { ctx, cleanup, dom } = await makeRecoveryHarness({
    clock, tasks: state.tasks, toasts,
    extraSeedIds: ['airchinaMonitorAutoContinueChk', 'airchinaAutoVerifyHint'],
    fetchHandler: makeAutoVerifyFetch({ clock, keyA, keyB, getCleared: () => clearedNow, state }),
  });
  try {
    const banner = ctx.ensureAirchinaMonitorRecoveryBanner();
    assert.ok(banner.innerHTML.includes('id="airchinaMonitorAutoContinueChk" checked'), 'auto-continue checkbox default checked in banner');
    const chk = dom.registry.get('airchinaMonitorAutoContinueChk');
    chk.checked = true;

    await clock.settle(ctx.handleAirchinaMonitorAction('airchina-recover', keyA));
    assert.equal(dom.registry.get('airchinaMonitorRecoveryBanner').hidden, false);

    await clock.advance(6500);
    assert.ok(state.probeCalls >= 1, 'probes run automatically while waiting_user');
    assert.equal(state.continueBodies.length, 0, 'no continue while still on verification page');

    clearedNow = true;
    await clock.advance(9000);
    assert.equal(state.continueBodies.length, 1, 'exactly one continue triggered after two clean probes');
    assert.deepEqual(state.continueBodies[0], [keyA, keyB], 'uses backend probe pending_route_keys, not just clicked routeKey');
    await clock.advance(3000);
    assert.equal(dom.registry.get('airchinaMonitorRecoveryBanner').hidden, true, 'banner auto-hides after all recovered');
    assert.equal(toasts.filter((t) => t.msg === '国航恢复查询已完成').length, 1, 'completion toast once');
    assert.equal(ctx.airchinaRecoverySnapshot().continuing, false);

    await clock.advance(8000);
    assert.equal(state.continueBodies.length, 1, 'no duplicate continue after completion');
  } finally {
    Date.now = origNow;
    cleanup();
  }
});

test('auto-continue after verify: clean streak reset on dirty probe so transient pass never triggers continue', async () => {
  const clock = makeVirtualClock();
  const origNow = Date.now;
  Date.now = clock.now;
  const keyA = 'RK-AUTO-A';
  const keyB = 'RK-AUTO-B';
  const state = {
    monitor: { state: 'waiting_user', active: false, run_seq: 0, message: '请在窗口完成验证' },
    tasks: [baseAirchinaTask({ route_key: keyA }), baseAirchinaTask({ route_key: keyB })],
    probeCalls: 0,
    continueBodies: [],
  };
  let firstServed = false;
  const { ctx, cleanup, dom } = await makeRecoveryHarness({
    clock, tasks: state.tasks, toasts: [],
    extraSeedIds: ['airchinaMonitorAutoContinueChk', 'airchinaAutoVerifyHint'],
    fetchHandler: makeAutoVerifyFetch({
      clock, keyA, keyB,
      getCleared: () => {
        if (!firstServed) { firstServed = true; return true; }
        return false;
      },
      state,
    }),
  });
  try {
    dom.registry.get('airchinaMonitorAutoContinueChk').checked = true;
    await clock.settle(ctx.handleAirchinaMonitorAction('airchina-recover', keyA));
    await clock.advance(10000);
    assert.ok(state.probeCalls >= 3, 'multiple probes ran');
    assert.equal(state.continueBodies.length, 0, 'single transient clean sample never triggers continue');
    assert.equal(ctx.airchinaRecoverySnapshot().autoVerifyCleanCount, 0);
  } finally {
    Date.now = origNow;
    cleanup();
  }

});

test('auto-continue after verify: unchecked toggle disables probing completely and re-checking resumes it', async () => {
  const clock = makeVirtualClock();
  const origNow = Date.now;
  Date.now = clock.now;
  const keyA = 'RK-AUTO-A';
  const keyB = 'RK-AUTO-B';
  const state = {
    monitor: { state: 'waiting_user', active: false, run_seq: 0, message: '请在窗口完成验证' },
    tasks: [baseAirchinaTask({ route_key: keyA }), baseAirchinaTask({ route_key: keyB })],
    probeCalls: 0,
    continueBodies: [],
  };
  const { ctx, cleanup, dom } = await makeRecoveryHarness({
    clock, tasks: state.tasks, toasts: [],
    extraSeedIds: ['airchinaMonitorAutoContinueChk', 'airchinaAutoVerifyHint'],
    fetchHandler: makeAutoVerifyFetch({ clock, keyA, keyB, getCleared: () => true, state }),
  });
  try {
    const actionPromise = ctx.handleAirchinaMonitorAction('airchina-recover', keyA);
    await clock.flush();
    const chk = dom.registry.get('airchinaMonitorAutoContinueChk');
    chk.checked = false;
    await clock.settle(actionPromise);
    await clock.advance(8000);
    assert.equal(state.probeCalls, 0, 'unchecked toggle never calls verify-probe');
    assert.equal(state.continueBodies.length, 0);

    chk.checked = true;
    await clock.advance(9000);
    assert.ok(state.probeCalls >= 2, 're-checking toggle resumes probing');
    assert.equal(state.continueBodies.length, 1, 'auto continue fires after re-enabling');
  } finally {
    Date.now = origNow;
    cleanup();
  }
});

test('auto-continue circuit breaker: failed auto continue on unchanged clean page never loops; re-arms only after new challenge solved', async () => {
  const clock = makeVirtualClock();
  const origNow = Date.now;
  Date.now = clock.now;
  const keyA = 'RK-CB-A';
  const keyB = 'RK-CB-B';
  const state = {
    monitor: { state: 'waiting_user', active: false, run_seq: 0, message: '请在窗口完成验证' },
    tasks: [baseAirchinaTask({ route_key: keyA }), baseAirchinaTask({ route_key: keyB })],
    probeCalls: 0, continueAttempts: 0, continueBodies: [],
    keepUnrecovered: true,
  };
  let pageClean = true;
  const toasts = [];
  const { ctx, cleanup, dom } = await makeRecoveryHarness({
    clock, tasks: state.tasks, toasts,
    extraSeedIds: ['airchinaMonitorAutoContinueChk', 'airchinaAutoVerifyHint'],
    fetchHandler: makeAutoVerifyFetch({
      clock, keyA, keyB, state,
      getCleared: () => pageClean ? true : { cleared: false, page_state: 'needs_verification' },
    }),
  });
  try {
    const openP = ctx.handleAirchinaMonitorAction('airchina-recover', keyA);
    await clock.flush();
    dom.registry.get('airchinaMonitorAutoContinueChk').checked = true;
    await clock.settle(openP);
    await clock.advance(35000);
    assert.equal(state.continueAttempts, 1, `failed auto continue must fire at most once while page unchanged, got ${state.continueAttempts}`);
    assert.equal(ctx.airchinaRecoverySnapshot().autoVerifyHoldUntilChange, true);
    assert.ok(toasts.filter((t) => t.msg === '部分国航航线未恢复，请查看恢复横幅').length <= 1, 'no toast storm');

    // Page returns to a new challenge -> hold clears but clean streak stays 0 until solved.
    pageClean = false;
    await clock.advance(8000);
    assert.equal(state.continueAttempts, 1, 'still no auto continue while verification challenge displayed');
    assert.equal(ctx.airchinaRecoverySnapshot().autoVerifyHoldUntilChange, false, 'hold released once new challenge observed');

    // Human solves new challenge and this time recovery succeeds -> auto continues once more and finishes.
    state.keepUnrecovered = false;
    pageClean = true;
    await clock.advance(12000);
    assert.equal(state.continueAttempts, 2, 'second auto continue allowed after genuine new challenge -> solved');
    assert.equal(dom.registry.get('airchinaMonitorRecoveryBanner').hidden, true, 'banner hides after successful second round');
  } finally {
    Date.now = origNow;
    cleanup();
  }
});

test('auto-continue circuit breaker: HTTP 409 continue rejection fires once in 30s and never spams toasts', async () => {
  const clock = makeVirtualClock();
  const origNow = Date.now;
  Date.now = clock.now;
  const keyA = 'RK-409-A';
  const keyB = 'RK-409-B';
  const state = {
    monitor: { state: 'waiting_user', active: false, run_seq: 0, message: '请在窗口完成验证' },
    tasks: [baseAirchinaTask({ route_key: keyA }), baseAirchinaTask({ route_key: keyB })],
    probeCalls: 0, continueAttempts: 0, continueBodies: [],
    rejectContinueStatus: 409,
  };
  const toasts = [];
  const { ctx, cleanup, dom } = await makeRecoveryHarness({
    clock, tasks: state.tasks, toasts,
    extraSeedIds: ['airchinaMonitorAutoContinueChk', 'airchinaAutoVerifyHint'],
    fetchHandler: makeAutoVerifyFetch({ clock, keyA, keyB, getCleared: () => true, state }),
  });
  try {
    const openP = ctx.handleAirchinaMonitorAction('airchina-recover', keyA);
    await clock.flush();
    dom.registry.get('airchinaMonitorAutoContinueChk').checked = true;
    await clock.settle(openP);
    await clock.advance(30000);
    assert.equal(state.continueAttempts, 1, `409 auto continue must not retry in a loop, got ${state.continueAttempts}`);
    const warnCount = toasts.filter((t) => t.opts && t.opts.kind === 'warning').length;
    assert.ok(warnCount <= 1, `409 rejection warning toast count must stay <=1, got ${warnCount}`);
    assert.equal(ctx.airchinaRecoverySnapshot().autoVerifyHoldUntilChange, true);
  } finally {
    Date.now = origNow;
    cleanup();
  }
});

test('auto-continue dismiss resets clean count and hold flags', async () => {
  const clock = makeVirtualClock();
  const origNow = Date.now;
  Date.now = clock.now;
  const keyA = 'RK-D-A';
  const keyB = 'RK-D-B';
  const state = {
    monitor: { state: 'waiting_user', active: false, run_seq: 0, message: '请在窗口完成验证' },
    tasks: [baseAirchinaTask({ route_key: keyA }), baseAirchinaTask({ route_key: keyB })],
    probeCalls: 0, continueAttempts: 0, continueBodies: [],
    rejectContinueStatus: 409,
  };
  const { ctx, cleanup, dom } = await makeRecoveryHarness({
    clock, tasks: state.tasks, toasts: [],
    extraSeedIds: ['airchinaMonitorAutoContinueChk', 'airchinaAutoVerifyHint'],
    fetchHandler: makeAutoVerifyFetch({ clock, keyA, keyB, getCleared: () => true, state }),
  });
  try {
    const openP = ctx.handleAirchinaMonitorAction('airchina-recover', keyA);
    await clock.flush();
    dom.registry.get('airchinaMonitorAutoContinueChk').checked = true;
    await clock.settle(openP);
    await clock.advance(8000);
    assert.equal(ctx.airchinaRecoverySnapshot().autoVerifyHoldUntilChange, true);
    await clock.settle(ctx.handleAirchinaMonitorAction('dismiss'));
    const snap = ctx.airchinaRecoverySnapshot();
    assert.equal(snap.autoVerifyHoldUntilChange, false);
    assert.equal(snap.autoVerifyCleanCount, 0);
    assert.equal(snap.active, false);
  } finally {
    Date.now = origNow;
    cleanup();
  }
});

test('auto-continue runs and completes while web tab is hidden/covered during recovery', async () => {
  const clock = makeVirtualClock();
  const origNow = Date.now;
  Date.now = clock.now;
  const keyA = 'RK-HID-A';
  const keyB = 'RK-HID-B';
  const state = {
    monitor: { state: 'waiting_user', active: false, run_seq: 0, message: '请在窗口完成验证' },
    tasks: [baseAirchinaTask({ route_key: keyA }), baseAirchinaTask({ route_key: keyB })],
    probeCalls: 0, continueAttempts: 0, continueBodies: [],
  };
  const { ctx, cleanup, dom } = await makeRecoveryHarness({
    clock, tasks: state.tasks, toasts: [],
    extraSeedIds: ['airchinaMonitorAutoContinueChk', 'airchinaAutoVerifyHint'],
    fetchHandler: makeAutoVerifyFetch({ clock, keyA, keyB, getCleared: () => true, state }),
  });
  try {
    await clock.settle(ctx.handleAirchinaMonitorAction('airchina-recover', keyA));
    assert.equal(await documentIsHidden(dom), false);
    dom.document.hidden = true;
    await clock.advance(20000);
    assert.ok(state.continueAttempts >= 1, 'auto continue fired even while web tab hidden');
    assert.equal(dom.registry.get('airchinaMonitorRecoveryBanner').hidden, true, 'banner finalized and hidden while tab still hidden');
    dom.document.hidden = false;
  } finally {
    dom.document.hidden = false;
    Date.now = origNow;
    cleanup();
  }

  async function documentIsHidden(d) { return Boolean(d.document.hidden); }
});
