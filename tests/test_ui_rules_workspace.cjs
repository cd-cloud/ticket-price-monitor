const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { createEsmContext } = require('./esm_ui_harness.cjs');

const root = path.join(__dirname, '..');
const html = fs.readFileSync(path.join(root, 'templates', 'index.html'), 'utf8');

function sliceBetween(source, startMarker, endMarker) {
  const start = source.indexOf(startMarker);
  assert.ok(start >= 0, `missing start marker: ${startMarker}`);
  const end = source.indexOf(endMarker, start);
  assert.ok(end > start, `missing end marker after ${startMarker}: ${endMarker}`);
  return source.slice(start, end);
}

function assertOrder(haystack, needles) {
  let prev = -1;
  for (const needle of needles) {
    const idx = haystack.indexOf(needle);
    assert.ok(idx >= 0, `missing ${needle}`);
    assert.ok(idx > prev, `expected ${needle} after previous item`);
    prev = idx;
  }
}

test('index.html route panel copy, core extra placement and preserved input attributes', () => {
  assert.ok(!html.includes('设置要监控的航线、目标价与自动查询规则。'));
  assert.ok(!html.includes('按实际行程顺序逐段填写出发地、目的地和日期。'));
  assert.ok(html.includes('<strong>多程分段</strong>'));
  assert.match(html, /<button id="addSegmentBtn"[^>]*>添加一程<\/button>/);
  assert.match(html, /data-date-offset="7">7天后</);
  assert.ok(!html.includes('data-date-offset="7">下周'));

  const savedSteps = sliceBetween(html, 'id="routeSavedNextSteps"', '</form>');
  assert.ok(savedSteps.includes('航线已保存'));
  assert.match(savedSteps, /id="savedGoTasksBtn"[^>]*>查看查询任务</);
  assert.match(savedSteps, /id="savedPrepareProfilesBtn"[^>]*>去浏览器档案登录</);

  const routeForm = sliceBetween(html, '<form id="routeForm"', '</form>');
  assertOrder(routeForm, ['id="multiCityBuilder"', 'class="span-2 route-core-extra"', 'class="span-2 provider-fieldset"', 'id="routeMoreOptions"']);

  const coreExtra = sliceBetween(routeForm, 'class="span-2 route-core-extra"', '<fieldset class="span-2 provider-fieldset">');
  assert.ok(!coreExtra.includes('data-single-route-field'));
  assert.match(coreExtra, /<label>\s*人数\s*<input id="passengersInput" name="passengers" type="number" min="1" max="9" value="1" required \/>\s*<\/label>/);
  assert.match(coreExtra, /<div class="target-price-field">\s*<span class="field-label">目标价（可选）<\/span>/);
  assert.match(coreExtra, /<select id="targetCurrencyInput" aria-label="目标价币种">/);
  assert.match(coreExtra, /<input id="targetPriceInput" name="target_price" type="number" min="1" max="1000000" step="1" aria-label="目标价金额"[^>]*\/>/);

  const moreOptions = sliceBetween(routeForm, '<details id="routeMoreOptions"', '</details>');
  assert.ok(!moreOptions.includes('passengersInput'));
  assert.ok(!moreOptions.includes('targetPriceInput'));
  assert.ok(moreOptions.includes('<summary>更多条件（可选）</summary>'));
  assert.ok(moreOptions.includes('<legend>批量添加</legend>'));
  assert.ok(moreOptions.includes('<span>按多个地点展开航线</span>'));
  assert.ok(moreOptions.includes('<input id="routeGroupEnabled" type="checkbox" />'));

  const hintMatch = html.match(/<p id="airchinaRouteHint"[^>]*>([^<]+)<\/p>/);
  assert.ok(hintMatch);
  assert.equal(hintMatch[1], '国航仅支持单程直飞、1 成人、明确机场三字码；报价为每成人不含税起价（机建燃油另计），低于目标价仅供参考、不计含税达标。');
  assert.ok(!hintMatch[1].includes('目标价与提醒按此口径比较'));

  for (const id of ['returnDateField', 'returnDateInput', 'cabinSelect', 'transferPolicySelect', 'airlinesInput']) {
    assert.ok(routeForm.includes(`id="${id}"`), `missing ${id}`);
  }
  assert.ok(!routeForm.includes('data-date-offset="7">下周'));
});

test('index.html tasks panel, log pre and script invariants', () => {
  assert.ok(!html.includes('查看各航线最近报价与查询记录；修改航线日期和监控规则请到「航线配置」。'));
  assert.match(html, /<button id="reloadBtn"[^>]*>刷新本地数据<\/button>/);
  assert.ok(!html.includes('id="reportBtn"'));
  assert.ok(html.includes('class="export-menu"'));
  assert.ok(html.includes('href="/download/report"'));
  assert.ok(html.includes('{{ csv_url }}'));
  assert.match(html, /<button id="clearTaskFiltersBtn"[^>]*\shidden>清除筛选<\/button>/);

  const metricsMatch = html.match(/<div id="monitorMetrics" class="monitor-metrics">([\s\S]*?)<\/div>\s*<div id="airchinaGateBanner"/);
  assert.ok(metricsMatch, 'monitorMetrics present without hidden and followed by airchinaGateBanner');
  const cards = metricsMatch[1].match(/<div class="metric-card">[\s\S]*?<\/div>/g) || [];
  assert.equal(cards.length, 4);
  const expectedLabels = ['监控航线', '当前最低', '较上次降价', '目标价达标'];
  cards.forEach((card, i) => {
    assert.equal(card, `<div class="metric-card"><span class="metric-label">${expectedLabels[i]}</span><strong class="metric-value">—</strong><span class="metric-sub">读取中</span></div>`);
  });

  assert.ok(html.includes('<div id="dashboardOverviewDetails"') || html.includes('<details id="dashboardOverviewDetails"'));
  assert.ok(html.includes('id="dashboardOverviewSummary"'));
  assert.ok(html.includes('id="runProgressSummary"'));
  assert.ok(html.includes('id="resultChangeSummary"'));
  assert.ok(html.includes('<pre id="logBox">加载中...</pre>'));

  assert.ok(html.includes('<script type="module" src="/static/app.js?v={{ static_version }}"></script>'));
  assert.ok(!html.includes('<script src="/static/app/'));
  const inlineScript = 'document.querySelector(".shell").appendChild(document.getElementById("airchinaExperimentTemplate").content.cloneNode(true));';
  assert.ok(html.includes(inlineScript));
});

test('index.html airchina template structure, order and copy contract', () => {
  const tpl = sliceBetween(html, '<template id="airchinaExperimentTemplate">', '</template>');
  assert.ok(tpl.includes('日常监控请在「航线配置」勾选国航；本页用于登录准备、指定航班查看与排障。'));
  assert.ok(!tpl.includes('id="airchinaFormHint"'));

  const workflow = sliceBetween(tpl, '<ol id="airchinaWorkflow"', '</ol>');
  assertOrder(workflow, [
    '<li data-step="prepare" class="active"><span>1</span>准备登录态</li>',
    '<li data-step="query"><span>2</span>查询条件</li>',
    '<li data-step="run"><span>3</span>查询进度</li>',
    '<li data-step="results"><span>4</span>查询结果</li>',
  ]);

  const h3s = [...tpl.matchAll(/<h3>([^<]+)<\/h3>/g)].map(m => m[1]);
  assert.deepEqual(h3s, ['准备登录态', '查询条件', '查询进度', '查询结果']);

  const sessionDetails = sliceBetween(tpl, '<summary>备份、会话管理与查询保护</summary>', '</details>');
  assertOrder(sessionDetails, ['id="airchinaSessionBackup"', '<div class="actions">', 'id="airchinaSessionRestore"', 'id="airchinaQueryPolicy"', 'id="airchinaQueryResume"']);
  assert.ok(sessionDetails.includes('就绪后保存本机加密登录态备份'));
  assert.ok(!sessionDetails.includes('不导出 Cookie/token'));
  assert.match(sessionDetails, /<button id="airchinaQueryResume"[^>]*hidden>解除国航查询暂停<\/button>/);

  const form = sliceBetween(tpl, '<form id="airchinaExperimentForm"', '</form>');
  assertOrder(form, [
    'class="airchina-basic-fields"',
    'id="airchinaAdvancedSettings"',
    'id="airchinaAdvancedSettingsSummary">指定航班与通知（可选）</summary>',
    'id="airchinaExperimentError" role="alert" aria-live="assertive"',
    'class="actions airchina-primary-actions"',
    'type="submit" class="primary">开始查询',
    'id="airchinaFormReset"',
    'id="airchinaUseAsRouteBtn"',
  ]);
  assert.ok(form.includes('带入航线配置表单'));
  for (const name of ['origin', 'destination', 'departure_date', 'cabin', 'flight_no', 'auto_confirm_notices', 'query_engine', 'entry_mode', 'interaction_mode', 'session_mode']) {
    assert.ok(form.includes(`name="${name}"`), `missing name=${name}`);
  }

  assert.ok(tpl.includes('<summary>限制与说明</summary>'));
  assert.ok(tpl.includes('<p>仅支持 1 成人单程（未来 365 天内）；单次查询最长等待 4 分钟。</p>'));
  assert.ok(!tpl.includes('<summary>使用说明</summary>'));

  assert.match(tpl, /<p id="airchinaNextAction" class="airchina-next-action">/);
  assert.match(tpl, /<div id="airchinaExperimentStatus" role="status" aria-live="polite">尚未选择任务。<\/div>/);
  const runActions = sliceBetween(tpl, '<div class="actions airchina-run-actions">', '</div>');
  assertOrder(runActions, [
    'id="airchinaExperimentContinue"',
    'id="airchinaExperimentCancel"',
    'id="airchinaExperimentJobs"',
    'id="airchinaExperimentRefresh"',
  ]);
  assert.ok(runActions.includes('我已手动处理，继续读取'));
  assert.ok(runActions.includes('取消任务'));
  assert.match(runActions, /id="airchinaExperimentRefresh"[^>]*>刷新任务记录<\/button>/);

  assert.ok(tpl.includes('参考信息，不代表可出票'));
  assert.ok(tpl.includes('<div id="airchinaExperimentResults" class="airchina-experiment-results"><div class="airchina-results-skeleton" aria-hidden="true"><table class="history-table airchina-skeleton-table">'));
});

function loadAppJs({ overrides = {}, stateOverrides = {} } = {}) {
  const code = fs.readFileSync(path.join(root, 'static', 'app.js'), 'utf8')
    .replace(/^import\s+\{([\s\S]*?)\}\s+from\s+["']([^"']+)["'];?\s*$/gm, (_m, names, spec) => `const {${names}} = __deps[${JSON.stringify(spec)}];`)
    .replace(/^export\s+/gm, '')
    .replace(/import\(["']\.\/airchina_experiment\.js["']\)/g, 'Promise.resolve({})');

  const elements = new Map();
  const makeEl = (id) => ({
    id,
    dataset: {},
    style: { setProperty() {}, removeProperty() {} },
    classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
    listeners: {},
    hidden: false,
    disabled: false,
    value: '',
    innerHTML: '',
    textContent: id === 'reloadBtn' ? '刷新本地数据' : '',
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
    getElementById(id) {
      if (!elements.has(id)) elements.set(id, makeEl(id));
      return elements.get(id);
    },
    querySelector: () => null,
    querySelectorAll: () => [],
    createElement: (tag) => makeEl(`created-${tag}`),
    addEventListener() {},
    removeEventListener() {},
  };

  const asyncNoop = async () => ({});
  const noop = () => {};
  const dashboardState = {
    data: { tasks: [], routes: [], airchina_query_policy: {} },
  };
  if (stateOverrides.dashboardData) Object.assign(dashboardState.data, stateOverrides.dashboardData);
  const baseState = {
    dashboardState,
    workspaceState: { activeTab: 'tasks' },
    tailState: { results: { loaded: false, items: [] }, job: { items: [] } },
  };

  const moduleStubs = {
    './app/store.js': baseState,
    './app/common.js': { notifyComplete: noop, confirmAction: async () => true },
    './app/route_form.js': {
      submitRouteForm: asyncNoop, deleteRoute: asyncNoop, deleteRouteGroup: asyncNoop, runRouteGroup: asyncNoop,
      toggleAutoQuery: asyncNoop, toggleGroupAutoQuery: asyncNoop, runSingleRoute: asyncNoop,
      formatDateInputValue: () => '',
    },
    './app/dashboard.js': {
      fetchDashboard: asyncNoop, fetchLog: asyncNoop, runAction: asyncNoop, runAsyncQuery: asyncNoop,
      scheduleDashboardPolling: noop, handleAirchinaMonitorAction: asyncNoop,
    },
    './app/browser_profiles.js': { fetchBrowserProfiles: asyncNoop },
    './app/tail_jobs.js': { tailBusy: () => false, initializeTailWorkspace: asyncNoop, showTailError: noop },
    './app/tail_results.js': { renderTailResults: noop },
    './app/workspace.js': { organizeDashboardLayout: noop, setWorkspaceTab: noop },
  };
  for (const [spec, extra] of Object.entries(overrides)) {
    moduleStubs[spec] = { ...(moduleStubs[spec] || {}), ...extra };
  }
  const deps = new Proxy({}, {
    get(_t, spec) {
      const stub = moduleStubs[spec] || {};
      return new Proxy(stub, {
        get(target, name) {
          if (name in target) return target[name];
          return noop;
        },
      });
    },
  });

  const sandbox = {
    __deps: deps,
    document: doc,
    window: { addEventListener: noop, removeEventListener: noop, setTimeout, clearTimeout, location: { replace: noop }, matchMedia: () => ({ matches: false }), innerWidth: 1280, innerHeight: 900 },
    localStorage: { getItem: () => null, setItem: noop, removeItem: noop },
    setTimeout, clearTimeout,
    setInterval: () => 1,
    clearInterval: noop,
    console: { log: noop, warn: noop, error: noop, info: noop },
    Promise, Date, JSON, Number, String, Array, Object,
  };
  vm.runInContext(code, vm.createContext(sandbox), { filename: 'static/app.js' });
  return { doc, elements, makeEl };
}

test('app.js keeps static imports and organize-before-dynamic-import ordering', () => {
  const src = fs.readFileSync(path.join(root, 'static', 'app.js'), 'utf8');
  assert.ok(src.includes('runAction'));
  assert.ok(src.includes('handleAirchinaMonitorAction'));
  assert.ok(!src.includes('reportBtn'));
  assert.ok(src.indexOf('organizeDashboardLayout();') < src.indexOf('import("./airchina_experiment.js")'));
});

test('app.js reloadBtn refreshes local data with updated toast/error copy and restores label', async () => {
  const toasts = [];
  let dashCalls = 0;
  let logCalls = 0;
  const env = loadAppJs({
    overrides: {
      './app/common.js': { notifyComplete: (msg, opts) => toasts.push({ msg, opts }) },
      './app/dashboard.js': {
        fetchDashboard: async () => { dashCalls += 1; },
        fetchLog: async () => { logCalls += 1; },
      },
    },
  });
  const btn = env.elements.get('reloadBtn');
  const listener = btn.listeners.click[0];
  const baseDash = dashCalls;
  const baseLog = logCalls;
  await listener();
  assert.equal(dashCalls - baseDash, 1);
  assert.equal(logCalls - baseLog, 1);
  assert.equal(toasts.at(-1).msg, '本地数据已刷新');
  assert.equal(btn.textContent, '刷新本地数据');
  assert.equal(btn.disabled, false);

  let failReload = false;
  const failEnv = loadAppJs({
    overrides: {
      './app/common.js': { notifyComplete: (msg, opts) => toasts.push({ msg, opts }) },
      './app/dashboard.js': {
        fetchDashboard: async () => { if (failReload) throw new Error(''); },
        fetchLog: async () => {},
      },
    },
  });
  const failBtn = failEnv.elements.get('reloadBtn');
  failReload = true;
  await failBtn.listeners.click[0]();
  assert.equal(failBtn.textContent, '刷新本地数据');
  assert.equal(failBtn.disabled, false);
  assert.ok(toasts.some(t => t.msg === '刷新本地数据失败'));
});

test('app.js gate open-workspace recovers in place and resume-policy uses unified confirm copy', async () => {
  const calls = { recover: [], tabs: [], confirm: [], posts: [], dash: 0, toasts: [] };
  let confirmResult = true;
  let recoverFails = false;
  const env = loadAppJs({
    overrides: {
      './app/common.js': {
        notifyComplete: (msg, opts) => calls.toasts.push({ msg, opts }),
        confirmAction: async (message, opts) => { calls.confirm.push({ message: String(message), opts: { ...opts } }); return confirmResult; },
      },
      './app/dashboard.js': {
        handleAirchinaMonitorAction: async (action, key) => {
          calls.recover.push([action, key]);
          if (recoverFails) throw new Error('open failed');
          return {};
        },
        fetchDashboard: async () => { calls.dash += 1; },
      },
      './app/api.js': {
        fetchApi: async (url, options) => {
          calls.posts.push({ url, options });
          return { ok: true, status: 200, json: async () => ({}) };
        },
        responseErrorMessage: async (_r, fallback) => fallback,
      },
      './app/workspace.js': {
        organizeDashboardLayout: () => {},
        setWorkspaceTab: (tab) => calls.tabs.push(tab),
      },
    },
  });
  const banner = env.elements.get('airchinaGateBanner');
  const click = banner.listeners.click[0];

  const openBtn = env.makeEl('openBtn');
  openBtn.dataset = { airchinaBannerAction: 'open-workspace' };
  openBtn.closest = (sel) => (sel === 'button[data-airchina-banner-action]' ? openBtn : null);
  await click({ target: openBtn });
  assert.deepEqual(calls.recover, [['airchina-recover', '']]);
  assert.deepEqual(calls.tabs, []);
  assert.equal(openBtn.disabled, false);

  recoverFails = true;
  await click({ target: openBtn });
  assert.equal(openBtn.disabled, false);
  assert.equal(calls.recover.length, 2);
  recoverFails = false;

  const resumeBtn = env.makeEl('resumeBtn');
  resumeBtn.dataset = { airchinaBannerAction: 'resume-policy' };
  resumeBtn.closest = (sel) => (sel === 'button[data-airchina-banner-action]' ? resumeBtn : null);
  confirmResult = false;
  await click({ target: resumeBtn });
  assert.equal(calls.posts.length, 0);
  assert.deepEqual(calls.confirm[0], {
    message: '解除本地暂停不会自动提交查询；请先确认已在浏览器完成人工检查。',
    opts: { title: '解除国航查询暂停', confirmText: '解除暂停' },
  });

  confirmResult = true;
  const baseDash = calls.dash;
  await click({ target: resumeBtn });
  assert.equal(calls.posts.length, 1);
  assert.equal(calls.posts[0].url, '/api/experiments/airchina/policy/resume');
  assert.deepEqual(JSON.parse(calls.posts[0].options.body), { confirmed: true });
  assert.equal(calls.dash - baseDash, 1);
});

test('app.js delete route/group confirms share unified copy and keep API behavior', async () => {
  const confirms = [];
  const deleted = { routes: [], groups: [] };
  let allow = true;
  const env = loadAppJs({
    stateOverrides: {
      dashboardData: {
        routes: [
          { route_key: 'RK1', origin: '北京', destination: '上海', providers: ['ctrip', 'airchina'] },
          { route_key: 'RK2', origin: '广州', destination: '成都', providers: ['ctrip'] },
        ],
      },
    },
    overrides: {
      './app/common.js': {
        notifyComplete: () => {},
        confirmAction: async (message, opts) => { confirms.push({ message: String(message), opts: { ...opts } }); return allow; },
      },
      './app/route_form.js': {
        deleteRoute: async (key) => { deleted.routes.push(key); },
        deleteRouteGroup: async (id) => { deleted.groups.push(id); },
      },
    },
  });
  const makeBtn = (dataset) => {
    const btn = env.makeEl('b');
    btn.dataset = dataset;
    btn.closest = (sel) => (sel.startsWith('button[') ? btn : null);
    return btn;
  };
  const tableClick = env.elements.get('taskTableBody').listeners.click[0];
  const routeClick = env.elements.get('routeList').listeners.click[0];

  await tableClick({ target: makeBtn({ taskAction: 'delete-route', key: 'RK1' }) });
  assert.deepEqual(confirms.at(-1).opts, { title: '删除航线', confirmText: '删除', danger: true });
  assert.equal(confirms.at(-1).message, '北京 → 上海（关联 2 个平台监控行一并移除），历史快照保留。');

  await routeClick({ target: makeBtn({ action: 'delete', key: 'RK2' }) });
  assert.deepEqual(confirms.at(-1).opts, { title: '删除航线', confirmText: '删除', danger: true });
  assert.equal(confirms.at(-1).message, '广州 → 成都 的监控配置将移除，历史快照保留。');
  assert.deepEqual(deleted.routes, ['RK1', 'RK2']);

  await tableClick({ target: makeBtn({ taskAction: 'delete-group', groupId: 'G1' }) });
  const groupConfirmA = confirms.at(-1);
  await routeClick({ target: makeBtn({ action: 'delete-group', groupId: 'G2' }) });
  const groupConfirmB = confirms.at(-1);
  assert.deepEqual(groupConfirmA, groupConfirmB);
  assert.deepEqual(groupConfirmA, {
    message: '组内全部候选航线将移除，历史快照保留在本地。',
    opts: { title: '删除整组航线', confirmText: '删除', danger: true },
  });
  assert.deepEqual(deleted.groups, ['G1', 'G2']);

  allow = false;
  await tableClick({ target: makeBtn({ taskAction: 'delete-route', key: 'RK1' }) });
  assert.deepEqual(deleted.routes, ['RK1', 'RK2']);
});

function makeNode(extra = {}) {
  return {
    hidden: false,
    className: '',
    textContent: '',
    dataset: {},
    classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
    setAttribute() {},
    ...extra,
  };
}

test('workspace.js organizeDashboardLayout pre-creates taskViewTabs and preheats settings', async () => {
  const calls = { taskViewTabs: 0, settings: [] };
  const taskPanel = makeNode();
  const taskTableBody = makeNode({ closest: (sel) => (sel === 'section' ? taskPanel : null) });
  const workspaceTabs = makeNode();
  const { namespace, setOverride, cleanup } = await createEsmContext({
    localStorage: { getItem: () => null, setItem() {} },
    window: { dispatchEvent() {} },
    Event,
    document: {
      body: { dataset: {} },
      documentElement: { style: { removeProperty() {}, setProperty() {} } },
      getElementById: (id) => ({ taskTableBody, workspaceTabs }[id] || null),
      querySelector: () => null,
      querySelectorAll: () => [],
    },
  }, ['app/store.js', 'app/workspace.js']);
  try {
    setOverride('app/dashboard.js', 'ensureTaskDetailDrawer', () => {});
    setOverride('app/dashboard.js', 'ensureTaskViewTabs', () => { calls.taskViewTabs += 1; });
    setOverride('app/dashboard.js', 'renderGlobalRunStatus', () => {});
    setOverride('app/dashboard.js', 'scheduleDashboardPolling', () => {});
    setOverride('app/tail_form.js', 'ensureTailDiscoveryPanel', () => {});
    setOverride('app/browser_profiles.js', 'ensureBrowserProfilePanel', () => {});
    setOverride('app/browser_profiles.js', 'renderLoginGuideBanner', () => {});
    setOverride('app/settings.js', 'ensureSettingsPanel', () => {});
    setOverride('app/settings.js', 'fetchSettings', async (announce) => { calls.settings.push(announce); });
    namespace.setWorkspaceTab('tail', { persist: false });
    calls.settings.length = 0;
    namespace.organizeDashboardLayout();
    await new Promise(resolve => setTimeout(resolve, 0));
    assert.equal(calls.taskViewTabs, 1);
    assert.deepEqual(calls.settings, [false]);
  } finally {
    cleanup();
  }
});

test('workspace.js setWorkspaceTab closes drawer and refreshes login guide on change only', async () => {
  const panels = {
    routes: makeNode(),
    tasks: makeNode(),
    tail: makeNode(),
    profiles: makeNode(),
    insights: makeNode(),
    experiments: makeNode(),
    settings: makeNode(),
  };
  const taskTableBody = makeNode({ closest: (sel) => (sel === 'section' ? panels.tasks : null) });
  const drawer = makeNode({ hidden: false, returnFocus: { id: 'origin' } });
  const nextSteps = makeNode({ hidden: false });
  let guideCalls = 0;
  const { namespace, setOverride, cleanup } = await createEsmContext({
    localStorage: { getItem: () => 'tail', setItem() {} },
    window: { dispatchEvent() {} },
    Event,
    document: {
      body: { dataset: {} },
      documentElement: { style: { removeProperty() {}, setProperty() {} } },
      getElementById: (id) => ({
        taskTableBody,
        taskDetailDrawer: drawer,
        routeSavedNextSteps: nextSteps,
        tailDiscoveryPanel: panels.tail,
        browserProfilePanel: panels.profiles,
        airchinaExperimentPanel: panels.experiments,
        settingsPanel: panels.settings,
      }[id] || null),
      querySelector: (sel) => ({ '.route-grid': panels.routes, '.log-workspace': panels.insights }[sel] || null),
      querySelectorAll: () => [],
    },
  }, ['app/store.js', 'app/workspace.js']);
  try {
    setOverride('app/browser_profiles.js', 'renderLoginGuideBanner', () => { guideCalls += 1; });
    setOverride('app/dashboard.js', 'scheduleDashboardPolling', () => {});
    namespace.workspaceState.activeTab = 'tail';
    namespace.setWorkspaceTab('tasks', { persist: false });
    assert.equal(drawer.hidden, true);
    assert.equal(drawer.returnFocus, null);
    assert.equal(nextSteps.hidden, true);
    assert.equal(guideCalls, 1);

    drawer.hidden = false;
    namespace.setWorkspaceTab('tasks', { persist: false });
    assert.equal(drawer.hidden, false, 'unchanged tab does not close drawer again');
    assert.equal(guideCalls, 1);

    setOverride('app/browser_profiles.js', 'renderLoginGuideBanner', () => { throw new Error('mock banner failure'); });
    assert.doesNotThrow(() => namespace.setWorkspaceTab('routes', { persist: false }));
    assert.equal(drawer.hidden, true);
  } finally {
    cleanup();
  }
});

test('workspace.js updateWorkspaceTabs flags profiles alert only and keeps 甩尾发现 label', async () => {
  const badges = {};
  const buttons = {};
  const options = {};
  for (const key of ['routes', 'tasks', 'tail', 'profiles']) {
    badges[key] = makeNode({ className: 'old-class' });
    buttons[key] = makeNode({ firstChild: { textContent: `${{ routes: '航线配置', tasks: '查询任务', tail: '甩尾发现', profiles: '浏览器档案' }[key]} ` } });
    options[key] = makeNode();
  }
  const tabs = makeNode({
    querySelector(sel) {
      let m = sel.match(/^\[data-workspace-count="(\w+)"\]$/);
      if (m) return badges[m[1]] || null;
      m = sel.match(/^\[data-workspace-tab="(\w+)"\]$/);
      if (m) return buttons[m[1]] || null;
      m = sel.match(/^\[data-workspace-option="(\w+)"\]$/);
      if (m) return options[m[1]] || null;
      return null;
    },
  });
  const { namespace, setOverride, cleanup } = await createEsmContext({
    localStorage: { getItem: () => null, setItem() {} },
    window: {},
    document: {
      body: { dataset: {} },
      getElementById: (id) => (id === 'workspaceTabs' ? tabs : null),
      querySelector: () => null,
      querySelectorAll: () => [],
    },
  }, ['app/store.js', 'app/workspace.js']);
  try {
    setOverride('app/dashboard.js', 'renderGlobalRunStatus', () => {});
    namespace.dashboardState.data.routes = [{ route_key: 'R1' }, { route_key: 'R2' }];
    namespace.browserProfileState.data.providers = [
      { provider: 'ctrip', login_state: 'login_required', chrome_enabled: true, chrome_profile: { locked: false, selected_ok: false } },
    ];
    namespace.updateWorkspaceTabs();

    assert.equal(badges.routes.textContent, '2');
    assert.equal(badges.routes.hidden, false);
    assert.equal(badges.routes.className, '');
    assert.equal(badges.profiles.className, 'is-alert');
    assert.equal(badges.profiles.hidden, false);
    assert.equal(badges.profiles.textContent, '1 待登录');
    assert.equal(options.profiles.textContent, '浏览器档案 · 1 待登录');
    assert.equal(options.tail.textContent, '甩尾发现');

    namespace.browserProfileState.data.providers = [];
    namespace.updateWorkspaceTabs();
    assert.equal(badges.profiles.className, '');
    assert.equal(badges.profiles.hidden, true);
    assert.equal(options.profiles.textContent, '浏览器档案');
  } finally {
    cleanup();
  }
});
