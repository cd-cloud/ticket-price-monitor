const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const { createEsmContext } = require('./esm_ui_harness.cjs');

const ROOT = path.join(__dirname, '..');
const STATIC_DIR = path.join(ROOT, 'static');

function futureDateText(days = 30) {
  const d = new Date();
  d.setDate(d.getDate() + days);
  const pad = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

function makeRouteInput(extra = {}) {
  const el = {
    value: '', checked: false, disabled: false, hidden: false, textContent: '', required: false,
    className: '', open: false, min: '', max: '', dataset: {}, children: [],
    classList: { add() {}, remove() {}, toggle() {} },
    querySelectorAll: () => [],
    querySelector: () => null,
    append(...nodes) { this.children.push(...nodes); },
    appendChild(node) { this.children.push(node); return node; },
    ...extra,
  };
  return el;
}

async function loadRouteForm(mock) {
  const byId = {
    routeTypeSelect: makeRouteInput({ value: 'one_way' }),
    routeGroupEnabled: makeRouteInput({ checked: false }),
    routeGroupLockHint: makeRouteInput({ hidden: true }),
    previousGroupId: makeRouteInput(),
    previousRouteKey: makeRouteInput(),
    moreSummary: makeRouteInput(),
    multiCityBuilder: makeRouteInput(),
    originInput: makeRouteInput(),
    destinationInput: makeRouteInput(),
    departureDateInput: makeRouteInput(),
    returnDateInput: makeRouteInput(),
    originOptionsInput: makeRouteInput(),
    destinationOptionsInput: makeRouteInput(),
    passengersInput: makeRouteInput({ value: '1' }),
    transferPolicySelect: makeRouteInput({ value: 'any' }),
    airlinesInput: makeRouteInput(),
    resetRouteBtn: makeRouteInput(),
    routeGroupPanel: makeRouteInput({ hidden: true }),
    routeExpansionPreview: makeRouteInput(),
    expansionModeSelect: makeRouteInput({ value: 'cartesian' }),
    ...mock,
  };
  const document = {
    getElementById: (id) => byId[id] || null,
    querySelector: (sel) => {
      if (sel === '#routeMoreOptions > summary') return byId.moreSummary;
      return null;
    },
    querySelectorAll: (sel) => {
      if (sel === '.segment-row') return [makeRouteInput()];
      return [];
    },
    createElement: (tag) => makeRouteInput({ tagName: String(tag).toUpperCase() }),
  };
  const env = await createEsmContext({
    document,
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    window: { setTimeout: () => 0, clearTimeout() {} },
  }, ['app/store.js', 'app/route_form.js']);
  return { env, byId, namespace: env.namespace };
}

test('route_form: reset button hides while editing, group hint shortens, summary and preview text dedupe', async () => {
  const { env, byId, namespace } = await loadRouteForm();
  try {
    namespace.syncRouteResetButton();
    assert.equal(byId.resetRouteBtn.hidden, true, 'empty non-editing form hides reset');

    byId.originInput.value = 'PEK';
    namespace.syncRouteResetButton();
    assert.equal(byId.resetRouteBtn.hidden, false, 'non-editing with input shows reset');

    byId.previousRouteKey.value = 'PEK|SHA|2099-01-01||economy|any|1';
    namespace.syncRouteResetButton();
    assert.equal(byId.resetRouteBtn.hidden, true, 'single editing hides top reset even with input');

    byId.previousRouteKey.value = '';
    byId.previousGroupId.value = 'grp-1';
    namespace.syncRouteResetButton();
    assert.equal(byId.resetRouteBtn.hidden, true, 'group editing hides top reset');

    byId.previousGroupId.value = '';
    namespace.syncRouteResetButton();
    assert.equal(byId.resetRouteBtn.hidden, false);

    namespace.syncRouteGroupToggleState();
    assert.equal(byId.routeGroupEnabled.disabled, false);
    assert.equal(byId.routeGroupLockHint.hidden, true);

    byId.previousGroupId.value = 'grp-1';
    namespace.syncRouteGroupToggleState();
    assert.equal(byId.routeGroupEnabled.disabled, true);
    assert.equal(byId.routeGroupLockHint.hidden, false);
    assert.equal(byId.routeGroupLockHint.textContent, '整组更新，如需只改一条请取消编辑');

    byId.previousGroupId.value = '';
    byId.previousRouteKey.value = 'PEK|SHA|2099-01-01||economy|any|1';
    namespace.syncRouteGroupToggleState();
    assert.equal(byId.routeGroupEnabled.disabled, true);
    assert.equal(byId.routeGroupLockHint.hidden, false);
    assert.equal(byId.routeGroupLockHint.textContent, '编辑中不能切换批量方式');

    byId.previousRouteKey.value = '';
    byId.routeTypeSelect.value = 'one_way';
    namespace.syncRouteTypeMode();
    assert.equal(byId.moreSummary.textContent, '更多条件（可选）');

    byId.routeTypeSelect.value = 'multi_city';
    namespace.syncRouteTypeMode();
    assert.equal(byId.moreSummary.textContent, '更多条件（可选）');

    byId.routeTypeSelect.value = 'one_way';
    byId.routeGroupEnabled.checked = true;
    byId.originOptionsInput.value = 'PEK/PKX';
    byId.destinationOptionsInput.value = 'SHA';
    namespace.renderRouteExpansionPreview();
    assert.equal(byId.routeExpansionPreview.children.length, 2);
    assert.equal(byId.routeExpansionPreview.children[0].textContent, '预计创建 2 条航线');
    assert.equal(byId.routeExpansionPreview.children[1].textContent, '，保存后同组展示');
  } finally {
    env.cleanup();
  }
});

class AcEl {
  constructor(tag = 'div') {
    this.tagName = String(tag).toUpperCase();
    this._className = '';
    this._textContent = '';
    this.innerHTML = '';
    this.hidden = false;
    this.disabled = false;
    this.checked = false;
    this.value = '';
    this.open = false;
    this.dataset = {};
    this.style = { setProperty() {}, removeProperty() {} };
    this.children = [];
    this.attributes = {};
    this.listeners = {};
    this.options = [];
    this.parentElement = null;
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
  get textContent() { return this._textContent; }
  set textContent(v) { this._textContent = String(v ?? ''); this.children = []; }
  get childElementCount() { return this.children.length; }

  setAttribute(name, val) { this.attributes[name] = String(val); }
  getAttribute(name) { return Object.hasOwn(this.attributes, name) ? this.attributes[name] : null; }
  removeAttribute(name) { delete this.attributes[name]; }
  appendChild(child) { child.parentElement = this; this.children.push(child); return child; }
  append(...nodes) { nodes.forEach((n) => this.appendChild(n)); }
  prepend(...nodes) { this.children = [...nodes, ...this.children]; }
  replaceChildren(...nodes) { this.children = []; nodes.forEach((n) => this.appendChild(n)); }
  add(option) { if (option) this.options.push(option); }
  addEventListener(type, fn) { (this.listeners[type] || (this.listeners[type] = [])).push(fn); }
  removeEventListener() {}
  async emit(type, extra = {}) {
    for (const fn of (this.listeners[type] || [])) {
      await fn({ type, target: this, preventDefault() {}, ...extra });
    }
  }
  matches(sel) { return sel === 'select' && this.tagName === 'SELECT'; }
  closest(sel) {
    if (this._closest && sel in this._closest) return this._closest[sel];
    let cur = this.parentElement;
    while (cur) {
      if (sel === 'details' && cur.tagName === 'DETAILS') return cur;
      if (sel === 'section' && cur.tagName === 'SECTION') return cur;
      cur = cur.parentElement;
    }
    return null;
  }
  querySelector(sel) {
    if (this._q && sel in this._q) return this._q[sel];
    if (sel === '[type=submit]') return this._submitBtn || null;
    return null;
  }
  querySelectorAll(sel) {
    if (this._qa && sel in this._qa) return this._qa[sel];
    return [];
  }
  focus() {}
  scrollIntoView() {}
  cloneNode() { return new AcEl(this.tagName); }
  createTHead() { return { insertRow: () => new AcEl('tr') }; }
  createTBody() { return { insertRow: () => ({ insertCell: () => new AcEl('td'), appendChild() {} }) }; }
}

let jobSeq = 0;
function makeJob(status, extra = {}) {
  const now = Date.now();
  jobSeq += 1;
  return {
    job_id: `job-${status}-${jobSeq}`,
    status,
    stage: 'result_page',
    message: '测试任务',
    created_at: now - 10000,
    updated_at: now,
    deadline_at: now + 60000,
    request: {
      origin: 'PEK', destination: 'SHA', departure_date: futureDateText(30),
      query_engine: 'native', entry_mode: 'form', interaction_mode: 'wait', session_mode: 'persistent',
    },
    ...extra,
  };
}

async function loadAirchinaIife(initial = {}) {
  const byId = new Map();
  const add = (id, tag = 'div', extra = {}) => {
    const el = new AcEl(tag);
    el.id = id;
    Object.assign(el, extra);
    byId.set(id, el);
    return el;
  };

  add('airchinaExperimentPanel', 'section');
  const form = add('airchinaExperimentForm', 'form');
  const submitBtn = add('airchinaExperimentSubmit', 'button', { type: 'submit' });
  form._submitBtn = submitBtn;
  const expFields = {};
  for (const name of ['origin', 'destination', 'departure_date', 'cabin', 'flight_no', 'query_engine', 'entry_mode', 'interaction_mode', 'session_mode']) {
    expFields[name] = Object.assign(new AcEl(name === 'cabin' ? 'select' : 'input'), {
      name, type: name === 'cabin' ? 'select-one' : 'text', value: '',
      options: name === 'cabin' ? [{ value: 'economy' }, { value: 'business' }] : [],
    });
  }
  expFields.cabin.value = 'economy';
  expFields.auto_confirm_notices = Object.assign(new AcEl('input'), { name: 'auto_confirm_notices', type: 'checkbox', checked: true });
  form.elements = expFields;

  add('airchinaExperimentJobs', 'select');
  add('airchinaExperimentStatus');
  add('airchinaExperimentResults');
  add('airchinaExperimentNotices');
  add('airchinaExperimentError');
  add('airchinaExperimentContinue', 'button');
  add('airchinaExperimentCancel', 'button');
  add('airchinaSessionClose', 'button');
  add('airchinaSessionPrepare', 'button', { className: 'primary', textContent: '打开浏览器登录' });
  add('airchinaSessionRestore', 'button');
  add('airchinaSessionReady', 'button');
  add('airchinaSessionCancelPrepare', 'button');
  add('airchinaSessionBackupDelete', 'button');
  add('airchinaSessionBackup', 'input', { type: 'checkbox', checked: true });
  add('airchinaSessionStatus');
  add('airchinaSessionBadge', 'span', { className: 'status-badge idle' });
  add('airchinaTaskBadge', 'span', { className: 'status-badge idle' });
  add('airchinaNextAction', 'p', { className: 'airchina-next-action' });
  add('airchinaFormReset', 'button');
  add('airchinaExperimentRefresh', 'button');
  add('airchinaUseAsRouteBtn', 'button', { className: 'ghost' });

  const policyDetails = new AcEl('details');
  const policyText = add('airchinaQueryPolicy', 'p', { _closest: { details: policyDetails } });
  policyDetails.appendChild(policyText);
  add('airchinaQueryResume', 'button', { hidden: true });

  const workflow = add('airchinaWorkflow', 'ol');
  workflow.querySelectorAll = (sel) => (sel === 'li'
    ? ['prepare', 'query', 'run', 'results'].map((step) => ({ dataset: { step }, classList: { toggle() {} } }))
    : []);

  const document = {
    getElementById: (id) => byId.get(id) || null,
    createElement: (tag) => new AcEl(tag),
    querySelector: () => null,
    querySelectorAll: () => [],
    addEventListener() {},
  };

  const timers = new Map();
  let nextTimer = 1;
  const fakeWindow = {
    confirm: () => true,
    setTimeout: (fn, ms) => { const id = nextTimer++; timers.set(id, { fn, ms }); return id; },
    clearTimeout: (id) => { timers.delete(id); },
  };
  const localStorage = { getItem: () => null, setItem() {}, removeItem() {} };
  class OptionStub {
    constructor(text, value) { this.textContent = text; this.value = value; this.disabled = false; }
  }

  const state = {
    session: initial.session || { state: 'closed', backup: { available: false } },
    policy: initial.policy || { paused: false, pause_reason: null, active: false, retry_after_seconds: 0, min_interval_seconds: 30, cache_ttl_seconds: 120 },
    jobs: initial.jobs || [],
  };
  const requests = [];
  const confirmCalls = [];
  const fetchApi = async (url, options = {}) => {
    requests.push({ url, options });
    const method = options.method || 'GET';
    if (url.endsWith('/session') && method === 'GET') {
      return { ok: true, status: 200, json: async () => state.session };
    }
    if (url.endsWith('/session/backup') && method === 'DELETE') {
      return { ok: true, status: 200, json: async () => ({}) };
    }
    if (method !== 'GET') {
      return { ok: true, status: 200, json: async () => ({}) };
    }
    return { ok: true, status: 200, json: async () => ({ jobs: state.jobs, query_policy: state.policy }) };
  };

  const rawCode = fs.readFileSync(path.join(STATIC_DIR, 'airchina_experiment.js'), 'utf8');
  const scriptCode = rawCode
    .replace(/^import\s+[^\n]+;\s*$/gm, '')
    .replace(/\bimport\s*\(/g, '__dynamicImport(');

  const sandbox = {
    document,
    window: fakeWindow,
    localStorage,
    Option: OptionStub,
    FormData: class { constructor() {} entries() { return [][Symbol.iterator](); } [Symbol.iterator]() { return this.entries(); } },
    console,
    setTimeout: fakeWindow.setTimeout,
    clearTimeout: fakeWindow.clearTimeout,
    __dynamicImport: () => Promise.reject(new Error('unexpected dynamic import in forms test')),
    fetchApi,
    confirmAction: async (message, opts) => {
      confirmCalls.push({ message, opts });
      return state.confirmResult !== undefined ? state.confirmResult : true;
    },
  };
  vm.runInContext(scriptCode, vm.createContext(sandbox), { filename: path.join(STATIC_DIR, 'airchina_experiment.js') });
  for (let i = 0; i < 8; i += 1) await Promise.resolve();
  await new Promise((resolve) => setImmediate(resolve));

  const refreshJobs = async () => {
    await byId.get('airchinaExperimentRefresh').emit('click');
  };
  const refreshSession = async () => {
    await byId.get('airchinaSessionClose').emit('click');
  };

  return { byId, policyDetails, state, requests, confirmCalls, timers, refreshJobs, refreshSession };
}

test('airchina_experiment: session and task badge tones only highlight abnormal states', async () => {
  const ctx = await loadAirchinaIife();
  const { byId, state, refreshSession, refreshJobs } = ctx;
  const sessionBadge = byId.get('airchinaSessionBadge');
  const taskBadge = byId.get('airchinaTaskBadge');

  assert.equal(sessionBadge.className, 'status-badge idle');

  for (const [sessionState, expectedClass] of [
    ['error', 'status-badge error'],
    ['waiting_user', 'status-badge warning'],
    ['ready', 'status-badge ready'],
    ['retained', 'status-badge idle'],
    ['preparing', 'status-badge active'],
    ['closed', 'status-badge idle'],
  ]) {
    state.session = { state: sessionState, backup: { available: true } };
    await refreshSession();
    assert.equal(sessionBadge.className, expectedClass, `session badge for ${sessionState}`);
  }

  state.session = { state: 'ready', backup: { available: true } };
  for (const [jobStatus, expectedClass] of [
    ['failed', 'status-badge error'],
    ['timed_out', 'status-badge error'],
    ['interrupted', 'status-badge error'],
    ['waiting_user', 'status-badge warning'],
    ['inconclusive', 'status-badge warning'],
    ['cancelled', 'status-badge idle'],
    ['completed_reference', 'status-badge ready'],
    ['running', 'status-badge active'],
    ['queued', 'status-badge active'],
  ]) {
    state.jobs = [makeJob(jobStatus)];
    await refreshJobs();
    assert.equal(taskBadge.className, expectedClass, `task badge for ${jobStatus}`);
  }

  state.jobs = [];
  await refreshJobs();
  assert.equal(taskBadge.className, 'status-badge idle');
  assert.equal(taskBadge.textContent, '尚未选择任务');
});

test('airchina_experiment: nextAction text/class, policyDetails rising edge, status visibility and prepareSession downgrade', async () => {
  const ctx = await loadAirchinaIife();
  const { byId, policyDetails, state, refreshSession, refreshJobs } = ctx;
  const nextAction = byId.get('airchinaNextAction');
  const status = byId.get('airchinaExperimentStatus');
  const prepare = byId.get('airchinaSessionPrepare');

  assert.equal(status.hidden, false);
  assert.equal(status.textContent, '');

  state.jobs = [];
  state.policy = { ...state.policy, paused: false };
  await refreshJobs();
  assert.equal(status.hidden, false);
  assert.equal(status.textContent, '');
  assert.equal(policyDetails.open, false, 'not opened while policy is not paused');

  state.policy = { ...state.policy, paused: true };
  await refreshJobs();
  assert.equal(policyDetails.open, true, 'opens on paused rising edge');
  assert.equal(nextAction.className, 'airchina-next-action is-warning');

  policyDetails.open = false;
  await refreshJobs();
  await refreshJobs();
  assert.equal(policyDetails.open, false, 'user-closed details stays closed across polls');

  state.policy = { ...state.policy, paused: false };
  await refreshJobs();
  state.policy = { ...state.policy, paused: true };
  await refreshJobs();
  assert.equal(policyDetails.open, true, 'opens again on next paused rising edge after unpause');

  state.policy = { ...state.policy, paused: false };
  state.jobs = [];
  await refreshJobs();

  state.session = { state: 'closed', backup: { available: false } };
  await refreshSession();
  assert.equal(prepare.className, 'primary');
  assert.equal(prepare.textContent, '打开浏览器登录');
  assert.equal(nextAction.className, 'airchina-next-action');
  assert.equal(nextAction.textContent, '先在上方打开浏览器完成登录，再填写条件查询。');

  state.session = { state: 'preparing', backup: { available: false } };
  await refreshSession();
  assert.equal(prepare.className, 'primary');
  assert.equal(nextAction.className, 'airchina-next-action');
  assert.equal(nextAction.textContent, '正在准备浏览器与登录态，请稍候…');

  state.session = { state: 'waiting_user', backup: { available: false } };
  await refreshSession();
  assert.equal(prepare.className, 'primary');
  assert.equal(nextAction.className, 'airchina-next-action is-warning');
  assert.equal(nextAction.textContent, '请在 Chrome 完成登录或验证，再回来确认。');

  state.session = { state: 'ready', backup: { available: true } };
  await refreshSession();
  assert.equal(prepare.className, 'ghost');
  assert.equal(prepare.textContent, '重新打开浏览器');
  assert.equal(nextAction.className, 'airchina-next-action');
  assert.equal(nextAction.textContent, '登录态已准备，填写机场和日期后即可开始查询。');

  state.session = { state: 'retained', backup: { available: true } };
  await refreshSession();
  assert.equal(prepare.className, 'ghost');
  assert.equal(prepare.textContent, '重新打开浏览器');

  state.session = { state: 'ready', backup: { available: true } };
  state.jobs = [makeJob('waiting_user', { stage: 'form_inspection' })];
  await refreshJobs();
  assert.equal(nextAction.className, 'airchina-next-action is-warning');
  assert.equal(nextAction.textContent, '表单未能确认：请先在 Chrome 窗口检查并处理。');
  assert.equal(status.hidden, false);
  assert.ok(status.textContent.includes('官网表单'));

  state.jobs = [makeJob('waiting_user', { stage: 'results' })];
  await refreshJobs();
  assert.equal(nextAction.className, 'airchina-next-action is-warning');
  assert.equal(nextAction.textContent, '结果页需要人工处理：请在 Chrome 完成验证后回来继续读取。');

  state.jobs = [makeJob('running')];
  await refreshJobs();
  assert.equal(nextAction.className, 'airchina-next-action');
  assert.equal(nextAction.textContent, '查询进行中，已完成内容会保留。');
});

test('airchina_experiment: resume policy and delete backup use unified confirmAction copy and keep API flow', async () => {
  const ctx = await loadAirchinaIife();
  const { byId, state, requests, confirmCalls, refreshJobs } = ctx;

  state.policy = { ...state.policy, paused: true, active: false, retry_after_seconds: 0 };
  await refreshJobs();

  const plain = (value) => JSON.parse(JSON.stringify(value));
  confirmCalls.length = 0;
  state.confirmResult = false;
  await byId.get('airchinaQueryResume').emit('click');
  assert.equal(confirmCalls.length, 1);
  assert.deepEqual(plain(confirmCalls[0]), {
    message: '解除本地暂停不会自动提交查询；请先确认已在浏览器完成人工检查。',
    opts: { title: '解除国航查询暂停', confirmText: '解除暂停' },
  });
  assert.equal(requests.some((r) => r.url.endsWith('/policy/resume')), false, 'cancelled confirm must not POST resume');

  state.confirmResult = true;
  confirmCalls.length = 0;
  requests.length = 0;
  await byId.get('airchinaQueryResume').emit('click');
  assert.equal(confirmCalls.length, 1);
  assert.deepEqual(plain(confirmCalls[0]), {
    message: '解除本地暂停不会自动提交查询；请先确认已在浏览器完成人工检查。',
    opts: { title: '解除国航查询暂停', confirmText: '解除暂停' },
  });
  const resumePosts = requests.filter((r) => r.url === '/api/experiments/airchina/policy/resume' && r.options.method === 'POST');
  assert.equal(resumePosts.length, 1);
  assert.deepEqual(plain(JSON.parse(resumePosts[0].options.body)), { confirmed: true });

  state.session = { state: 'ready', backup: { available: true } };
  await byId.get('airchinaSessionClose').emit('click');
  confirmCalls.length = 0;
  requests.length = 0;
  await byId.get('airchinaSessionBackupDelete').emit('click');
  assert.equal(confirmCalls.length, 1);
  assert.deepEqual(plain(confirmCalls[0]), {
    message: '只删除本机加密登录态备份，不关闭浏览器、不清除 Chrome 持久档案。',
    opts: { title: '删除登录态备份', confirmText: '删除', danger: true },
  });
  assert.ok(requests.some((r) => r.url === '/api/experiments/airchina/session/backup' && r.options.method === 'DELETE'));

  ctx.timers.clear();
});
