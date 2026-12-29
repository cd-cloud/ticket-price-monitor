const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { createEsmContext } = require('./esm_ui_harness.cjs');

function makeFakeWindow() {
  let nextId = 1;
  const timers = new Map();
  return {
    timers,
    setTimeout(fn, ms) {
      const id = nextId++;
      timers.set(id, { fn, ms });
      return id;
    },
    clearTimeout(id) { timers.delete(id); },
    addEventListener() {},
    removeEventListener() {},
    matchMedia: () => ({ matches: false }),
    innerWidth: 1280,
    innerHeight: 900,
  };
}

function makeMockDom({ seedIds = [] } = {}) {
  const registry = new Map();

  class FakeElement {
    constructor(tag = 'div', doc = null) {
      this.tagName = String(tag).toUpperCase();
      this._doc = doc;
      this._id = '';
      this._innerHTML = '';
      this._className = '';
      this.textContent = '';
      this.value = '';
      this.title = '';
      this.hidden = false;
      this.disabled = false;
      this.checked = false;
      this.required = false;
      this.open = false;
      this.dataset = {};
      this.style = { setProperty() {}, removeProperty() {} };
      this.parentNode = null;
      this.parentElement = null;
      this.nextSibling = null;
      this.children = [];
      this.attributes = {};
      this.listeners = {};
      this.options = [];
      this.scrollTop = 0;
      this.isConnected = true;
      this.classList = {
        add: (...names) => {
          const set = new Set(this.className.split(/\s+/).filter(Boolean));
          names.forEach((name) => set.add(name));
          this._className = [...set].join(' ');
        },
        remove: (...names) => {
          const set = new Set(this.className.split(/\s+/).filter(Boolean));
          names.forEach((name) => set.delete(name));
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
    set className(value) { this._className = String(value || ''); }

    get id() { return this._id; }
    set id(value) {
      this._id = String(value || '');
      if (this._id && this._doc) this._doc._register(this);
    }

    get nextElementSibling() {
      if (!this.parentNode || !Array.isArray(this.parentNode.children)) return null;
      const idx = this.parentNode.children.indexOf(this);
      return idx >= 0 ? (this.parentNode.children[idx + 1] || null) : null;
    }

    get innerHTML() { return this._innerHTML; }
    set innerHTML(html) {
      this._innerHTML = String(html ?? '');
      this.children = [];
      if (this.tagName === 'SELECT') this.options = [];
      if (!this._doc) return;
      const idRe = /\bid="([^"]+)"/g;
      let match;
      while ((match = idRe.exec(this._innerHTML))) {
        const id = match[1];
        const before = this._innerHTML.slice(0, match.index);
        const tagStart = before.lastIndexOf('<');
        const tagText = tagStart >= 0 ? this._innerHTML.slice(tagStart) : '';
        const tagMatch = /^<([a-zA-Z0-9]+)/.exec(tagText);
        const tagOpenEnd = tagText.indexOf('>');
        const openTag = tagOpenEnd >= 0 ? tagText.slice(0, tagOpenEnd + 1) : tagText;
        const el = new FakeElement(tagMatch ? tagMatch[1] : 'div', this._doc);
        el.id = id;
        el.parentNode = this;
        el.parentElement = this;
        const actionMatch = openTag.match(/data-airchina-recovery-action="([^"]+)"/);
        if (actionMatch) el.dataset.airchinaRecoveryAction = actionMatch[1];
        if (/\shidden(?=[\s>])/.test(openTag)) el.hidden = true;
        if (/\sdisabled(?=[\s>])/.test(openTag)) el.disabled = true;
        const afterMatch = this._innerHTML.slice(match.index + match[0].length);
        const gtIdx = afterMatch.indexOf('>');
        const closeIdx = gtIdx >= 0 ? afterMatch.indexOf('</', gtIdx + 1) : -1;
        if (gtIdx >= 0 && closeIdx > gtIdx) {
          const innerText = afterMatch.slice(gtIdx + 1, closeIdx);
          if (!innerText.includes('<')) el.textContent = innerText;
        }
        this.children.push(el);
      }
    }

    setAttribute(name, value) {
      this.attributes[name] = String(value);
      if (name === 'id') this.id = value;
    }
    getAttribute(name) { return Object.hasOwn(this.attributes, name) ? this.attributes[name] : null; }
    removeAttribute(name) { delete this.attributes[name]; }
    appendChild(child) {
      if (child.parentNode && Array.isArray(child.parentNode.children)) {
        const oldIdx = child.parentNode.children.indexOf(child);
        if (oldIdx >= 0) child.parentNode.children.splice(oldIdx, 1);
      }
      child.parentNode = this;
      child.parentElement = this;
      this.children.push(child);
      if (this.tagName === 'SELECT' && child.tagName === 'OPTION') this.options.push(child);
      if (this._doc && child.id) this._doc._register(child);
      return child;
    }
    insertBefore(child, ref) {
      if (child.parentNode && Array.isArray(child.parentNode.children)) {
        const oldIdx = child.parentNode.children.indexOf(child);
        if (oldIdx >= 0) child.parentNode.children.splice(oldIdx, 1);
      }
      child.parentNode = this;
      child.parentElement = this;
      const idx = ref ? this.children.indexOf(ref) : -1;
      if (idx >= 0) this.children.splice(idx, 0, child);
      else this.children.push(child);
      if (this._doc && child.id) this._doc._register(child);
      return child;
    }
    insertAdjacentElement(position, el) {
      if (el.parentNode && Array.isArray(el.parentNode.children)) {
        const oldIdx = el.parentNode.children.indexOf(el);
        if (oldIdx >= 0) el.parentNode.children.splice(oldIdx, 1);
      }
      el._doc = el._doc || this._doc;
      if (position === 'afterend' || position === 'beforebegin') {
        const parent = this.parentNode || this._doc.body;
        el.parentNode = parent;
        el.parentElement = parent;
        if (parent && Array.isArray(parent.children)) {
          const idx = parent.children.indexOf(this);
          parent.children.splice(position === 'afterend' ? idx + 1 : idx, 0, el);
        }
      } else if (position === 'afterbegin' || position === 'beforeend') {
        el.parentNode = this;
        el.parentElement = this;
        if (position === 'afterbegin') this.children.unshift(el);
        else this.children.push(el);
      }
      if (el.id && this._doc) this._doc._register(el);
      return el;
    }
    remove() {
      if (this.parentNode && Array.isArray(this.parentNode.children)) {
        const idx = this.parentNode.children.indexOf(this);
        if (idx >= 0) this.parentNode.children.splice(idx, 1);
      }
      if (this._id && this._doc) this._doc._byId.delete(this._id);
      this.isConnected = false;
    }
    addEventListener(type, fn) {
      (this.listeners[type] || (this.listeners[type] = [])).push(fn);
    }
    removeEventListener(type, fn) {
      if (!this.listeners[type]) return;
      this.listeners[type] = this.listeners[type].filter((item) => item !== fn);
    }
    dispatchEvent(event) {
      event.target = event.target || this;
      for (const fn of (this.listeners[event.type] || [])) fn(event);
      return true;
    }
    focus() {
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
    scrollIntoView() {}
    closest(selector) {
      let node = this;
      while (node) {
        if (selector === 'button[data-airchina-recovery-action]' && node.tagName === 'BUTTON' && node.dataset.airchinaRecoveryAction) return node;
        if (selector === '.task-workspace' && String(node.className).split(/\s+/).includes('task-workspace')) return node;
        if (selector === 'tr' && node.tagName === 'TR') return node;
        if (selector === 'section' && node.tagName === 'SECTION') return node;
        node = node.parentElement || node.parentNode;
      }
      return null;
    }
    querySelector(selector) {
      if (selector.includes('data-drawer-close')) {
        if (!this._closeBtn) {
          this._closeBtn = new FakeElement('button', this._doc);
          this._closeBtn.setAttribute('data-drawer-close', '');
        }
        return this._closeBtn;
      }
      if (selector === 'input[value="airchina"]:checked') {
        return this.children.find((c) => c.value === 'airchina' && c.checked) || null;
      }
      return this.children.find((c) => selector === '#' + c.id) || null;
    }
    querySelectorAll(selector) {
      if (selector === '[data-drawer-close]') return this.querySelector('data-drawer-close') ? [this._closeBtn] : [];
      if (selector.includes('data-airchina-recovery-action')) {
        return this.children.filter((c) => c.dataset.airchinaRecoveryAction);
      }
      return this.children.filter((c) => selector === '#' + c.id);
    }
    getClientRects() { return [1]; }
  }

  const doc = {
    _byId: registry,
    _register(el) { registry.set(el.id, el); },
    body: null,
    activeElement: null,
    hidden: false,
    createElement: (tag) => new FakeElement(tag, doc),
    getElementById: (id) => registry.get(id) || null,
    addEventListener() {},
    removeEventListener() {},
    querySelector: (sel) => (sel === '.shell' ? doc.body : null),
    querySelectorAll: () => [],
  };
  doc.body = new FakeElement('body', doc);

  for (const id of seedIds) {
    const el = new FakeElement('div', doc);
    el.id = id;
    el.parentNode = doc.body;
    el.parentElement = doc.body;
    doc.body.children.push(el);
  }
  return { document: doc, registry, FakeElement };
}

function jsonResponse(body, { ok = true, status = 200 } = {}) {
  const text = JSON.stringify(body);
  return {
    ok,
    status,
    json: async () => JSON.parse(text),
    text: async () => text,
  };
}

function baseTask(extra = {}) {
  return {
    status: 'ok',
    provider: 'airchina',
    route_key: 'PEK|SHA|2099-05-01||economy|any|1',
    route_type: 'one_way',
    origin: 'PEK',
    destination: 'SHA',
    departure_date: '2099-05-01',
    cabin: 'economy',
    transfer_policy: 'any',
    preferred_airlines: [],
    passengers: 1,
    currency: 'CNY',
    latest_price: null,
    is_expired: false,
    date_snapshot_mismatch: false,
    target_price: null,
    target_price_hit: false,
    auto_query_enabled: false,
    recovery_mode: '',
    error_kind: '',
    retry_after_seconds: 0,
    ...extra,
  };
}

function renderIn(ctx, expr) {
  return vm.runInContext(expr, ctx);
}

test('airchinaIssueKind fallback handles notice/stale/verify/login/gate and never misclassifies non-airchina', async () => {
  const { ctx, cleanup } = await createEsmContext({
    localStorage: { getItem: () => null, setItem() {} },
    window: makeFakeWindow(),
    document: makeMockDom().document,
  }, ['app/api.js', 'app/store.js', 'app/common.js', 'app/browser_profiles.js', 'airport_data.js', 'airport_ui.js', 'app/dashboard.js', 'app/route_form.js']);
  try {
    const check = (text) => renderIn(ctx, `airchinaIssueKind(${JSON.stringify(text)})`);
    assert.equal(check(''), '');
    assert.equal(check(null), '');
    assert.equal(check('国航安全验证未通过，需要人工在浏览器完成验证后重试'), 'verify');
    assert.equal(check('国航页面有待确认的乘机提示，请在浏览器确认后重试'), 'verify');
    assert.equal(check('国航页面提示结果已过期，请重新查询'), 'verify');
    assert.equal(check('国航滑块验证失败'), 'verify');
    assert.equal(check('国航登录态失效，需要重新登录后查询'), 'login');
    assert.equal(check('国航查询保护暂停：限流冷却中'), 'gate');
    assert.equal(check('国航访问受限 HTTP 432'), 'gate');
    assert.equal(check('国航查询超时，可稍后重试'), '');
    assert.equal(check('国航当前无可售直飞航班'), '');
    assert.equal(check('携程乘机提示待确认'), '');
    assert.equal(check('携程要求登录（Ctrip login overlay）'), '');
    assert.equal(renderIn(ctx, `isLoginBlockError('国航登录态失效')`), false);
    assert.equal(renderIn(ctx, `isLoginBlockError('Ctrip login overlay')`), true);
  } finally {
    cleanup();
  }
});

test('renderAirchinaRecoverButton prioritizes recovery_mode and renderTaskErrorSnippet drops old 去处理', async () => {
  const dom = makeMockDom();
  const { ctx, cleanup } = await createEsmContext({
    localStorage: { getItem: () => null, setItem() {} },
    window: makeFakeWindow(),
    document: dom.document,
  });
  try {
    const render = (task) => renderIn(ctx, `renderTaskRow(${JSON.stringify(task)})`);
    const htmlOf = (task) => render(task).innerHTML;

    const verifyHtml = htmlOf(baseTask({
      status: 'error', last_error: '国航页面有待确认的乘机提示，请在浏览器确认后重试',
      error_kind: 'notice', recovery_mode: 'verify_in_session',
    }));
    assert.ok(verifyHtml.includes('data-task-action="airchina-recover"'));
    assert.ok(verifyHtml.includes('处理国航验证并重查'));
    assert.ok(!verifyHtml.includes('open-airchina-tools'));
    assert.ok(!verifyHtml.includes('>去处理</button>'));

    const loginHtml = htmlOf(baseTask({
      status: 'error', last_error: '国航登录态失效', error_kind: 'login', recovery_mode: 'verify_in_session',
    }));
    assert.ok(loginHtml.includes('处理国航登录并重查'));

    const rateHtml = htmlOf(baseTask({
      status: 'error', last_error: '国航查询保护暂停：限流冷却中', error_kind: 'rate_limit',
      recovery_mode: 'rate_limit_wait', retry_after_seconds: 45,
    }));
    assert.ok(rateHtml.includes('限流冷却中'));
    assert.ok(rateHtml.includes('45'));
    assert.ok(rateHtml.includes('disabled'));
    assert.ok(rateHtml.includes('限流冷却中，结束后可一键解除并重查'));
    assert.ok(!rateHtml.includes('data-task-action="airchina-recover"'), 'rate_limit_wait must not trigger session prepare');
    assert.ok(!rateHtml.includes('airchina-resume-retry'));

    const rateZeroHtml = htmlOf(baseTask({
      status: 'error', last_error: '国航查询保护暂停：限流冷却中', error_kind: 'rate_limit',
      recovery_mode: 'rate_limit_wait', retry_after_seconds: 0,
    }));
    assert.ok(rateZeroHtml.includes('解除限流暂停并重查'));
    assert.ok(rateZeroHtml.includes('data-task-action="airchina-resume-retry"'));
    assert.ok(!rateZeroHtml.includes('disabled'));
    assert.ok(!rateZeroHtml.includes('限流冷却中（'));

    for (const mode of ['retry_once', 'none', '']) {
      const html = htmlOf(baseTask({ status: 'error', last_error: '国航查询超时，可稍后重试', error_kind: 'timeout', recovery_mode: mode }));
      assert.ok(!html.includes('airchina-recover'), `mode=${mode} should not render recover button`);
      assert.ok(!html.includes('open-airchina-tools'), 'airchina never renders legacy 去处理');
    }

    // Legacy fallback only when recovery_mode property is absent.
    const legacyTask = baseTask({ status: 'error', last_error: '国航安全验证未通过' });
    delete legacyTask.recovery_mode;
    delete legacyTask.error_kind;
    const legacyHtml = htmlOf(legacyTask);
    assert.ok(legacyHtml.includes('data-task-action="airchina-recover"') && legacyHtml.includes('处理国航验证并重查'));
    assert.ok(!legacyHtml.includes('open-airchina-tools'));

    const legacyTimeout = baseTask({ status: 'error', last_error: '国航查询超时，可稍后重试' });
    delete legacyTimeout.recovery_mode;
    assert.ok(!htmlOf(legacyTimeout).includes('data-task-action="airchina-recover"'));

    const noFlights = render(baseTask({
      status: 'error', last_error: '官网显示当前无直飞航班报价', error_kind: 'no_flights', recovery_mode: 'retry_once',
    }));
    assert.ok(noFlights.className.includes('task-row'));
    assert.ok(noFlights.innerHTML.includes('task-error-muted'));

    const ctripRow = htmlOf(baseTask({
      provider: 'ctrip', status: 'error', last_error: '携程要求登录（Ctrip login overlay）', recovery_mode: undefined,
    }));
    assert.ok(!ctripRow.includes('data-task-action="airchina-recover"'));
    assert.ok(ctripRow.includes('data-login-provider="ctrip"'));

    const xss = htmlOf(baseTask({
      route_key: 'RK"><script>alert(1)</script>', last_error: '国航安全验证 <img src=x onerror=alert(1)>',
      error_kind: 'verify', recovery_mode: 'verify_in_session', target_price: 500, target_price_reference_below: true,
      target_price_scope_note: '<script>x</script>',
    }));
    assert.ok(!xss.includes('<script>') && !xss.includes('<img src=x'));
    assert.ok(xss.includes('&lt;script&gt;'));
  } finally {
    cleanup();
  }
});

test('airchina transfer/passenger/coverage meta never shows 可转机', async () => {
  const dom = makeMockDom();
  const { ctx, cleanup } = await createEsmContext({
    localStorage: { getItem: () => null, setItem() {} },
    window: makeFakeWindow(),
    document: dom.document,
  });
  try {
    const html = renderIn(ctx, `renderTaskRow(${JSON.stringify(baseTask({
      transfer_policy: 'any', effective_transfer_policy: 'direct_only',
      transfer_scope_note: '仅直飞（国航暂不查中转）', passengers: 1, coverage_note: '仅 PEK–SHA 直飞',
    }))}).innerHTML`);
    assert.ok(html.includes('仅直飞'));
    assert.ok(html.includes('1 人'));
    assert.ok(!html.includes('仅 PEK–SHA 直飞'));
    assert.ok(!html.includes('可转机'));

    const fallbackHtml = renderIn(ctx, `renderTaskRow(${JSON.stringify(baseTask({ transfer_policy: 'any' }))}).innerHTML`);
    assert.ok(fallbackHtml.includes('仅直飞') && !fallbackHtml.includes('可转机'));

    const ctripHtml = renderIn(ctx, `renderTaskRow(${JSON.stringify(baseTask({
      provider: 'ctrip', transfer_policy: 'any', passengers: 2, quote_terms: { tax_included: true },
    }))}).innerHTML`);
    assert.ok(ctripHtml.includes('可转机') && ctripHtml.includes('2 人'));

    // Auto switch title includes headed browser note when route includes airchina.
    const autoHtml = renderIn(ctx, `renderTaskAutoCell(${JSON.stringify(baseTask())})`);
    assert.ok(autoHtml.includes('国航自动查询会打开可见浏览器窗口，触发安全验证会暂停保护'));

    // Expired shift bar counts unique route keys, not per-provider task rows.
    const domIds = dom.registry;
    const bar = dom.document.createElement('div');
    bar.id = 'expiredShiftBar';
    dom.document.body.appendChild(bar);
    renderIn(ctx, `renderExpiredShiftBar(${JSON.stringify([
      { route_key: 'RK1', is_expired: true }, { route_key: 'RK1', is_expired: true }, { route_key: 'RK2', is_expired: true },
    ])})`);
    assert.ok(bar.innerHTML.includes('2 条监控航线日期已过'));
    assert.ok(bar.innerHTML.includes('不会自动恢复 12h 自动开关'));
    assert.ok(domIds.get('expiredShiftBar').hidden === false);
  } finally {
    cleanup();
  }
});

test('target_price_reference_below renders amber scope-warn pill, no green row/badge/hitCount', async () => {
  const dom = makeMockDom({ seedIds: ['monitorMetrics'] });
  const { ctx, cleanup } = await createEsmContext({
    localStorage: { getItem: () => null, setItem() {} },
    window: makeFakeWindow(),
    document: dom.document,
  });
  try {
    const refTask = baseTask({
      latest_price: 310, target_price: 350, target_price_reference_below: true, target_price_hit: false,
      quote_terms: { tax_included: false, price_basis: 'per_person', priced_passengers: 1 },
      price_kind: 'starting_fare', target_price_scope_note: '不含税起价口径，机建燃油另计',
    });
    const pill = renderIn(ctx, `renderTargetPricePill(${JSON.stringify(refTask)})`);
    assert.ok(pill.includes('price-change-pill scope-warn'));
    assert.ok(pill.includes('参考低于目标 · 未含税费'));
    assert.ok(!pill.includes('target-hit'));
    assert.ok(pill.includes('不含税起价口径，机建燃油另计'), 'scope note kept in title attribute');

    const row = renderIn(ctx, `renderTaskRow(${JSON.stringify(refTask)})`);
    assert.ok(!row.className.split(/\s+/).includes('target-hit-row'));
    assert.ok(!row.innerHTML.includes('达标（不含税起价）'));

    // Double insurance: even if target_price_hit were erroneously true with tax_included=false, frontend suppresses green.
    const rogueHit = { ...refTask, target_price_hit: true };
    const rogueRow = renderIn(ctx, `renderTaskRow(${JSON.stringify(rogueHit)})`);
    assert.ok(!rogueRow.className.split(/\s+/).includes('target-hit-row'));
    assert.ok(!rogueRow.innerHTML.includes('price-change-pill target-hit'));

    const metricsEl = dom.registry.get('monitorMetrics');
    renderIn(ctx, `renderMonitorMetrics(${JSON.stringify([refTask])})`);
    assert.ok(metricsEl.innerHTML.includes('目标价达标'));
    assert.ok(metricsEl.innerHTML.includes('<strong class="metric-value">0</strong>'));
    assert.ok(metricsEl.innerHTML.includes('另有 1 项参考低于目标（未含税费）'));
    assert.ok(!metricsEl.innerHTML.includes('未设或未达目标价') || metricsEl.innerHTML.includes('另有 1 项'));
    assert.ok(metricsEl.innerHTML.includes('含税口径'));

    // Group rows do not count reference_below in hitBadge or group target-hit-row.
    const groupRow = renderIn(ctx, `renderTaskGroupRow(${JSON.stringify({
      key: 'g1::airchina', group_id: 'g1', group_label: '国航组', provider: 'airchina', tasks: [refTask],
    })})`);
    assert.ok(!groupRow.className.split(/\s+/).includes('target-hit-row'));
    assert.ok(!groupRow.innerHTML.includes('条已达标'));
    assert.ok(groupRow.innerHTML.includes('1 项参考低于目标（未含税费）'));

    const detailGroup = renderIn(ctx, `renderTaskGroupDetailRow(${JSON.stringify({
      key: 'g1::airchina', group_id: 'g1', group_label: '国航组', provider: 'airchina', tasks: [refTask],
    })})`);
    assert.ok(!detailGroup.innerHTML.includes('target-hit-row'));

    // Ctrip tax-included hit stays exactly original.
    const ctripHit = baseTask({
      provider: 'ctrip', latest_price: 520, target_price: 600, target_price_hit: true,
      quote_terms: { tax_included: true, price_basis: 'per_person', priced_passengers: 1 },
    });
    assert.equal(
      renderIn(ctx, `renderTargetPricePill(${JSON.stringify(ctripHit)})`),
      '<span class="price-change-pill target-hit">达标 · 目标 ¥600</span>',
    );
    const ctripMetricsTasks = [ctripHit, refTask];
    renderIn(ctx, `renderMonitorMetrics(${JSON.stringify(ctripMetricsTasks)})`);
    assert.ok(metricsEl.innerHTML.includes('已低于设定目标价 · 另有 1 项参考低于目标（未含税费）'));
    renderIn(ctx, 'renderMonitorMetrics([])', ctx);
  } finally {
    cleanup();
  }
});

test('showTaskDetail renders stale price, targetMeta reference note and in-scope-only history summary/points', async () => {
  const dom = makeMockDom();
  const { ctx, cleanup, setOverride } = await createEsmContext({
    localStorage: { getItem: () => null, setItem() {} },
    window: makeFakeWindow(),
    document: dom.document,
  });
  try {
    const staleTask = baseTask({
      route_key: 'STALE1', status: 'error', latest_price: null, stale_latest_price: 680,
      stale_last_query_time: '2099-05-01T08:00:00+08:00', last_query_time: '2099-05-02T08:00:00+08:00',
      last_error: '国航查询超时，可稍后重试', error_kind: 'timeout', recovery_mode: 'retry_once',
      target_price: 600, target_price_reference_below: false,
      quote_terms: { tax_included: false, price_basis: 'per_person', priced_passengers: 1 },
      price_scope_label: '每成人不含税起价', target_price_scope_note: '不含税起价口径，机建燃油另计',
      transfer_policy: 'any', effective_transfer_policy: 'direct_only', transfer_scope_note: '仅直飞（国航暂不查中转）',
      coverage_note: '仅 PEK–SHA 直飞',
    });
    const refTask = {
      ...staleTask, route_key: 'REF1', latest_price: 550, stale_latest_price: null, last_error: null, status: 'ok',
      target_price: 600, target_price_reference_below: true, target_price_hit: false,
    };
    ctx.dashboardState.data.tasks = [staleTask, refTask];

    let historyPayload = {
      stats: { count: 2, min_price: 680, avg_price: 690, currency: 'CNY', mixed_currencies: true, excluded_count: 3, scope_label: '每成人不含税起价' },
      target_price: 600,
      points: [
        { price: 700, currency: 'CNY', observed_at: '2099-05-01T08:00:00Z', flight_no: 'INCLUDED001', in_scope: true },
        { price: 50, currency: 'CNY', observed_at: '2099-05-01T09:00:00Z', flight_no: 'EXCLUDED999', in_scope: false },
        { price: 680, currency: 'CNY', observed_at: '2099-05-01T10:00:00Z', flight_no: 'INCLUDED002', in_scope: true },
      ],
    };
    setOverride('app/api.js', 'fetchApi', async (url) => {
      if (url.includes('/history')) return jsonResponse(historyPayload);
      throw new Error('unexpected ' + url);
    });

    renderIn(ctx, `showTaskDetail('STALE1', 'airchina')`);
    const bodyHtml = dom.registry.get('drawerBody').innerHTML;
    assert.ok(bodyHtml.includes('上次报价（最近查询失败）'));
    assert.ok(bodyHtml.includes('¥680（不含税起价）'));
    assert.ok(bodyHtml.includes('上次报价时间'));
    assert.ok(!bodyHtml.includes('暂无价格'));
    assert.ok(bodyHtml.includes('仅直飞') && !bodyHtml.includes('可转机'));
    assert.ok(bodyHtml.includes('1 人') && !bodyHtml.includes('仅 PEK–SHA 直飞'));
    assert.ok(bodyHtml.includes('不含税起价口径，机建燃油另计'));

    await new Promise((resolve) => setImmediate(resolve));
    await new Promise((resolve) => setImmediate(resolve));
    const summary1 = dom.registry.get('drawerHistorySummary').textContent;
    assert.ok(summary1.includes('统计同口径同出发日 2 条（已排除 3 条其他口径/日期）'), summary1);
    assert.ok(summary1.includes('仅统计 CNY 币种'), summary1);
    const chart1 = dom.registry.get('drawerHistoryBody').innerHTML;
    assert.ok(chart1.includes('INCLUDED001') && chart1.includes('INCLUDED002'));
    assert.ok(!chart1.includes('EXCLUDED999'), 'in_scope=false point must not be plotted');

    // Without excluded points: original format, reference_below targetMeta wording.
    historyPayload = {
      stats: { count: 1, min_price: 550, avg_price: 550, currency: 'CNY', mixed_currencies: false, excluded_count: 0 },
      target_price: 600,
      points: [{ price: 550, currency: 'CNY', observed_at: '2099-05-01T08:00:00Z', flight_no: 'CA1001', in_scope: true }],
    };
    renderIn(ctx, `showTaskDetail('REF1', 'airchina')`);
    const refBody = dom.registry.get('drawerBody').innerHTML;
    assert.ok(refBody.includes('（参考低于目标，未含税费）'));
    assert.ok(!refBody.includes('（已达标）'));
    await new Promise((resolve) => setImmediate(resolve));
    assert.ok(dom.registry.get('drawerHistorySummary').textContent.includes('共 1 条 · 最低 ¥550'));
  } finally {
    cleanup();
  }
});

test('renderMiniSparkline filters cross-scope and cross-date snapshots including raw_payload JSON', async () => {
  const dom = makeMockDom();
  const { ctx, cleanup } = await createEsmContext({
    localStorage: { getItem: () => null, setItem() {} },
    window: makeFakeWindow(),
    document: dom.document,
  });
  try {
    const task = baseTask({
      latest_price: 600, departure_date: '2099-05-01', price_kind: 'starting_fare',
      quote_terms: { tax_included: false, price_basis: 'per_person', priced_passengers: 1 },
    });
    ctx.dashboardState.data.snapshots = [
      { provider: 'airchina', route_key: task.route_key, price: 700, observed_at: '2026-12-01T00:00:00Z', departure_date: '2099-05-01',
        raw_payload: JSON.stringify({ quote_terms: { tax_included: false, price_basis: 'per_person' }, price_kind: 'starting_fare' }) },
      { provider: 'airchina', route_key: task.route_key, price: 10, observed_at: '2026-12-02T00:00:00Z', departure_date: '2099-05-01',
        quote_terms: { tax_included: true, price_basis: 'per_person' }, price_kind: 'quote' },
      { provider: 'airchina', route_key: task.route_key, price: 5, observed_at: '2026-12-03T00:00:00Z', departure_date: '2099-06-01',
        quote_terms: { tax_included: false, price_basis: 'per_person' }, price_kind: 'starting_fare' },
      { provider: 'airchina', route_key: task.route_key, price: 600, observed_at: '2026-12-04T00:00:00Z', departure_date: '2099-05-01',
        quote_terms: { tax_included: false, price_basis: 'per_person' }, price_kind: 'starting_fare' },
    ];
    const html = renderIn(ctx, `renderMiniSparkline(${JSON.stringify(task)})`);
    assert.ok(html.includes('task-sparkline down'), 'only 700 -> 600 same-scope points drawn');
    const pointsMatch = html.match(/points="([^"]+)"/);
    assert.ok(pointsMatch);
    assert.equal(pointsMatch[1].trim().split(/\s+/).length, 2, 'cross-scope and other-date points excluded');

    // Only cross-scope companions remain -> fewer than 2 in-scope points -> no sparkline.
    ctx.dashboardState.data.snapshots = ctx.dashboardState.data.snapshots.slice(0, 3);
    assert.equal(renderIn(ctx, `renderMiniSparkline(${JSON.stringify(task)})`), '');
  } finally {
    cleanup();
  }
});

function setupRecoveryContext() {
  const dom = makeMockDom({ seedIds: [
    'providerFilter', 'cabinFilter', 'routeSearchInput', 'providerCheckboxes', 'cabinSelect',
    'monitorMetrics', 'taskTableBody', 'taskSummary', 'runProgressSummary', 'cancelRunBtn',
    'resultChangeSummary', 'routeList', 'globalRunStatus', 'runAllBtn', 'reloadBtn', 'tailProviderSelect',
  ] });
  for (const id of ['providerFilter', 'cabinFilter', 'routeSearchInput', 'cabinSelect']) {
    dom.registry.get(id).value = '';
    dom.registry.get(id).tagName = 'SELECT';
  }
  dom.registry.get('providerCheckboxes').querySelectorAll = () => [];
  dom.registry.get('providerCheckboxes').querySelector = () => null;
  dom.registry.get('tailProviderSelect').value = 'both';
  dom.registry.get('runAllBtn').dataset = {};
  dom.registry.get('reloadBtn').dataset = {};
  const tasksSection = new dom.FakeElement('section', dom.document);
  tasksSection.className = 'panel task-workspace';
  dom.document.body.appendChild(tasksSection);
  const gateBanner = new dom.FakeElement('div', dom.document);
  gateBanner.id = 'airchinaGateBanner';
  tasksSection.appendChild(gateBanner);
  const workspaceTabs = new dom.FakeElement('nav', dom.document);
  workspaceTabs.id = 'workspaceTabs';
  dom.document.body.appendChild(workspaceTabs);
  const fakeWindow = makeFakeWindow();
  return { dom, fakeWindow, tasksSection, workspaceTabs };
}

test('recovery state machine: preparing -> waiting_user, global banner across tabs, run_seq running state and full success', async () => {
  const { dom, fakeWindow, tasksSection, workspaceTabs } = setupRecoveryContext();
  const keyA = 'RK-A';
  const toasts = [];
  const calls = [];
  let statusQueue = [
    { state: 'preparing', message: '正在后台准备窗口', active: false, run_seq: 0 },
    { state: 'waiting_user', message: '请在窗口完成滑块验证', active: false, run_seq: 0 },
  ];
  let currentStatus = { state: 'closed', message: '', active: false, run_seq: 0 };
  let tasks = [baseTask({
    route_key: keyA, status: 'error', last_error: '国航安全验证未通过', error_kind: 'verify', recovery_mode: 'verify_in_session',
  })];

  const dashboardPayload = () => ({
    tasks, routes: [], provider_options: ['airchina'], cabin_options: ['economy'],
    last_run: { running: currentStatus.active, errors: [] },
    run_feedback: { progress: { running: currentStatus.active, current_stage: currentStatus.active ? '国航：正在加载航班列表' : '', errors: [] }, changes: {} },
  });

  const { ctx, cleanup, setOverride } = await createEsmContext({
    localStorage: { getItem: () => null, setItem() {} },
    window: fakeWindow,
    document: dom.document,
  });
  try {
    ctx.dashboardState.data = dashboardPayload();
    setOverride('app/common.js', 'notifyComplete', (msg, opts) => toasts.push({ msg, opts }));
    setOverride('app/api.js', 'fetchApi', async (url, options = {}) => {
      calls.push({ url, options });
      if (url.endsWith('/prepare')) {
        return jsonResponse({ started: true, state: 'preparing', message: '正在后台准备窗口', active: false, run_seq: 0 }, { status: 202 });
      }
      if (url.endsWith('/status')) {
        currentStatus = statusQueue.length > 1 ? statusQueue.shift() : statusQueue[0];
        return jsonResponse(currentStatus);
      }
      if (url.endsWith('/continue')) {
        return jsonResponse({ started: true, message: '已开始继续查询 1 条国航航线', route_keys: [keyA], run_seq: 7 });
      }
      if (url === '/api/dashboard') return jsonResponse(dashboardPayload());
      throw new Error('unexpected ' + url);
    });

    const prepareData = await renderIn(ctx, `handleAirchinaMonitorAction('airchina-recover', '${keyA}')`);
    assert.equal(prepareData.state, 'preparing');
    const prepareCall = calls.find((c) => c.url.endsWith('/prepare'));
    assert.deepEqual(JSON.parse(prepareCall.options.body), { route_key: keyA });

    const banner = dom.registry.get('airchinaMonitorRecoveryBanner');
    assert.ok(banner, 'banner created');
    assert.equal(banner.hidden, false);
    assert.equal(banner.parentElement, dom.document.body, 'banner mounted globally outside task panel');
    assert.equal(banner.closest('.task-workspace'), null);
    assert.ok(dom.document.body.children.indexOf(banner) > dom.document.body.children.indexOf(workspaceTabs));
    assert.equal(dom.registry.get('airchinaMonitorRecoveryText').textContent, '正在打开国航浏览器…');
    assert.equal(dom.registry.get('airchinaMonitorContinueBtn').disabled, true, 'continue disabled while preparing');
    assert.equal(fakeWindow.timers.size, 1, 'single timer after prepare');

    await renderIn(ctx, 'pollAirchinaMonitorSessionStatus()');
    assert.equal(dom.registry.get('airchinaMonitorRecoveryText').textContent, '请在窗口完成滑块验证');
    assert.equal(dom.registry.get('airchinaMonitorContinueBtn').disabled, false, 'continue enabled at waiting_user');
    assert.equal(fakeWindow.timers.size, 1, 'still one timer after poll');

    // Switch workspace (tasks section hidden) -> polling continues without hiding banner.
    const statusBeforeSwitch = calls.filter((c) => c.url.endsWith('/status')).length;
    tasksSection.hidden = true;
    await renderIn(ctx, 'pollAirchinaMonitorSessionStatus()');
    assert.equal(banner.hidden, false);
    assert.equal(calls.filter((c) => c.url.endsWith('/status')).length, statusBeforeSwitch + 1, 'status polling continues while tasks tab hidden');
    assert.equal(fakeWindow.timers.size, 1);
    tasksSection.hidden = false;

    // Continue -> running status (even if state string were waiting_user with active=true, active wins).
    statusQueue = [{ state: 'running', active: true, message: '国航：正在加载航班列表', run_seq: 7 }];
    await renderIn(ctx, `handleAirchinaMonitorAction('continue')`);
    assert.equal(JSON.parse(calls.filter((c) => c.url.endsWith('/continue')).pop().options.body).route_keys[0], keyA);
    let snap = ctx.airchinaRecoverySnapshot();
    assert.equal(snap.continuing, true);
    assert.equal(snap.trackSeq, 7);
    assert.ok(dom.registry.get('airchinaMonitorRecoveryText').textContent.includes('国航：正在加载航班列表'));
    assert.equal(dom.registry.get('airchinaMonitorContinueBtn').disabled, true);

    // Even non-standard active=true + state=waiting_user keeps running, never clears continuing.
    statusQueue = [{ state: 'waiting_user', active: true, message: '后台运行中', run_seq: 7 }];
    await renderIn(ctx, 'pollAirchinaMonitorSessionStatus()');
    assert.equal(ctx.airchinaRecoverySnapshot().continuing, true);

    // Stale older run_seq status must not stop tracking current batch.
    statusQueue = [{ state: 'waiting_user', active: false, message: '旧批次状态', run_seq: 6 }];
    await renderIn(ctx, 'pollAirchinaMonitorSessionStatus()');
    assert.equal(ctx.airchinaRecoverySnapshot().continuing, true, 'stale run_seq ignored');

    // Clicking continue again while running must not issue a second POST.
    const continueCountBefore = calls.filter((c) => c.url.endsWith('/continue')).length;
    await renderIn(ctx, `handleAirchinaMonitorAction('continue')`);
    assert.equal(calls.filter((c) => c.url.endsWith('/continue')).length, continueCountBefore);

    // Real finish: active=false state != running + tracked A recovered -> toast & collapse & timer stopped.
    tasks = [{ ...tasks[0], last_error: null, status: 'ok', latest_price: 460, recovery_mode: '' }];
    statusQueue = [{ state: 'ready', active: false, message: '本轮已完成', run_seq: 7 }];
    await renderIn(ctx, 'pollAirchinaMonitorSessionStatus()');
    assert.equal(banner.hidden, true, 'banner collapses when tracked routes all recovered');
    assert.ok(toasts.some((t) => t.msg === '国航恢复查询已完成'));
    assert.equal(ctx.airchinaRecoverySnapshot().hasTimer, false);
  } finally {
    cleanup();
  }
});

test('partial recovery keeps banner and shows remaining reason; timeout failure in tracked keys also not reported as done', async () => {
  const { dom, fakeWindow } = setupRecoveryContext();
  const keyA = 'RK-A', keyB = 'RK-B';
  let statusNow = { state: 'waiting_user', message: '窗口等待验证', active: false, run_seq: 3 };
  let tasks = [
    baseTask({ route_key: keyA, status: 'error', last_error: '国航安全验证未通过', error_kind: 'verify', recovery_mode: 'verify_in_session' }),
    baseTask({ route_key: keyB, status: 'error', last_error: '国航安全验证未通过', error_kind: 'verify', recovery_mode: 'verify_in_session' }),
  ];
  const toasts = [];
  const dashboardPayload = () => ({
    tasks, routes: [], provider_options: ['airchina'], cabin_options: ['economy'],
    last_run: { running: statusNow.active, errors: [] }, run_feedback: { progress: { running: statusNow.active, errors: [] }, changes: {} },
  });

  const { ctx, cleanup, setOverride } = await createEsmContext({
    localStorage: { getItem: () => null, setItem() {} },
    window: fakeWindow,
    document: dom.document,
  });
  try {
    ctx.dashboardState.data = dashboardPayload();
    setOverride('app/common.js', 'notifyComplete', (msg, opts) => toasts.push({ msg, opts }));
    setOverride('app/api.js', 'fetchApi', async (url) => {
      if (url.endsWith('/prepare')) return jsonResponse({ state: 'waiting_user', message: '窗口等待验证', active: false, run_seq: 3 });
      if (url.endsWith('/status')) return jsonResponse(statusNow);
      if (url.endsWith('/continue')) return jsonResponse({ started: true, message: '已开始继续查询', route_keys: [keyA], run_seq: 3 });
      if (url === '/api/dashboard') return jsonResponse(dashboardPayload());
      throw new Error('unexpected ' + url);
    });

    await renderIn(ctx, `handleAirchinaMonitorAction('airchina-recover', '${keyA}')`);
    statusNow = { state: 'running', active: true, message: '国航：正在查询 A', run_seq: 3 };
    await renderIn(ctx, `handleAirchinaMonitorAction('continue')`);
    assert.equal(ctx.airchinaRecoverySnapshot().continuing, true);

    // A succeeds, B was never re-queried and still has last_error.
    tasks = [
      { ...tasks[0], last_error: null, status: 'ok', latest_price: 450 },
      tasks[1],
    ];
    statusNow = { state: 'waiting_user', active: false, message: '窗口仍保留', run_seq: 3 };
    await renderIn(ctx, 'pollAirchinaMonitorSessionStatus()');

    const banner = dom.registry.get('airchinaMonitorRecoveryBanner');
    assert.equal(banner.hidden, false, 'partial recovery keeps banner visible');
    assert.equal(ctx.airchinaRecoverySnapshot().continuing, false);
    const text = dom.registry.get('airchinaMonitorRecoveryText').textContent;
    assert.ok(!text.includes('国航恢复查询已完成'));
    assert.ok(text.includes('已恢复 1 条') && text.includes('剩余 1 条未恢复'), text);
    assert.ok(!toasts.some((t) => t.msg === '国航恢复查询已完成'));
    assert.ok(renderIn(ctx, `renderTaskRow(dashboardState.data.tasks.find(t => t.route_key === '${keyB}')).innerHTML`).includes('data-task-action="airchina-recover"'));

    // Now track BOTH A and B; A still errors with non-verify timeout (airchinaIssueKind=="") -> must NOT be considered recovered.
    tasks = [
      tasks[0],
      { ...tasks[1], recovery_mode: 'verify_in_session' },
    ];
    statusNow = { state: 'running', active: true, message: '国航：批量重查中', run_seq: 4 };
    await renderIn(ctx, `handleAirchinaMonitorAction('continue-all')`);
    assert.equal(ctx.airchinaRecoverySnapshot().trackedRouteKeys.length, 2);
    assert.equal(ctx.airchinaRecoverySnapshot().sawRunning, true);
    tasks = [
      { ...tasks[0], last_error: null, status: 'ok' },
      { ...tasks[1], last_error: '国航查询超时，可稍后重试', error_kind: 'timeout', recovery_mode: 'retry_once' },
    ];
    statusNow = { state: 'ready', active: false, message: '完成', run_seq: 4 };
    await renderIn(ctx, 'pollAirchinaMonitorSessionStatus()');
    assert.equal(banner.hidden, false);
    const text2 = dom.registry.get('airchinaMonitorRecoveryText').textContent;
    assert.ok(text2.includes('剩余 1 条未恢复'), text2);
    assert.ok(text2.includes('国航查询超时'));
    assert.ok(!text2.includes('国航恢复查询已完成'));
  } finally {
    cleanup();
  }
});

test('continue active:false finalizes immediately by trackedRouteKeys; status network timeout shows Chinese error and dismiss cleans timer', async () => {
  const { dom, fakeWindow } = setupRecoveryContext();
  const keyA = 'RK-T';
  let prepareBehavior = 'normal';
  let statusMode = 'waiting';
  let statusCalls = 0;
  let continueSeq = 0;
  const toasts = [];
  const failedTask = () => baseTask({ route_key: keyA, status: 'error', last_error: '国航安全验证未通过', error_kind: 'verify', recovery_mode: 'verify_in_session' });
  let task = failedTask();
  const { ctx, cleanup, setOverride } = await createEsmContext({
    localStorage: { getItem: () => null, setItem() {} },
    window: fakeWindow,
    document: dom.document,
  });
  try {
    ctx.dashboardState.data = {
      tasks: [task], routes: [], provider_options: ['airchina'], cabin_options: ['economy'],
      last_run: { running: false }, run_feedback: { progress: { running: false } }, snapshots: [],
    };
    setOverride('app/common.js', 'notifyComplete', (msg, opts) => toasts.push({ msg, opts }));
    setOverride('app/api.js', 'fetchApi', async (url) => {
      if (url.endsWith('/prepare')) {
        if (prepareBehavior === 'abort') {
          const err = new Error('This operation was aborted');
          err.name = 'AbortError';
          throw err;
        }
        return jsonResponse({ state: 'preparing', message: 'preparing', active: false, run_seq: continueSeq });
      }
      if (url.endsWith('/status')) {
        statusCalls += 1;
        if (statusMode === 'network_fail') {
          const err = new Error('Request timed out');
          err.isTimeout = true;
          throw err;
        }
        if (statusMode === 'finished') {
          return jsonResponse({ state: 'ready', message: '国航监控会话可用，可继续复用', active: false, run_seq: continueSeq });
        }
        return jsonResponse({ state: 'waiting_user', message: '仍未启动', active: false, run_seq: continueSeq });
      }
      if (url.endsWith('/continue')) {
        continueSeq += 1;
        return jsonResponse({ started: true, route_keys: [keyA], run_seq: continueSeq });
      }
      if (url === '/api/dashboard') {
        return jsonResponse({
          tasks: [task], routes: [], provider_options: ['airchina'], cabin_options: ['economy'],
          last_run: { running: false }, run_feedback: { progress: { running: false } }, snapshots: [],
        });
      }
      if (url === '/api/browser-profiles') return jsonResponse({ default_backend: 'chrome', providers: [] });
      throw new Error('unexpected ' + url);
    });

    // Abort on prepare -> Chinese timeout text, immediate status pull, no English abort toast.
    prepareBehavior = 'abort';
    await renderIn(ctx, `handleAirchinaMonitorAction('airchina-recover', '${keyA}')`);
    const textAfterAbort = dom.registry.get('airchinaMonitorRecoveryText').textContent;
    assert.ok(!/abort/i.test(textAfterAbort), textAfterAbort);
    assert.ok(statusCalls >= 1, 'status checked immediately after abort');

    // Contract §1: POST /continue 200 guarantees backend active=True until run finishes; active:false afterwards means run finished (fast batch).
    prepareBehavior = 'normal';
    statusMode = 'waiting';
    task = failedTask();
    await renderIn(ctx, `handleAirchinaMonitorAction('airchina-recover', '${keyA}')`);
    statusMode = 'finished'; // never observed running, run already completed before first post-continue status
    await renderIn(ctx, `handleAirchinaMonitorAction('continue')`);
    let snap = ctx.airchinaRecoverySnapshot();
    assert.equal(snap.continuing, false, 'active:false after continue 200 finalizes immediately without waiting 20s');
    assert.equal(snap.sawRunning, false);
    const banner = dom.registry.get('airchinaMonitorRecoveryBanner');
    const failText = dom.registry.get('airchinaMonitorRecoveryText').textContent;
    assert.equal(banner.hidden, false, 'unrecovered tracked task keeps banner open');
    assert.ok(failText.includes('已恢复 0 条') && failText.includes('剩余 1 条未恢复') && failText.includes('国航安全验证未通过'), failText);
    assert.ok(!failText.includes('启动') && !failText.includes('超时'), failText);

    // Fast batch that actually recovered tracked task -> immediate success collapse + completion toast.
    task = { ...task, last_error: null, last_error_at: null, status: 'ok', latest_price: 460, recovery_mode: '', error_kind: '' };
    statusMode = 'finished';
    await renderIn(ctx, `handleAirchinaMonitorAction('continue', '${keyA}')`);
    snap = ctx.airchinaRecoverySnapshot();
    assert.equal(snap.continuing, false);
    assert.equal(banner.hidden, true, 'tracked task recovered in fast batch collapses banner immediately');
    assert.ok(toasts.some((t) => t.msg === '国航恢复查询已完成'), 'completion toast emitted for fast-finished recovered batch');

    // Persistent status network failure/timeout while continuing must NOT be treated as success or fake start-timeout.
    task = failedTask();
    statusMode = 'waiting';
    await renderIn(ctx, `handleAirchinaMonitorAction('airchina-recover', '${keyA}')`);
    const toastsBeforeNetFail = toasts.length;
    statusMode = 'network_fail';
    await renderIn(ctx, `handleAirchinaMonitorAction('continue')`);
    assert.equal(ctx.airchinaRecoverySnapshot().continuing, true, 'network failure alone never finalizes run as complete');
    const transientText = dom.registry.get('airchinaMonitorRecoveryText').textContent;
    assert.ok(/超时|网络异常/.test(transientText) && !/abort/i.test(transientText), transientText);
    assert.equal(banner.hidden, false);

    const realNow = Date.now;
    Date.now = () => realNow() + 21000;
    try {
      await renderIn(ctx, 'pollAirchinaMonitorSessionStatus()');
    } finally {
      Date.now = realNow;
    }
    snap = ctx.airchinaRecoverySnapshot();
    assert.equal(snap.continuing, false, 'persistent status network timeout exits continuing state via timeout path');
    const timeoutText = dom.registry.get('airchinaMonitorRecoveryText').textContent;
    assert.ok(timeoutText.includes('超时') && timeoutText.includes('网络') && !/abort/i.test(timeoutText), timeoutText);
    assert.ok(!toasts.slice(toastsBeforeNetFail).some((t) => t.msg === '国航恢复查询已完成'), 'network failure never emits completion toast');
    assert.equal(banner.hidden, false);
    assert.equal(snap.hasTimer, true, 'polling chain stays scheduled after network timeout while banner open');

    await renderIn(ctx, `handleAirchinaMonitorAction('dismiss')`);
    assert.equal(dom.registry.get('airchinaMonitorRecoveryBanner').hidden, true);
    assert.equal(ctx.airchinaRecoverySnapshot().hasTimer, false);
    const remainingIds = Array.from(fakeWindow.timers.keys());
    assert.ok(remainingIds.every((id) => id === ctx.dashboardState.pollTimer), 'recovery timer cleaned on dismiss (only dashboard poll timer may remain)');
  } finally {
    cleanup();
  }
});

test('runAsyncQuery and runStartToastMessage handle started:false, running:false and skipped_count', async () => {
  const { dom } = setupRecoveryContext();
  const { ctx, cleanup, setOverride } = await createEsmContext({
    localStorage: { getItem: () => null, setItem() {} },
    window: makeFakeWindow(),
    document: dom.document,
  });
  try {
    const toasts = [];
    setOverride('app/common.js', 'notifyComplete', (msg) => toasts.push(msg));
    setOverride('app/api.js', 'fetchApi', async (url) => {
      if (url.includes('run-once')) {
        return jsonResponse({ running: false, started: false, message: '没有可查询的目标：航线已过期或平台已停用', skipped_count: 2 });
      }
      if (url === '/api/dashboard') {
        return jsonResponse({ tasks: [], routes: [], provider_options: [], cabin_options: [], last_run: { running: false }, run_feedback: { progress: {} } });
      }
      if (url === '/api/log') return jsonResponse({ lines: [] });
      throw new Error('unexpected ' + url);
    });
    await renderIn(ctx, `runAsyncQuery('/api/run-once', '已开始查询全部航线')`);
    assert.ok(toasts.some((m) => m === '没有可查询的目标：航线已过期或平台已停用'));
    assert.ok(!toasts.includes('已开始查询全部航线'));

    const withSkip = renderIn(ctx, `runStartToastMessage({ started: true, running: true, skipped_count: 2, skipped_summary: '平台停用跳过 2 个目标' }, '已开始查询')`);
    assert.ok(withSkip.includes('已开始查询') && withSkip.includes('平台停用跳过 2 个目标'));

    // runAllBtn disabled with title when all routes expired.
    const runAllBtn = { disabled: false, textContent: '', title: '', dataset: {} };
    const origGet = dom.document.getElementById;
    dom.document.getElementById = (id) => (id === 'runAllBtn' ? runAllBtn : origGet(id));
    renderIn(ctx, `renderDashboard(${JSON.stringify({
      tasks: [], routes: [{ route_key: 'R1', is_expired: true }], provider_options: [], cabin_options: [],
      last_run: { running: false }, run_feedback: { progress: { running: false } },
    })})`);
    assert.equal(runAllBtn.disabled, true);
    assert.ok(runAllBtn.title.includes('全部航线日期已过'));
    dom.document.getElementById = origGet;
  } finally {
    cleanup();
  }
});

test('resolveLoginGuide skips non-manual airchina active_session_kind and profile cards show session status & labels', async () => {
  const { ctx, cleanup } = await createEsmContext({
    localStorage: { getItem: () => null, setItem() {} },
    window: makeFakeWindow(),
    document: { getElementById: () => null, addEventListener() {} },
  }, ['app/store.js', 'app/browser_profiles.js']);
  try {
    for (const kind of ['formal_query', 'experiment', 'monitor_verify']) {
      const guide = renderIn(ctx, `resolveLoginGuide(${JSON.stringify({
        profiles: [{ provider: 'airchina', login_state: 'locked', chrome_enabled: true, active_session_kind: kind, chrome_profile: { locked: true } }],
        hints: [], tasks: [],
      })})`);
      assert.equal(guide, null, `${kind} must not produce close-window login guide`);
    }
    const manualGuide = renderIn(ctx, `resolveLoginGuide(${JSON.stringify({
      profiles: [{ provider: 'airchina', login_state: 'locked', chrome_enabled: true, active_session_kind: 'manual_profile', chrome_profile: { locked: true } }],
      hints: [], tasks: [],
    })})`);
    assert.equal(manualGuide?.mode, 'waiting', 'manual_profile window still allowed to show waiting guide');

    const cardHtml = renderIn(ctx, `renderBrowserProfileCard(${JSON.stringify({
      provider: 'airchina', login_state: 'ready', chrome_enabled: true,
      active_session_kind: 'monitor_verify', window_owner_label: '国航验证恢复窗口（请完成验证后回页面点击继续）',
      chrome_profile: { locked: true, selected_exists: true, selected_ok: true },
    })})`);
    assert.ok(cardHtml.includes('打开国航浏览器'));
    assert.ok(cardHtml.includes('会话/验证状态'));
    assert.ok(cardHtml.includes('国航公开查价无需账号密码，验证通过即可查询'));
    assert.ok(cardHtml.includes('国航验证恢复窗口（请完成验证后回页面点击继续）'));
    assert.ok(cardHtml.includes('无需关闭窗口'));
    assert.ok(!cardHtml.includes('登录 / 打开浏览器'));
  } finally {
    cleanup();
  }
});

test('providerIncompatibilityReason and syncProviderCapabilities surface airchina reasons on auto-uncheck', async () => {
  const makeCheckbox = (value, checked = false) => {
    const reasonEl = { textContent: '', hidden: true };
    const pill = {
      dataset: {}, title: '', className: '', reasonEl,
      classList: { add() {}, remove() {}, toggle() {} },
      removeAttribute() {},
      querySelector: (sel) => (sel === '.provider-reason' ? reasonEl : null),
    };
    return {
      value, checked, disabled: false, dataset: {},
      closest: (sel) => (sel === '.provider-pill' ? pill : null),
    };
  };

  for (const scenario of [
    { name: 'round trip', apply: (els) => { els.returnDateInput.value = '2099-05-05'; }, expectReason: '仅支持单程' },
    { name: 'multi city', apply: (els) => { els.routeTypeSelect.value = 'multi_city'; }, expectReason: '不支持多程' },
    { name: 'passengers 2', apply: (els) => { els.passengersInput.value = '2'; }, expectReason: '最多 1 人' },
    { name: 'city code BJS', apply: (els) => { els.originInput.value = 'BJS'; }, expectReason: '需明确机场码' },
  ]) {
    const airchinaCb = makeCheckbox('airchina', true);
    const ctripCb = makeCheckbox('ctrip', true);
    const providerCheckboxes = {
      querySelectorAll: (sel) => (sel === 'input[type="checkbox"]' ? [airchinaCb, ctripCb] : []),
      querySelector: (sel) => (sel === 'input[value="airchina"]:checked' && airchinaCb.checked ? airchinaCb : null),
    };
    const els = {
      routeTypeSelect: { value: 'one_way' },
      returnDateInput: { value: '' },
      passengersInput: { value: '1' },
      transferPolicySelect: { value: 'any' },
      airlinesInput: { value: '' },
      originInput: { value: 'PEK' },
      destinationInput: { value: 'SHA' },
      providerCheckboxes,
      providerCapabilityHint: { hidden: true, textContent: '' },
      airchinaRouteHint: { hidden: true, textContent: '国航仅支持单程直飞、1 成人' },
      routeGroupEnabled: { checked: false },
    };
    const { ctx, cleanup } = await createEsmContext({
      localStorage: { getItem: () => null, setItem() {} },
      window: makeFakeWindow(),
      document: {
        getElementById: (id) => els[id] || null,
        querySelectorAll: (sel) => (sel === '.segment-row' ? [] : []),
        querySelector: () => null,
        addEventListener() {},
      },
    }, ['app/api.js', 'app/store.js', 'app/common.js', 'app/dashboard.js', 'app/route_form.js', 'airport_data.js', 'airport_ui.js']);
    try {
      ctx.dashboardState.data.provider_registry = [
        {
          name: 'airchina', supports_multi_city: false, supports_round_trip: false, max_passengers: 1,
          supports_transfer_filter: true, supports_transfer_only: false, supports_airline_filter: true,
          requires_explicit_airport: true,
        },
      ];
      scenario.apply(els);
      const reason = renderIn(ctx, `providerIncompatibilityReason('airchina')`, ctx);
      assert.ok(reason.includes(scenario.expectReason), `${scenario.name}: ${reason}`);
      renderIn(ctx, 'syncProviderCapabilities()', ctx);
      assert.equal(airchinaCb.checked, false);
      assert.equal(airchinaCb.disabled, true);
      assert.equal(els.providerCapabilityHint.hidden, false);
      assert.ok(els.providerCapabilityHint.textContent.includes(`国航（${scenario.expectReason}`), els.providerCapabilityHint.textContent);
      renderIn(ctx, 'syncProviderCapabilities()', ctx);
      assert.equal(els.providerCapabilityHint.hidden, false, `${scenario.name}: repeated dashboard polling must not wipe capability hint`);
      assert.ok(els.providerCapabilityHint.textContent.includes(scenario.expectReason));
      if (scenario.name === 'round trip') {
        els.returnDateInput.value = '';
        renderIn(ctx, 'syncProviderCapabilities()', ctx);
        assert.equal(airchinaCb.checked, true);
        assert.equal(airchinaCb.disabled, false);
        assert.equal(els.providerCapabilityHint.hidden, true);
      }
    } finally {
      cleanup();
    }
  }
});

test('validateRouteFormFields rejects airchina departure date beyond today+365 with focus on date input', async () => {
  const els = {
    routeTypeSelect: { value: 'one_way' },
    returnDateInput: { value: '' },
    departureDateInput: { value: '2099-01-01', classList: { add() {}, remove() {} }, closest: () => null, scrollIntoView() {}, focus() { els._focused = true; } },
    originInput: { value: 'PEK' },
    destinationInput: { value: 'SHA' },
    targetPriceInput: { value: '' },
    routeFieldError: { textContent: '', hidden: true },
    providerCheckboxes: { classList: { add() {}, remove() {} } },
    routeGroupEnabled: { checked: false },
    _focused: false,
  };
  const { ctx, cleanup } = await createEsmContext({
    localStorage: { getItem: () => null, setItem() {} },
    window: { setTimeout: (fn) => { fn(); return 0; }, clearTimeout() {} },
    document: {
      getElementById: (id) => els[id] || null,
      querySelector: () => null,
      querySelectorAll: (sel) => {
        if (sel === '.field-invalid') return [];
        if (sel === '#providerCheckboxes input[type="checkbox"]:checked:not(:disabled)') return [{ value: 'airchina' }];
        return [];
      },
      addEventListener() {},
    },
  }, ['app/api.js', 'app/store.js', 'app/common.js', 'app/dashboard.js', 'app/route_form.js', 'airport_data.js', 'airport_ui.js']);
  try {
    assert.equal(renderIn(ctx, 'validateRouteFormFields()'), false);
    assert.ok(els.routeFieldError.textContent.includes('365') && els.routeFieldError.textContent.includes('国航'));

    const okDate = (() => {
      const d = new Date(); d.setDate(d.getDate() + 20);
      return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
    })();
    els.departureDateInput.value = okDate;
    assert.equal(renderIn(ctx, 'validateRouteFormFields()'), true);
  } finally {
    cleanup();
  }
});

test('templates keep required IDs, hint copy and relative dynamic imports in airchina_experiment.js', () => {
  const root = path.join(__dirname, '..');
  const html = fs.readFileSync(path.join(root, 'templates/index.html'), 'utf8');
  const expJs = fs.readFileSync(path.join(root, 'static/airchina_experiment.js'), 'utf8');

  const hintMatch = html.match(/<p id="airchinaRouteHint"[^>]*>([^<]+)<\/p>/);
  assert.ok(hintMatch);
  assert.ok(hintMatch[1].includes('不含税起价') && hintMatch[1].includes('机建燃油另计'));
  assert.ok(!hintMatch[1].includes('目标价与提醒按此口径比较'));

  const formStart = html.indexOf('id="airchinaExperimentForm"');
  const formEnd = html.indexOf('</form>', formStart);
  const formHtml = html.slice(formStart, formEnd);
  assert.ok(formHtml.indexOf('id="airchinaUseAsRouteBtn"') > formHtml.indexOf('id="airchinaFormReset"'));

  assert.ok(expJs.includes('import("./app/workspace.js")'));
  assert.ok(expJs.includes('import("./app/route_form.js")'));
  assert.ok(expJs.includes('import("./app/common.js")'));
  assert.ok(!expJs.includes('import("/static/'));
  assert.ok(expJs.includes('transferPolicySelect.value = "direct_only"'));
});
