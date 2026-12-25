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

function makeEnv() {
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
    add(option) {
      if (option) this.options.push(option);
    }
    insertAdjacentElement(position, el) {
      if (position === 'afterend' && this.parentNode) {
        this.parentNode.insertBefore ? this.parentNode.insertBefore(el, this.nextSibling) : this.parentNode.children.push(el);
      } else {
        this.appendChild(el);
      }
      el.parentNode = this.parentNode || this;
      el.parentElement = this.parentNode || this;
      return el;
    }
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

  // Workspace and shell panels.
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

  // Route form controls.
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
  addEl('routeTypeSelect', 'select', { value: 'one_way' });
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
  addEl('targetCurrencyInput', 'select', { value: 'CNY' });
  addEl('airlinesInput', 'input');
  addEl('multiCityBuilder', 'div');
  addEl('expansionModeSelect', 'select', { value: 'cartesian' });
  addEl('routeGroupPanel', 'div');
  addEl('routeExpansionPreview', 'div');
  addEl('routeFieldError', 'div', { hidden: true });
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

  // Provider checkboxes (ctrip default checked like initial render).
  const providerInputs = ['ctrip', 'airchina'].map((value) => {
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
    cb.closest = (sel) => (sel === '.provider-pill' ? pill : null);
    return cb;
  });
  const providerCheckboxes = addEl('providerCheckboxes', 'div');
  providerCheckboxes.querySelectorAll = (sel) => (sel === 'input[type="checkbox"]' ? providerInputs : []);
  providerCheckboxes.querySelector = (sel) => (sel === 'input[value="airchina"]:checked'
    ? providerInputs.find((b) => b.value === 'airchina' && b.checked) || null
    : null);
  addEl('providerCapabilityHint', 'p', { hidden: true });
  addEl('airchinaRouteHint', 'p', { hidden: true, textContent: '国航仅支持单程直飞、1 成人；不含税起价（机建燃油另计）' });

  // Experiment panel DOM expected by airchina_experiment.js IIFE.
  const expPanel = addEl('airchinaExperimentPanel', 'section');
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

  const jobsSelect = addEl('airchinaExperimentJobs', 'select');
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
    doc, fakeWindow, localStorage, OptionStub, providerInputs, expForm, expFields, routeForm,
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

async function loadExperimentIife(env) {
  const dynamicSpecs = [];
  const postBodies = [];
  const fetchCalls = [];
  const fetchApiStub = async (url, options = {}) => {
    fetchCalls.push({ url, options });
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

  const dynamicImport = (specifier) => {
    dynamicSpecs.push(specifier);
    return importReal(specifier.replace(/^\.\//, ''));
  };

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
  // Let initial refresh() / refreshSession() promises settle.
  for (let i = 0; i < 5; i += 1) await Promise.resolve();
  await new Promise((resolve) => setImmediate(resolve));
  return { dynamicSpecs, postBodies, fetchCalls };
}

test('real #airchinaUseAsRouteBtn IIFE click prefills route form via relative imports without any POST', async (t) => {
  const env = makeEnv();
  const restoreGlobals = patchGlobals(env);
  try {
    const store = await importReal('app/store.js');
    const routeFormModule = await importReal('app/route_form.js');
    // Let store/workspace pick up our environment cleanly on first import.
    store.dashboardState.data.provider_options = ['ctrip', 'airchina'];
    store.dashboardState.data.cabin_options = ['economy', 'business'];
    store.dashboardState.data.provider_registry = [
      {
        name: 'airchina', supports_multi_city: false, supports_round_trip: false, max_passengers: 1,
        supports_transfer_filter: true, supports_transfer_only: false, supports_airline_filter: true,
        requires_explicit_airport: true,
      },
      {
        name: 'ctrip', supports_multi_city: true, supports_round_trip: true, max_passengers: 9,
        supports_transfer_filter: true, supports_transfer_only: true, supports_airline_filter: true,
        requires_explicit_airport: false,
      },
    ];
    store.dashboardState.data.tasks = [];
    store.dashboardState.data.routes = [];
    store.dashboardState.data.last_run = { running: false };
    store.dashboardState.data.run_feedback = { progress: { running: false } };

    const { dynamicSpecs, postBodies } = await loadExperimentIife(env);
    const btn = env.ids.get('airchinaUseAsRouteBtn');
    const errorEl = env.ids.get('airchinaExperimentError');
    assert.ok(btn.listeners.click?.length > 0, 'IIFE bound click listener on #airchinaUseAsRouteBtn');
    assert.equal(store.workspaceState.activeTab, 'tail');

    // 1. Invalid origin -> 0 dynamic imports, 0 network, error + focus origin.
    env.expFields.origin.value = 'PE';
    env.expFields.destination.value = 'SHA';
    env.expFields.departure_date.value = '2099-01-01';
    await btn.emitAsync('click');
    assert.ok(errorEl.textContent.includes('三字码'), errorEl.textContent);
    assert.equal(env.doc.activeElement, env.expFields.origin);
    assert.equal(dynamicSpecs.length, 0, 'validation fails before dynamic imports');
    assert.equal(store.workspaceState.activeTab, 'tail');

    // 2. Same origin/destination.
    env.expFields.origin.value = 'PEK';
    env.expFields.destination.value = 'PEK';
    await btn.emitAsync('click');
    assert.ok(errorEl.textContent.includes('不能相同'));
    assert.equal(env.doc.activeElement, env.expFields.destination);
    assert.equal(dynamicSpecs.length, 0);

    // 3. Missing departure date.
    env.expFields.destination.value = 'SHA';
    env.expFields.departure_date.value = '';
    await btn.emitAsync('click');
    assert.ok(errorEl.textContent.includes('出发日期'));
    assert.equal(env.doc.activeElement, env.expFields.departure_date);
    assert.equal(dynamicSpecs.length, 0);

    // 4. Valid click with business cabin and flight_no -> prefills via REAL route_form.js and workspace.js.
    const today = new Date();
    const future = new Date(today.getFullYear(), today.getMonth(), today.getDate() + 30);
    const pad = (n) => String(n).padStart(2, '0');
    const depDate = `${future.getFullYear()}-${pad(future.getMonth() + 1)}-${pad(future.getDate())}`;
    env.expFields.origin.value = 'pek';
    env.expFields.destination.value = 'sha';
    env.expFields.departure_date.value = depDate;
    env.expFields.cabin.value = 'business';
    env.expFields.flight_no.value = 'CA1549';
    await btn.emitAsync('click');

    assert.deepEqual(Array.from(dynamicSpecs).sort(), ['./app/common.js', './app/route_form.js', './app/workspace.js']);
    assert.equal(postBodies.length, 0, 'use-as-route never issues any POST');
    assert.equal(store.workspaceState.activeTab, 'routes', 'errorEl=' + errorEl.textContent);
    assert.equal(env.doc.body.dataset.workspace, 'routes');
    assert.equal(env.ids.get('airchinaExperimentPanel').hidden, true);
    assert.equal(env.ids.get('routeGridPanel').hidden, false);

    assert.ok(env.ids.get('originInput').value.includes('PEK'), env.ids.get('originInput').value);
    assert.ok(env.ids.get('destinationInput').value.includes('SHA'), env.ids.get('destinationInput').value);
    assert.equal(env.ids.get('departureDateInput').value, depDate);
    assert.equal(env.ids.get('returnDateInput').value, '');
    assert.equal(env.ids.get('cabinSelect').value, 'business');
    assert.equal(env.ids.get('passengersInput').value, '1');
    assert.equal(env.ids.get('transferPolicySelect').value, 'direct_only');
    assert.equal(env.ids.get('routeTypeSelect').value, 'one_way');

    const checkedBoxes = env.providerInputs.filter((cb) => cb.checked && !cb.disabled).map((cb) => cb.value);
    assert.deepEqual(checkedBoxes, ['airchina']);
    assert.equal(env.ids.get('routeMoreOptions').open, true);
    assert.equal(env.ids.get('airchinaRouteHint').hidden, false);
    assert.equal(env.doc.activeElement.id, 'routeFormHeading');
    assert.equal(btn.disabled, false, 'button re-enabled after handler finishes');

    const toast = env.doc.getElementById('completionToast');
    assert.ok(toast && toast.hidden === false, 'real notifyComplete toast rendered');
    assert.ok(toast.textContent.includes('监控按航线最低起价，不锁定指定航班号'), toast.textContent);
    assert.ok(toast.textContent.includes('勾选国航') || toast.textContent.includes('已勾选国航'), toast.textContent);
    assert.ok(errorEl.textContent === '', 'error cleared on success');

    // Second click without flight_no -> no flight_no caveat, still mentions checked airchina.
    env.expFields.flight_no.value = '';
    await btn.emitAsync('click');
    assert.ok(toast.textContent.includes('勾选国航') && toast.textContent.includes('不含税起价'), toast.textContent);
    assert.ok(!toast.textContent.includes('不锁定指定航班号'));
    assert.equal(env.ids.get('transferPolicySelect').value, 'direct_only');
    assert.equal(postBodies.length, 0);
    assert.ok(typeof routeFormModule.validateRouteFormFields === 'function');
  } finally {
    for (const id of env.timers.keys()) env.fakeWindow.clearTimeout(id);
    restoreGlobals();
  }
});

test('real route_form.js validateRouteFormFields enforces airchina 365-day window only when airchina checked', async () => {
  const env = makeEnv();
  const restoreGlobals = patchGlobals(env);
  try {
    const store = await importReal('app/store.js');
    store.dashboardState.data.provider_registry = [];
    const routeModule = await importReal('app/route_form.js');

    const fmt = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
    const plusDays = (days) => { const d = new Date(); d.setDate(d.getDate() + days); return fmt(d); };

    const origin = env.ids.get('originInput'), dest = env.ids.get('destinationInput');
    origin.value = 'PEK'; dest.value = 'SHA';
    env.ids.get('routeTypeSelect').value = 'one_way';
    env.ids.get('returnDateInput').value = '';
    env.ids.get('targetPriceInput').value = '';
    env.ids.get('routeGroupEnabled').checked = false;

    const airchinaBox = env.providerInputs.find((cb) => cb.value === 'airchina');
    const ctripBox = env.providerInputs.find((cb) => cb.value === 'ctrip');
    airchinaBox.checked = true; airchinaBox.disabled = false;
    ctripBox.checked = false;

    const depInput = env.ids.get('departureDateInput');
    depInput.value = plusDays(366);
    assert.equal(routeModule.validateRouteFormFields(), false);
    assert.ok(env.ids.get('routeFieldError').textContent.includes('365'));
    assert.ok(env.ids.get('routeFieldError').textContent.includes('国航'));

    depInput.value = plusDays(365);
    assert.equal(routeModule.validateRouteFormFields(), true, 'exact today+365 boundary allowed');

    depInput.value = plusDays(-1);
    assert.equal(routeModule.validateRouteFormFields(), false, 'past departure rejected for airchina');

    // When airchina not selected (e.g. ctrip only), 500-day date passes this airchina-specific check.
    airchinaBox.checked = false;
    ctripBox.checked = true;
    depInput.value = plusDays(500);
    assert.equal(routeModule.validateRouteFormFields(), true);
  } finally {
    restoreGlobals();
  }
});
