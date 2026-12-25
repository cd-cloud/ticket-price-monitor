const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { pathToFileURL } = require('node:url');

const ROOT = path.join(__dirname, '..');
const STATIC_DIR = path.join(ROOT, 'static');

function importReal(rel) {
  return import(pathToFileURL(path.join(STATIC_DIR, rel)).href);
}

function futureDateText(days = 30) {
  const d = new Date();
  d.setDate(d.getDate() + days);
  const pad = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

const AIRCHINA_REGISTRY = {
  name: 'airchina', supports_multi_city: false, supports_round_trip: false, max_passengers: 1,
  supports_transfer_filter: true, supports_transfer_only: false, supports_airline_filter: true,
  requires_explicit_airport: true,
};
const CTRIP_REGISTRY = {
  name: 'ctrip', supports_multi_city: true, supports_round_trip: true, max_passengers: 9,
  supports_transfer_filter: true, supports_transfer_only: true, supports_airline_filter: true,
  requires_explicit_airport: false,
};
const FEIZHU_REGISTRY = {
  name: 'feizhu', supports_multi_city: true, supports_round_trip: true, max_passengers: 9,
  supports_transfer_filter: true, supports_transfer_only: true, supports_airline_filter: true,
  requires_explicit_airport: false,
};

function makeEnv(options = {}) {
  const providerNames = options.providers || ['ctrip', 'airchina'];
  const withRouteFieldError = options.withRouteFieldError !== false;
  const byId = new Map();
  const allEls = [];
  const timers = new Map();
  let nextTimer = 1;

  class El {
    constructor(tag = 'div', doc = null) {
      this.tagName = String(tag).toUpperCase();
      this._doc = doc;
      this._id = '';
      this._innerHTML = '';
      this._className = '';
      this.textContent = '';
      this.value = '';
      this.defaultValue = '';
      this.title = '';
      this.hidden = false;
      this.disabled = false;
      this.checked = false;
      this.defaultChecked = false;
      this.required = false;
      this.open = false;
      this.min = '';
      this.max = '';
      this.type = '';
      this.dataset = {};
      this.style = { setProperty() {}, removeProperty() {} };
      this.parentNode = null;
      this.parentElement = null;
      this.nextSibling = null;
      this.children = [];
      this.attributes = {};
      this.listeners = {};
      this.options = [];
      allEls.push(this);
      const self = this;
      this.classList = {
        add: (...names) => {
          const s = new Set(self.className.split(/\s+/).filter(Boolean));
          names.forEach((n) => s.add(n));
          self._className = [...s].join(' ');
        },
        remove: (...names) => {
          const s = new Set(self.className.split(/\s+/).filter(Boolean));
          names.forEach((n) => s.delete(n));
          self._className = [...s].join(' ');
        },
        toggle: (name, force) => {
          const s = new Set(self.className.split(/\s+/).filter(Boolean));
          const on = force === undefined ? !s.has(name) : Boolean(force);
          if (on) s.add(name); else s.delete(name);
          self._className = [...s].join(' ');
          return on;
        },
        contains: (name) => self.className.split(/\s+/).includes(name),
      };
    }

    get className() { return this._className; }
    set className(v) { this._className = String(v || ''); }
    get id() { return this._id; }
    set id(v) {
      this._id = String(v || '');
      if (this._id && this._doc) this._doc._byId.set(this._id, this);
    }
    get innerHTML() { return this._innerHTML; }
    set innerHTML(html) {
      this._innerHTML = String(html ?? '');
      this.children = [];
      if (this.tagName === 'SELECT') this.options = [];
    }

    setAttribute(name, val) { this.attributes[name] = String(val); if (name === 'id') this.id = val; }
    getAttribute(name) { return Object.hasOwn(this.attributes, name) ? this.attributes[name] : null; }
    removeAttribute(name) { delete this.attributes[name]; }
    appendChild(child) {
      child.parentNode = this;
      child.parentElement = this;
      this.children.push(child);
      if (this.tagName === 'SELECT' && child.tagName === 'OPTION') this.options.push(child);
      return child;
    }
    append(...nodes) { nodes.forEach((n) => this.appendChild(n)); }
    prepend(child) {
      child.parentNode = this;
      child.parentElement = this;
      this.children.unshift(child);
    }
    replaceChildren(...nodes) {
      this.children = [];
      nodes.forEach((n) => this.appendChild(n));
    }
    add(option) { if (option) this.options.push(option); }
    insertBefore(child, ref) {
      const idx = ref ? this.children.indexOf(ref) : -1;
      child.parentNode = this;
      child.parentElement = this;
      if (idx >= 0) this.children.splice(idx, 0, child);
      else this.children.push(child);
      return child;
    }
    remove() {
      if (this.parentNode) {
        const i = this.parentNode.children.indexOf(this);
        if (i >= 0) this.parentNode.children.splice(i, 1);
      }
      if (this._id && this._doc && this._doc._byId.get(this._id) === this) this._doc._byId.delete(this._id);
    }
    cloneNode() { return makeSegmentRow(this._doc); }
    addEventListener(type, fn) { (this.listeners[type] || (this.listeners[type] = [])).push(fn); }
    removeEventListener(type, fn) { this.listeners[type] = (this.listeners[type] || []).filter((f) => f !== fn); }
    dispatchEvent(event) {
      const payload = { type: event.type, target: event.target || this, preventDefault() {} };
      for (const fn of (this.listeners[event.type] || [])) fn(payload);
      return true;
    }
    emitAsync(type, extra = {}) {
      return Promise.all((this.listeners[type] || []).map((fn) => fn({ type, target: this, preventDefault() {}, ...extra })));
    }
    matches(sel) { return sel === 'select' && this.tagName === 'SELECT'; }
    focus() { if (this._doc) this._doc.activeElement = this; }
    scrollIntoView() { this.scrolled = true; }
    getClientRects() { return [1]; }
    contains(node) {
      let cur = node;
      while (cur) { if (cur === this) return true; cur = cur.parentElement; }
      return false;
    }
    closest(sel) {
      if (sel === 'section' && this._section) return this._section;
      return null;
    }
    reset() {
      for (const el of (this._resetFields || [])) {
        el.value = el.defaultValue || '';
        el.checked = el.defaultChecked || false;
      }
    }
    querySelector(sel) {
      if (this._q && sel in this._q) return this._q[sel];
      if (sel === '.segment-number') return { textContent: '' };
      if (sel === '.segment-remove') return { disabled: false };
      if (this.tagName === 'SECTION' || this.tagName === 'FORM') {
        if (sel === '[type=submit]') return this._submitBtn || null;
      }
      return null;
    }
    querySelectorAll(sel) {
      if (this._qa && sel in this._qa) return this._qa[sel];
      return [];
    }
  }

  function makeSegmentRow(doc) {
    const row = new El('div', doc);
    row.className = 'segment-row';
    const inputs = {
      '.segment-origin': new El('input', doc),
      '.segment-destination': new El('input', doc),
      '.segment-date': new El('input', doc),
    };
    row._q = {
      ...inputs,
      '.segment-number': { textContent: '' },
      '.segment-remove': { disabled: false },
    };
    row._inputs = Object.values(inputs);
    return row;
  }

  const providerInputs = [];

  const doc = {
    _byId: byId,
    activeElement: null,
    hidden: false,
    body: new El('body', null),
    getElementById: (id) => byId.get(id) || null,
    createElement: (tag) => new El(tag, doc),
    createTextNode: (text) => ({ textContent: text }),
    addEventListener() {},
    removeEventListener() {},
    querySelector(sel) {
      if (sel === '.route-grid') return byId.get('routeGridPanel') || null;
      if (sel === '.log-workspace') return byId.get('logWorkspace') || null;
      if (sel === '.route-group-fieldset') return byId.get('routeGroupFieldset') || null;
      if (sel === '#routeMoreOptions > summary') return byId.get('routeMoreSummary') || null;
      return null;
    },
    querySelectorAll(sel) {
      if (sel === '#routeForm input[data-airport-input]') return [byId.get('originInput'), byId.get('destinationInput')].filter(Boolean);
      if (sel.startsWith('#providerCheckboxes input[type="checkbox"]')) {
        const boxes = providerInputs.slice();
        if (sel.includes(':checked:not(:disabled)')) return boxes.filter((b) => b.checked && !b.disabled);
        if (sel.includes(':checked')) return boxes.filter((b) => b.checked);
        return boxes;
      }
      if (sel === '.segment-row') return segmentRows.children;
      if (sel === '.segment-origin, .segment-destination, .segment-date') {
        return segmentRows.children.flatMap((row) => row._inputs || []);
      }
      if (sel === '.field-invalid') return allEls.filter((el) => el.classList.contains('field-invalid'));
      return [];
    },
  };
  doc.body._doc = doc;

  const fakeWindow = {
    innerWidth: 1280,
    innerHeight: 900,
    clearTimeout: (id) => { timers.delete(id); },
    setTimeout: (fn, ms) => { const id = nextTimer++; timers.set(id, { fn, ms }); return id; },
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent() { return true; },
    matchMedia: () => ({ matches: false }),
  };

  const storage = new Map();
  const localStorage = {
    getItem: (k) => (storage.has(k) ? storage.get(k) : null),
    setItem: (k, v) => storage.set(k, String(v)),
    removeItem: (k) => storage.delete(k),
    clear: () => storage.clear(),
  };

  function addEl(id, tag = 'div', extra = {}) {
    const el = new El(tag, doc);
    el.id = id;
    Object.assign(el, extra);
    return el;
  }

  const routeGrid = addEl('routeGridPanel', 'section', { className: 'grid route-grid' });
  doc.body.appendChild(routeGrid);
  addEl('logWorkspace', 'section', { className: 'log-workspace' });
  addEl('tailDiscoveryPanel', 'section');
  addEl('browserProfilePanel', 'section');
  addEl('settingsPanel', 'section');
  addEl('routeGroupFieldset', 'fieldset');
  addEl('routeMoreSummary', 'summary');
  const taskSection = addEl('taskSection', 'section');
  const taskTableBody = addEl('taskTableBody', 'tbody');
  taskTableBody._section = taskSection;
  taskTableBody.closest = (sel) => (sel === 'section' ? taskSection : null);

  addEl('routeForm', 'form');
  const routeForm = byId.get('routeForm');
  routeForm.querySelectorAll = () => [];
  const originInput = addEl('originInput', 'input', { value: '', defaultValue: '', dataset: { airportEnhanced: 'true', airportInput: '' } });
  const destinationInput = addEl('destinationInput', 'input', { value: '', defaultValue: '', dataset: { airportEnhanced: 'true', airportInput: '' } });
  const departureDateInput = addEl('departureDateInput', 'input', { value: '', defaultValue: '' });
  const returnDateInput = addEl('returnDateInput', 'input', { value: '', defaultValue: '' });
  const cabinSelect = addEl('cabinSelect', 'select', {
    value: 'economy',
    options: [{ value: 'economy_plus', textContent: '经济舱（含超经）' }, { value: 'economy', textContent: '经济舱' }, { value: 'business', textContent: '商务舱' }],
  });
  cabinSelect.defaultValue = 'economy';
  const transferPolicySelect = addEl('transferPolicySelect', 'select', { value: 'any', defaultValue: 'any' });
  const passengersInput = addEl('passengersInput', 'input', { value: '1', defaultValue: '1' });
  addEl('returnDateField', 'label');
  addEl('routeTypeSelect', 'select', { value: 'one_way', defaultValue: 'one_way' });
  addEl('previousRouteKey', 'input');
  addEl('previousGroupId', 'input');
  addEl('singleMemberGroupId', 'input');
  addEl('routeMoreOptions', 'details', { open: false });
  addEl('routeGroupEnabled', 'input', { type: 'checkbox' });
  addEl('routeGroupLockHint', 'p', { hidden: true });
  addEl('routeGroupLabelInput', 'input');
  addEl('originOptionsInput', 'input');
  addEl('destinationOptionsInput', 'input');
  addEl('targetPriceInput', 'input');
  addEl('targetCurrencyInput', 'select', { value: 'CNY', defaultValue: 'CNY' });
  addEl('airlinesInput', 'input');
  addEl('multiCityBuilder', 'div');
  addEl('expansionModeSelect', 'select', { value: 'cartesian', defaultValue: 'cartesian' });
  addEl('routeGroupPanel', 'div');
  addEl('routeExpansionPreview', 'div');
  if (withRouteFieldError) addEl('routeFieldError', 'div', { hidden: true });
  addEl('routeEditBanner', 'div', { hidden: true });
  addEl('routeEditBannerText', 'span');
  addEl('routeFormHeading', 'h2');
  addEl('saveRouteBtn', 'button');
  addEl('resetRouteBtn', 'button');
  addEl('routeSavedNextSteps', 'div', { hidden: true });
  addEl('swapAirportsBtn', 'button');
  routeForm._resetFields = [originInput, destinationInput, departureDateInput, returnDateInput, transferPolicySelect, passengersInput,
    byId.get('routeTypeSelect'), byId.get('airlinesInput'), byId.get('targetPriceInput'), byId.get('routeGroupLabelInput'),
    byId.get('originOptionsInput'), byId.get('destinationOptionsInput')];

  const segmentRows = addEl('segmentRows', 'div');
  const template = addEl('segmentRowTemplate', 'template');
  template.content = { firstElementChild: { cloneNode: () => makeSegmentRow(doc) } };

  for (const value of providerNames) {
    const cb = new El('input', doc);
    cb.type = 'checkbox';
    cb.value = value;
    cb.checked = value === 'ctrip';
    const reasonEl = { textContent: '', hidden: true };
    const pill = {
      dataset: {}, title: '', classList: cb.classList,
      removeAttribute() {},
      querySelector: (sel) => (sel === '.provider-reason' ? reasonEl : null),
    };
    cb._reasonEl = reasonEl;
    cb.closest = (sel) => (sel === '.provider-pill' ? pill : null);
    providerInputs.push(cb);
  }
  const providerCheckboxes = addEl('providerCheckboxes', 'div');
  providerCheckboxes.querySelectorAll = (sel) => (sel === 'input[type="checkbox"]' ? providerInputs : []);
  providerCheckboxes.querySelector = (sel) => (sel === 'input[value="airchina"]:checked'
    ? providerInputs.find((b) => b.value === 'airchina' && b.checked) || null
    : null);
  addEl('providerCapabilityHint', 'p', { hidden: true });
  addEl('airchinaRouteHint', 'p', { hidden: true, textContent: '国航仅支持单程直飞、1 成人；不含税起价（机建燃油另计）' });

  addEl('airchinaExperimentPanel', 'section');
  const expForm = addEl('airchinaExperimentForm', 'form');
  const submitBtn = new El('button', doc);
  submitBtn.type = 'submit';
  expForm._submitBtn = submitBtn;
  const expFields = {};
  for (const [name, val] of [
    ['origin', ''], ['destination', ''], ['departure_date', ''], ['cabin', 'economy'], ['flight_no', ''],
    ['query_engine', 'native'], ['entry_mode', 'form'], ['interaction_mode', 'wait'], ['session_mode', 'persistent'],
  ]) {
    const field = new El(name === 'cabin' ? 'select' : 'input', doc);
    field.name = name;
    field.value = val;
    if (name === 'cabin') field.options = [{ value: 'economy' }, { value: 'business' }];
    expFields[name] = field;
  }
  const autoConfirm = new El('input', doc);
  autoConfirm.type = 'checkbox';
  autoConfirm.checked = true;
  expFields.auto_confirm_notices = autoConfirm;
  expForm.elements = expFields;

  addEl('airchinaExperimentJobs', 'select');
  addEl('airchinaExperimentStatus');
  addEl('airchinaExperimentResults');
  addEl('airchinaExperimentNotices');
  addEl('airchinaExperimentError');
  addEl('airchinaExperimentContinue');
  addEl('airchinaExperimentCancel');
  addEl('airchinaSessionClose');
  addEl('airchinaSessionPrepare');
  addEl('airchinaSessionRestore');
  addEl('airchinaSessionReady');
  addEl('airchinaSessionCancelPrepare');
  addEl('airchinaSessionBackupDelete');
  addEl('airchinaSessionBackup', 'input', { type: 'checkbox', checked: true });
  addEl('airchinaSessionStatus');
  addEl('airchinaSessionBadge');
  addEl('airchinaTaskBadge');
  addEl('airchinaNextAction');
  addEl('airchinaFormReset', 'button');
  addEl('airchinaExperimentRefresh', 'button');
  const workflow = addEl('airchinaWorkflow', 'ol');
  workflow.querySelectorAll = (sel) => (sel === 'li'
    ? ['prepare', 'query', 'run', 'results'].map((step) => ({ dataset: { step }, classList: { toggle() {} } }))
    : []);
  addEl('airchinaUseAsRouteBtn', 'button', { className: 'ghost' });

  class OptionStub {
    constructor(text, value) { this.textContent = text; this.value = value; this.disabled = false; }
  }

  return {
    doc, fakeWindow, localStorage, OptionStub, providerInputs, expFields, routeForm,
    ids: byId, timers, El,
  };
}

function patchGlobals(env) {
  const saved = new Map();
  const assignments = {
    document: env.doc,
    window: env.fakeWindow,
    localStorage: env.localStorage,
    Option: env.OptionStub,
    FormData: class { constructor() {} entries() { return [][Symbol.iterator](); } [Symbol.iterator]() { return this.entries(); } },
  };
  for (const [key, value] of Object.entries(assignments)) {
    saved.set(key, Object.getOwnPropertyDescriptor(globalThis, key));
    Object.defineProperty(globalThis, key, { value, configurable: true, writable: true });
  }
  return () => {
    for (const [key, desc] of saved.entries()) {
      if (desc) Object.defineProperty(globalThis, key, desc);
      else delete globalThis[key];
    }
  };
}

function configureStore(store, enabledProviders) {
  store.dashboardState.data.provider_options = enabledProviders.slice();
  store.dashboardState.data.provider_registry = [AIRCHINA_REGISTRY, CTRIP_REGISTRY, FEIZHU_REGISTRY];
  store.dashboardState.data.tasks = [];
  store.dashboardState.data.routes = [];
  store.dashboardState.data.last_run = { running: false };
  store.dashboardState.data.run_feedback = { progress: { running: false } };
  store.dashboardState.pollTimer = null;
  store.workspaceState.activeTab = 'experiments';
}

async function loadExperimentIife(env) {
  const postBodies = [];
  const fetchApiStub = async (url, options = {}) => {
    if (options.method && options.method !== 'GET') {
      postBodies.push({ url, body: options.body ? JSON.parse(options.body) : null });
      return { ok: true, status: 200, json: async () => ({}) };
    }
    if (url.endsWith('/session')) {
      return { ok: true, status: 200, json: async () => ({ state: 'closed', reused: false, backup: { available: false } }) };
    }
    return {
      ok: true, status: 200,
      json: async () => ({
        jobs: [],
        query_policy: { paused: false, pause_reason: null, active: false, retry_after_seconds: 0, min_interval_seconds: 30, cache_ttl_seconds: 120 },
      }),
    };
  };

  const dynamicImport = (specifier) => importReal(specifier.replace(/^\.\//, ''));

  const rawCode = fs.readFileSync(path.join(STATIC_DIR, 'airchina_experiment.js'), 'utf8');
  const scriptCode = rawCode
    .replace(/^import\s+[^\n]+;\s*$/gm, '')
    .replace(/\bimport\s*\(/g, '__dynamicImport(');

  const sandbox = {
    document: env.doc,
    window: env.fakeWindow,
    localStorage: env.localStorage,
    Option: env.OptionStub,
    FormData: globalThis.FormData,
    console,
    setTimeout: env.fakeWindow.setTimeout,
    clearTimeout: env.fakeWindow.clearTimeout,
    __dynamicImport: dynamicImport,
    fetchApi: fetchApiStub,
    confirmAction: async () => true,
  };
  const context = vm.createContext(sandbox);
  vm.runInContext(scriptCode, context, { filename: path.join(STATIC_DIR, 'airchina_experiment.js') });
  for (let i = 0; i < 5; i += 1) await Promise.resolve();
  await new Promise((resolve) => setImmediate(resolve));
  return { postBodies };
}

function cleanupEnv(env, restoreGlobals, store) {
  for (const id of Array.from(env.timers.keys())) env.fakeWindow.clearTimeout(id);
  if (store) store.dashboardState.pollTimer = null;
  restoreGlobals();
}

function snapshotCapabilityState(env) {
  const hint = env.ids.get('providerCapabilityHint');
  const air = env.providerInputs.find((cb) => cb.value === 'airchina');
  return {
    hintHidden: hint.hidden,
    hintText: hint.textContent,
    airDisabled: air.disabled,
    airChecked: air.checked,
    wasCheckedBeforeDisable: Object.hasOwn(air.dataset, 'wasCheckedBeforeDisable') ? air.dataset.wasCheckedBeforeDisable : null,
  };
}

test('syncProviderCapabilities hint uses neutral prefix, is idempotent, and only auto-restores previously checked platforms', async () => {
  const env = makeEnv({ providers: ['ctrip', 'airchina'] });
  const restoreGlobals = patchGlobals(env);
  const store = await importReal('app/store.js');
  const routeModule = await importReal('app/route_form.js');
  try {
    configureStore(store, ['ctrip', 'airchina']);
    const air = env.providerInputs.find((cb) => cb.value === 'airchina');
    const ctrip = env.providerInputs.find((cb) => cb.value === 'ctrip');
    const hint = env.ids.get('providerCapabilityHint');
    env.ids.get('routeTypeSelect').value = 'one_way';
    env.ids.get('returnDateInput').value = '';
    env.ids.get('transferPolicySelect').value = 'any';
    env.ids.get('originInput').value = 'PEK';
    env.ids.get('destinationInput').value = 'SHA';
    env.ids.get('airlinesInput').value = '';

    // Case 1: airchina was never checked -> disabled only, never auto-checked afterwards.
    air.checked = false;
    ctrip.checked = true;
    env.ids.get('passengersInput').value = '2';
    routeModule.syncProviderCapabilities();
    assert.equal(air.disabled, true);
    assert.equal(air.checked, false);
    assert.equal(air.dataset.wasCheckedBeforeDisable, undefined);
    assert.equal(hint.hidden, false);
    assert.ok(hint.textContent.startsWith('不支持当前条件并已停用的平台：'), hint.textContent);
    assert.ok(hint.textContent.includes('国航（最多 1 人）'), hint.textContent);
    assert.ok(!hint.textContent.includes('已按当前条件取消勾选'), hint.textContent);

    const firstSnap = snapshotCapabilityState(env);
    for (let i = 0; i < 2; i += 1) {
      routeModule.syncProviderCapabilities();
      assert.deepEqual(snapshotCapabilityState(env), firstSnap, 'repeated syncProviderCapabilities calls must be identical');
    }

    env.ids.get('passengersInput').value = '1';
    routeModule.syncProviderCapabilities();
    assert.equal(hint.hidden, true);
    assert.equal(hint.textContent, '');
    assert.equal(air.disabled, false);
    assert.equal(air.checked, false, 'originally unchecked airchina stays unchecked after conditions recover');
    assert.equal(ctrip.checked, true);

    // Case 2: airchina was checked -> auto-unchecked on incompatible conditions, auto-restored on recovery.
    air.checked = true;
    env.ids.get('passengersInput').value = '2';
    routeModule.syncProviderCapabilities();
    assert.equal(air.checked, false);
    assert.equal(air.disabled, true);
    assert.equal(air.dataset.wasCheckedBeforeDisable, 'true');
    assert.equal(hint.hidden, false);
    assert.ok(hint.textContent.startsWith('不支持当前条件并已停用的平台：'));
    assert.ok(hint.textContent.includes('国航（最多 1 人）'));

    const checkedSnap = snapshotCapabilityState(env);
    for (let i = 0; i < 2; i += 1) {
      routeModule.syncProviderCapabilities();
      assert.deepEqual(snapshotCapabilityState(env), checkedSnap, 'repeated sync must keep auto-restore marker and hint');
    }

    env.ids.get('passengersInput').value = '1';
    routeModule.syncProviderCapabilities();
    assert.equal(hint.hidden, true);
    assert.equal(hint.textContent, '');
    assert.equal(air.disabled, false);
    assert.equal(air.checked, true, 'previously checked airchina auto-restored via wasCheckedBeforeDisable');
    assert.equal(Object.hasOwn(air.dataset, 'wasCheckedBeforeDisable'), false);
  } finally {
    cleanupEnv(env, restoreGlobals, store);
  }
});

test('#airchinaUseAsRouteBtn with enabled compatible airchina checks only airchina, syncs hints and clears routeFieldError', async () => {
  const env = makeEnv({ providers: ['ctrip', 'airchina'] });
  const restoreGlobals = patchGlobals(env);
  const store = await importReal('app/store.js');
  const routeModule = await importReal('app/route_form.js');
  try {
    configureStore(store, ['ctrip', 'airchina']);
    await loadExperimentIife(env);
    const btn = env.ids.get('airchinaUseAsRouteBtn');
    const errorEl = env.ids.get('airchinaExperimentError');
    const routeFieldError = env.ids.get('routeFieldError');
    const hint = env.ids.get('providerCapabilityHint');
    const airchinaHint = env.ids.get('airchinaRouteHint');

    const air = env.providerInputs.find((cb) => cb.value === 'airchina');
    const ctrip = env.providerInputs.find((cb) => cb.value === 'ctrip');
    ctrip.checked = true;
    air.checked = false;
    routeFieldError.textContent = '旧的表单错误';
    routeFieldError.hidden = false;
    hint.textContent = '旧提示';
    hint.hidden = false;
    airchinaHint.hidden = true;

    env.expFields.origin.value = 'pek';
    env.expFields.destination.value = 'sha';
    env.expFields.departure_date.value = futureDateText(30);
    env.expFields.cabin.value = 'business';
    env.expFields.flight_no.value = 'CA1549';

    await btn.emitAsync('click');

    assert.equal(errorEl.textContent, '', 'prefill must not hit fail()');
    assert.equal(btn.disabled, false);
    assert.equal(btn.dataset.busy, undefined);
    assert.equal(store.workspaceState.activeTab, 'routes');
    assert.equal(env.doc.body.dataset.workspace, 'routes');
    assert.deepEqual(env.providerInputs.filter((cb) => cb.checked).map((cb) => cb.value), ['airchina']);
    assert.equal(ctrip.checked, false);
    assert.equal(air.disabled, false);
    assert.equal(env.ids.get('transferPolicySelect').value, 'direct_only');
    assert.equal(env.ids.get('passengersInput').value, '1');
    assert.equal(env.ids.get('routeTypeSelect').value, 'one_way');
    assert.equal(env.ids.get('returnDateInput').value, '');
    assert.equal(env.ids.get('cabinSelect').value, 'business');
    assert.equal(env.ids.get('routeMoreOptions').open, true);
    assert.equal(airchinaHint.hidden, false, '#airchinaRouteHint visible when airchina checked');
    assert.equal(hint.hidden, true, 'providerCapabilityHint reflects compatible state via syncProviderCapabilities');
    assert.equal(hint.textContent, '');
    assert.equal(routeFieldError.textContent, '');
    assert.equal(routeFieldError.hidden, true);

    const toast = env.doc.getElementById('completionToast');
    assert.ok(toast, 'real notifyComplete rendered toast');
    assert.equal(toast.hidden, false);
    assert.equal(toast.classList.contains('is-warning'), false);
    assert.equal(toast.textContent, '已带入国航条件并勾选国航；监控按航线最低起价，不锁定指定航班号（不带入 CA1549）');

    env.expFields.flight_no.value = '';
    await btn.emitAsync('click');
    assert.equal(air.checked, true);
    assert.equal(routeFieldError.hidden, true);
    assert.equal(routeFieldError.textContent, '');
    assert.equal(toast.textContent, '已带入国航条件，已勾选国航（按航线最低不含税起价监控），确认目标价后保存航线');
    assert.equal(toast.classList.contains('is-warning'), false);
    assert.ok(routeModule.providerIncompatibilityReason('airchina') === '');
  } finally {
    cleanupEnv(env, restoreGlobals, store);
  }
});

test('#airchinaUseAsRouteBtn when airchina disabled in settings keeps default platform checks and consistent warning without hand-writing capability hint', async () => {
  const env = makeEnv({ providers: ['ctrip', 'feizhu'] });
  const restoreGlobals = patchGlobals(env);
  const store = await importReal('app/store.js');
  const routeModule = await importReal('app/route_form.js');
  try {
    configureStore(store, ['ctrip', 'feizhu']);
    const { postBodies } = await loadExperimentIife(env);
    const btn = env.ids.get('airchinaUseAsRouteBtn');
    const errorEl = env.ids.get('airchinaExperimentError');
    const routeFieldError = env.ids.get('routeFieldError');
    const hint = env.ids.get('providerCapabilityHint');
    const airchinaHint = env.ids.get('airchinaRouteHint');

    const ctrip = env.providerInputs.find((cb) => cb.value === 'ctrip');
    const feizhu = env.providerInputs.find((cb) => cb.value === 'feizhu');
    assert.equal(env.providerInputs.some((cb) => cb.value === 'airchina'), false);
    ctrip.checked = false;
    feizhu.checked = true;

    env.expFields.origin.value = 'PEK';
    env.expFields.destination.value = 'SHA';
    env.expFields.departure_date.value = futureDateText(20);
    env.expFields.flight_no.value = 'CA1501';

    await btn.emitAsync('click');

    assert.equal(errorEl.textContent, '');
    assert.equal(store.workspaceState.activeTab, 'routes', 'still switches to routes workspace');
    assert.equal(env.ids.get('originInput').value.includes('PEK'), true);
    assert.equal(env.ids.get('destinationInput').value.includes('SHA'), true);
    assert.equal(env.ids.get('transferPolicySelect').value, 'direct_only');
    assert.equal(env.ids.get('passengersInput').value, '1');
    assert.equal(env.ids.get('routeTypeSelect').value, 'one_way');

    assert.equal(ctrip.checked, true, 'resetRouteForm default ctrip selection must not be wiped');
    assert.equal(ctrip.disabled, false);
    assert.equal(feizhu.checked, false, 'keeps resetRouteForm default selection instead of running airchina-only loop');
    assert.deepEqual(env.providerInputs.filter((cb) => cb.checked).map((cb) => cb.value), ['ctrip']);

    assert.equal(routeFieldError.hidden, false);
    assert.equal(routeFieldError.textContent, '国航平台当前未启用，请先在「设置」中开启国航后再添加国航监控（已保留当前平台勾选）');

    assert.equal(hint.hidden, true, 'providerCapabilityHint not hand-written by handler');
    assert.equal(hint.textContent, '', 'providerCapabilityHint owned by syncProviderCapabilities');
    assert.equal(airchinaHint.hidden, true);

    const toast = env.doc.getElementById('completionToast');
    assert.ok(toast);
    assert.equal(toast.hidden, false);
    assert.equal(toast.classList.contains('is-warning'), true);
    assert.ok(toast.textContent.startsWith('国航平台当前未启用，请先在「设置」开启国航'), toast.textContent);
    assert.ok(toast.textContent.includes('；监控按航线最低起价，不锁定指定航班号'), toast.textContent);
    assert.ok(!toast.textContent.includes('勾选国航') && !toast.textContent.includes('已带入国航条件'), toast.textContent);
    assert.ok(!toast.textContent.includes('不支持当前条件'), toast.textContent);
    assert.ok(Array.from(env.timers.values()).some((t) => t.ms === 4800), 'warning toast uses durationMs 4800');

    // Subsequent polling/condition sync must neither clear the inline reason nor resurrect hand-written hint text.
    routeModule.syncProviderCapabilities();
    assert.equal(routeFieldError.hidden, false);
    assert.equal(routeFieldError.textContent, '国航平台当前未启用，请先在「设置」中开启国航后再添加国航监控（已保留当前平台勾选）');
    assert.equal(hint.hidden, true);
    assert.equal(hint.textContent, '');
    assert.equal(ctrip.checked, true);
    assert.equal(postBodies.length, 0, 'use-as-route issues no POST');
  } finally {
    cleanupEnv(env, restoreGlobals, store);
  }
});

test('#airchinaUseAsRouteBtn with BJS condition reports incompatibility reason (not 未启用) and leaves providerCapabilityHint to syncProviderCapabilities', async () => {
  const env = makeEnv({ providers: ['ctrip', 'airchina'] });
  const restoreGlobals = patchGlobals(env);
  const store = await importReal('app/store.js');
  const routeModule = await importReal('app/route_form.js');
  try {
    configureStore(store, ['ctrip', 'airchina']);
    await loadExperimentIife(env);
    const btn = env.ids.get('airchinaUseAsRouteBtn');
    const routeFieldError = env.ids.get('routeFieldError');
    const hint = env.ids.get('providerCapabilityHint');
    const air = env.providerInputs.find((cb) => cb.value === 'airchina');
    const ctrip = env.providerInputs.find((cb) => cb.value === 'ctrip');

    env.expFields.origin.value = 'BJS';
    env.expFields.destination.value = 'SHA';
    env.expFields.departure_date.value = futureDateText(25);
    env.expFields.flight_no.value = 'CA1234';

    await btn.emitAsync('click');

    assert.equal(air.disabled, true, 'airchina disabled by BJS explicit-airport requirement');
    assert.equal(air.checked, false, 'airchina not checked when incompatible');
    assert.equal(ctrip.checked, false);
    assert.equal(store.workspaceState.activeTab, 'routes');
    assert.equal(env.ids.get('transferPolicySelect').value, 'direct_only');
    assert.equal(env.ids.get('passengersInput').value, '1');

    const expectedFieldMsg = routeFieldError.textContent;
    assert.equal(routeFieldError.hidden, false);
    assert.ok(expectedFieldMsg.startsWith('当前条件不支持国航（'), expectedFieldMsg);
    assert.ok(expectedFieldMsg.includes('需明确机场码') && expectedFieldMsg.includes('BJS'), expectedFieldMsg);
    assert.ok(expectedFieldMsg.endsWith('），请调整条件后保存国航监控'), expectedFieldMsg);
    assert.ok(!expectedFieldMsg.includes('未启用'), expectedFieldMsg);

    assert.equal(hint.hidden, false, 'providerCapabilityHint owned by syncProviderCapabilities still shows incompatible reason');
    assert.ok(hint.textContent.startsWith('不支持当前条件并已停用的平台：'), hint.textContent);
    assert.ok(hint.textContent.includes('国航（需明确机场码'), hint.textContent);
    assert.ok(!hint.textContent.includes('国航暂不可勾选') && !hint.textContent.includes('国航平台当前未启用'), hint.textContent);
    const hintText = hint.textContent;

    const toast = env.doc.getElementById('completionToast');
    assert.ok(toast);
    assert.equal(toast.hidden, false);
    assert.equal(toast.classList.contains('is-warning'), true);
    assert.ok(toast.textContent.startsWith('当前条件不支持国航（'), toast.textContent);
    assert.ok(toast.textContent.includes('需明确机场码') && toast.textContent.includes('BJS'), toast.textContent);
    assert.ok(toast.textContent.endsWith('），请调整条件后保存国航监控；监控按航线最低起价，不锁定指定航班号'), toast.textContent);
    assert.ok(!toast.textContent.includes('未启用'), toast.textContent);
    assert.ok(!toast.textContent.includes('已勾选国航'), toast.textContent);
    assert.ok(Array.from(env.timers.values()).some((t) => t.ms === 4800));

    routeModule.syncProviderCapabilities();
    assert.equal(hint.textContent, hintText, 'repeated syncProviderCapabilities keeps hint idempotent');
    assert.equal(routeFieldError.textContent, expectedFieldMsg, 'syncProviderCapabilities does not wipe inline routeFieldError');
    assert.equal(routeFieldError.hidden, false);
  } finally {
    cleanupEnv(env, restoreGlobals, store);
  }
});

test('#airchinaUseAsRouteBtn tolerates missing #routeFieldError in DOM on both failure branches', async (t) => {
  await t.test('airchina missing from DOM', async () => {
    const env = makeEnv({ providers: ['ctrip'], withRouteFieldError: false });
    const restoreGlobals = patchGlobals(env);
    const store = await importReal('app/store.js');
    try {
      configureStore(store, ['ctrip']);
      await loadExperimentIife(env);
      assert.equal(env.doc.getElementById('routeFieldError'), null);
      env.expFields.origin.value = 'PEK';
      env.expFields.destination.value = 'SHA';
      env.expFields.departure_date.value = futureDateText(15);
      await env.ids.get('airchinaUseAsRouteBtn').emitAsync('click');

      assert.equal(env.ids.get('airchinaExperimentError').textContent, '');
      assert.equal(env.doc.getElementById('routeFieldError'), null);
      assert.equal(env.providerInputs.find((cb) => cb.value === 'ctrip').checked, true);
      const toast = env.doc.getElementById('completionToast');
      assert.ok(toast && toast.textContent.startsWith('国航平台当前未启用，请先在「设置」开启国航'), toast && toast.textContent);
      assert.equal(toast.classList.contains('is-warning'), true);
    } finally {
      cleanupEnv(env, restoreGlobals, store);
    }
  });

  await t.test('airchina disabled by BJS', async () => {
    const env = makeEnv({ providers: ['ctrip', 'airchina'], withRouteFieldError: false });
    const restoreGlobals = patchGlobals(env);
    const store = await importReal('app/store.js');
    try {
      configureStore(store, ['ctrip', 'airchina']);
      await loadExperimentIife(env);
      env.expFields.origin.value = 'BJS';
      env.expFields.destination.value = 'SHA';
      env.expFields.departure_date.value = futureDateText(15);
      await env.ids.get('airchinaUseAsRouteBtn').emitAsync('click');

      assert.equal(env.ids.get('airchinaExperimentError').textContent, '');
      assert.equal(env.doc.getElementById('routeFieldError'), null);
      const air = env.providerInputs.find((cb) => cb.value === 'airchina');
      assert.equal(air.checked, false);
      assert.equal(air.disabled, true);
      const toast = env.doc.getElementById('completionToast');
      assert.ok(toast && toast.textContent.startsWith('当前条件不支持国航（'), toast && toast.textContent);
      assert.ok(!toast.textContent.includes('未启用'));
    } finally {
      cleanupEnv(env, restoreGlobals, store);
    }
  });
});
