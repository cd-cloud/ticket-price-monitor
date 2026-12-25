const {test} = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const {createEsmContext} = require('./esm_ui_harness.cjs');

async function storeContext(savedTab = null) {
  const h = await createEsmContext({
    localStorage: {getItem: key => key === 'activeWorkspaceTab' ? savedTab : null},
    window: {},
  }, ['app/store.js']);
  return h.ctx;
}

test('store provides independent initial dashboard and browser profile state', async () => {
  const ctx = await storeContext();
  assert.equal(vm.runInContext('dashboardState.activeTaskView', ctx), 'all');
  assert.equal(vm.runInContext('dashboardState.data.tasks.length', ctx), 0);
  assert.equal(vm.runInContext('browserProfileState.data.providers.length', ctx), 0);
  assert.equal(vm.runInContext('dashboardState.pollInFlight', ctx), false);
});

test('workspace state restores the saved tab and falls back to tail discovery', async () => {
  const restored = await storeContext('routes');
  assert.equal(vm.runInContext('workspaceState.activeTab', restored), 'routes');
  const initial = await storeContext();
  assert.equal(vm.runInContext('workspaceState.activeTab', initial), 'tail');
});

test('fetchApi passes ordinary requests through unchanged', async () => {
  let call;
  const response = {ok: true};
  const {ctx, cleanup} = await createEsmContext({
    fetch: async (...args) => { call = args; return response; },
  }, ['app/api.js']);
  try {
    const result = await vm.runInContext('fetchApi("/api/test", {method:"POST"})', ctx);
    assert.equal(result, response);
    assert.equal(call[0], '/api/test');
    assert.equal(call[1].method, 'POST');
    assert.deepEqual(Object.keys(call[1]), ['method']);
  } finally {
    cleanup();
  }
});

test('fetchApi applies a timeout signal without leaking timeoutMs and clears the timer', async () => {
  let call, timerCallback, cleared = false;
  const {ctx, cleanup} = await createEsmContext({
    AbortController,
    fetch: async (...args) => { call = args; return {ok: true}; },
    setTimeout: callback => { timerCallback = callback; return 'timer'; },
    clearTimeout: timer => { cleared = timer === 'timer'; },
  }, ['app/api.js']);
  try {
    await vm.runInContext('fetchApi("/api/test", {method:"POST", timeoutMs:1500})', ctx);
    assert.equal(call[1].method, 'POST');
    assert.equal(Object.hasOwn(call[1], 'timeoutMs'), false);
    assert.ok(call[1].signal instanceof AbortSignal);
    assert.equal(typeof timerCallback, 'function');
    assert.equal(cleared, true);
  } finally {
    cleanup();
  }
});

test('responseErrorMessage preserves JSON detail, error and plain text fallbacks', async () => {
  const {ctx} = await createEsmContext({}, ['app/api.js']);
  const cases = [
    ['{"detail":"保存失败"}', 'fallback', '保存失败'],
    ['{"error":"读取失败"}', 'fallback', '读取失败'],
    ['plain failure', 'fallback', 'plain failure'],
    ['', 'fallback', 'fallback'],
  ];
  for (const [body, fallback, expected] of cases) {
    const actual = await vm.runInContext(
      `responseErrorMessage({text:async()=>${JSON.stringify(body)}}, ${JSON.stringify(fallback)})`, ctx,
    );
    assert.equal(actual, expected);
  }
});

test('tail state exposes independent form, job, results and connection groups', async () => {
  const ctx = await storeContext();
  assert.equal(vm.runInContext('tailState.form.safeBatchSize', ctx), 3);
  assert.equal(vm.runInContext('tailState.job.activeId', ctx), '');
  assert.equal(vm.runInContext('tailState.results.view', ctx), 'current');
  assert.equal(vm.runInContext('tailState.connection.unknown', ctx), false);
  assert.equal(vm.runInContext('tailState.form !== tailState.job && tailState.job !== tailState.results', ctx), true);
});

test('airport labels read tail candidate names from module state without window globals', async () => {
  const {ctx} = await createEsmContext({
    localStorage: {getItem: () => null},
    window: {},
    document: {addEventListener() {}},
  }, ['app/store.js', 'airport_ui.js']);
  vm.runInContext('tailState.form.candidateNames.ZZTEST = "测试航司"', ctx);
  assert.equal(vm.runInContext('window.tailCandidateNames', ctx), undefined);
  assert.equal(vm.runInContext('airportCodeDisplayText("ZZTEST")', ctx), '测试航司 (ZZTEST)');
});

test('fetchApi relies on the HttpOnly session cookie and never reads URL or web storage tokens', async () => {
  let call;
  const {ctx, cleanup} = await createEsmContext({
    window: {
      get location() { throw new Error('location token access is forbidden'); },
      get sessionStorage() { throw new Error('session token access is forbidden'); },
    },
    fetch: async (...args) => { call = args; return {ok: true}; },
  }, ['app/api.js']);
  try {
    await vm.runInContext('fetchApi("/api/dashboard")', ctx);
    assert.equal(call[0], '/api/dashboard');
    assert.deepEqual(Object.keys(call[1]), []);
  } finally {
    cleanup();
  }
});

test('dashboard render functions escape untrusted route and snapshot text', async () => {
  const createdElements = [];
  function makeElement(tag) {
    return {
      tagName: tag,
      className: '',
      innerHTML: '',
      value: '',
      textContent: '',
      classList: {add() {}, toggle() {}},
      appendChild(child) { createdElements.push(child); },
      setAttribute() {},
    };
  }
  const elementsById = {
    providerCheckboxes: makeElement('div'),
    providerFilter: makeElement('select'),
    routeList: makeElement('div'),
  };
  const {ctx} = await createEsmContext({
    localStorage: {getItem: () => null},
    window: {},
    document: {
      getElementById: id => elementsById[id] || null,
      createElement: tag => makeElement(tag),
    },
  }, ['app/store.js', 'app/common.js', 'app/dashboard.js']);
  ctx.airportCodeDisplayText = code => String(code || '');

  vm.runInContext('renderProviderOptions(["ctrip\\"><img src=x onerror=alert(1)>"])', ctx);
  assert.ok(!createdElements[0].innerHTML.includes('<img src=x'));

  const row = vm.runInContext(`renderTaskRow(${JSON.stringify({
    status: 'ok',
    provider: 'ctrip',
    route_key: 'SHA|PEK|2099-01-01"><script>alert(1)</script>',
    origin: 'SHA',
    destination: 'PEK',
    departure_date: '2099-01-01',
    cabin: '<b>evil</b>',
    transfer_policy: '<i>evil</i>',
    preferred_airlines: ['<svg onload=1>'],
    latest_price: 500,
    currency: '<img src=x onerror=1>',
  })})`, ctx);
  assert.ok(!row.innerHTML.includes('<script>'));
  assert.ok(!row.innerHTML.includes('<svg onload=1>'));
  assert.ok(!row.innerHTML.includes('<img src=x onerror=1>'));

  vm.runInContext(`renderRoutes([${JSON.stringify({
    route_key: 'SHA|PEK"><img src=x onerror=1>',
    route_type: 'one_way',
    origin: 'SHA',
    destination: 'PEK',
    departure_date: '2099-01-01',
    cabin: 'economy',
    transfer_policy: 'any',
    passengers: '<script>1</script>',
    providers: ['<b>ctrip</b>'],
    preferred_airlines: ['<i>CA</i>'],
    auto_query_enabled: false,
  })}])`, ctx);
  const card = createdElements[createdElements.length - 1];
  assert.ok(!card.innerHTML.includes('<img src=x onerror=1>'));
  assert.ok(!card.innerHTML.includes('<b>ctrip</b>'));
  assert.ok(!card.innerHTML.includes('<i>CA</i>'));
});

test('dashboard task groups never compare different currencies or quote terms', async () => {
  const {ctx} = await createEsmContext({
    localStorage: {getItem: () => null},
    window: {},
  }, ['app/store.js', 'app/common.js', 'app/dashboard.js']);

  const result = vm.runInContext(`(() => {
    const base = {
      currency: 'CNY', passengers: 1, cabin: 'economy', departure_date: '2099-01-01',
      route_type: 'one_way', transfer_policy: 'any', preferred_airlines: [],
      quote_terms: {price_basis: 'per_person', tax_included: true, priced_passengers: 1},
    };
    const differentCurrency = summarizeTaskGroup({tasks: [
      {...base, latest_price: 100, currency: 'USD'},
      {...base, latest_price: 1000},
    ]});
    const differentPassengers = summarizeTaskGroup({tasks: [
      {...base, latest_price: 100},
      {...base, latest_price: 90, passengers: 2, quote_terms: {...base.quote_terms, priced_passengers: 2}},
    ]});
    const comparable = summarizeTaskGroup({tasks: [
      {...base, latest_price: 100},
      {...base, latest_price: 90},
    ]});
    return {
      differentCurrency: {best: differentCurrency.best, comparable: differentCurrency.comparable},
      differentPassengers: {best: differentPassengers.best, comparable: differentPassengers.comparable},
      comparable: {best: comparable.best.latest_price, comparable: comparable.comparable},
    };
  })()`, ctx);

  assert.equal(result.differentCurrency.best, null);
  assert.equal(result.differentCurrency.comparable, false);
  assert.equal(result.differentPassengers.best, null);
  assert.equal(result.differentPassengers.comparable, false);
  assert.equal(result.comparable.best, 90);
  assert.equal(result.comparable.comparable, true);
});

test('workspace tab persistence writes and reads the same localStorage key with ARIA tabs', async () => {
  const saved = new Map();
  const makeNode = () => ({
    hidden: false,
    dataset: {},
    attrs: {},
    classList: {add() {}, toggle() {}},
    setAttribute(k, v) { this.attrs[k] = v; },
    addEventListener() {},
    querySelector() { return null; },
    querySelectorAll() { return []; },
  });
  const panels = {
    routes: makeNode(),
    tasks: makeNode(),
    tail: makeNode(),
    profiles: makeNode(),
    insights: makeNode(),
    experiments: makeNode(),
  };
  const {ctx, cleanup} = await createEsmContext({
    localStorage: {
      getItem: key => saved.get(key) ?? null,
      setItem: (key, value) => saved.set(key, value),
    },
    window: {},
    document: {
      body: {dataset: {}},
      getElementById: id => ({
        tailDiscoveryPanel: panels.tail,
        browserProfilePanel: panels.profiles,
        airchinaExperimentPanel: panels.experiments,
      }[id] || null),
      querySelector: sel => ({
        '.route-grid': panels.routes,
        '.log-workspace': panels.insights,
      }[sel] || null),
      querySelectorAll: () => [],
    },
  }, ['app/store.js', 'app/workspace.js']);
  try {
    vm.runInContext('setWorkspaceTab("tail")', ctx);
    assert.equal(saved.get('activeWorkspaceTab'), 'tail');
  } finally {
    cleanup();
  }
  const reloaded = await storeContext('tail');
  assert.equal(vm.runInContext('workspaceState.activeTab', reloaded), 'tail');
});

test('renderPriceHistorySparkline renders SVG trend line, ignores null targetPrice/prices and escapes labels', async () => {
  const {ctx} = await createEsmContext({
    localStorage: {getItem: () => null},
    window: {},
  }, ['app/store.js', 'app/common.js', 'app/dashboard.js']);
  const html = vm.runInContext(`renderPriceHistorySparkline([
    {observed_at: '2099-01-01T00:00:00Z', price: 900, currency: 'CNY', flight_no: 'CA1501'},
    {observed_at: '2099-01-02T00:00:00Z', price: 780, currency: 'CNY', flight_no: '<img src=x>'}
  ], 800)`, ctx);
  assert.ok(html.includes('<svg'));
  assert.ok(html.includes('history-chart-line'));
  assert.ok(html.includes('history-target-line'));
  assert.ok(!html.includes('<img src=x>'));

  const noTargetHtml = vm.runInContext(`renderPriceHistorySparkline([
    {observed_at: '2099-01-01T00:00:00Z', price: null, currency: 'CNY'},
    {observed_at: '2099-01-02T00:00:00Z', price: 800, currency: 'CNY'},
    {observed_at: '2099-01-03T00:00:00Z', price: 900, currency: 'CNY'}
  ], null)`, ctx);
  assert.ok(!noTargetHtml.includes('history-target-line'));
  assert.ok(noTargetHtml.includes('points="46,132 446,16"'));
  assert.ok(noTargetHtml.includes('history-y-label'));
});

test('syncRoundTripDateBounds does not auto-fill returnDate for one-way edits', async () => {
  const elements = {
    routeTypeSelect: {value: 'one_way'},
    departureDateInput: {value: '2099-06-10', min: '', max: ''},
    returnDateInput: {value: '', min: '', max: ''},
  };
  const {ctx} = await createEsmContext({
    localStorage: {getItem: () => null},
    window: {},
    document: {getElementById: id => elements[id] || null},
  }, ['app/route_form.js']);
  vm.runInContext('syncRoundTripDateBounds("departure")', ctx);
  assert.equal(elements.returnDateInput.value, '');

  elements.returnDateInput.value = '2099-06-09';
  vm.runInContext('syncRoundTripDateBounds("departure")', ctx);
  assert.equal(elements.returnDateInput.value, '2099-06-11');
});

test('renderTaskRow surfaces error reason, stale price and round-trip return date', async () => {
  const makeEl = () => ({className: '', innerHTML: '', setAttribute() {}});
  const documentStub = {createElement: makeEl};
  const {ctx} = await createEsmContext({
    localStorage: {getItem: () => null},
    window: {},
    document: documentStub,
  }, ['app/store.js', 'app/common.js', 'app/dashboard.js']);
  ctx.airportCodeDisplayText = code => String(code || '');

  const row = vm.runInContext(`renderTaskRow(${JSON.stringify({
    status: 'error',
    provider: 'ctrip',
    route_key: 'PEK|SHA|2099-06-01|2099-06-05|economy|any|1',
    route_type: 'one_way',
    origin: 'PEK',
    destination: 'SHA',
    departure_date: '2099-06-01',
    return_date: '2099-06-05',
    cabin: 'economy',
    transfer_policy: 'any',
    preferred_airlines: [],
    latest_price: null,
    stale_latest_price: 880,
    currency: 'CNY',
    last_error: 'query timed out <script>x</script>',
  })})`, ctx);
  assert.ok(row.innerHTML.includes('查询失败'));
  assert.ok(row.innerHTML.includes('2099-06-01 → 2099-06-05'));
  assert.ok(row.innerHTML.includes('往返'));
  assert.ok(row.innerHTML.includes('上次：¥880'));
  assert.ok(row.innerHTML.includes('query timed out'));
  assert.ok(!row.innerHTML.includes('<script>x</script>'));

  const mcRow = vm.runInContext(`renderTaskRow(${JSON.stringify({
    status: 'idle', provider: 'ctrip', route_key: 'PEK|SIN|2099-02-01|2099-02-05|economy|any|1',
    route_type: 'multi_city', origin: 'PEK', destination: 'SIN',
    departure_date: '2099-02-01', cabin: 'economy', transfer_policy: 'any', preferred_airlines: [],
    multi_city_segments: [
      {origin: 'PEK', destination: 'CTU', departure_date: '2099-02-01'},
      {origin: 'CTU', destination: 'SIN', departure_date: '2099-02-05'},
    ],
  })})`, ctx);
  assert.ok(mcRow.innerHTML.includes('2099-02-01 → 2099-02-05'));
  assert.ok(mcRow.innerHTML.includes('多程'));

  const detailRow = vm.runInContext(`renderTaskGroupDetailRow(${JSON.stringify({
    group_id: 'g1', provider: 'ctrip', group_label: '欧洲组合',
    tasks: [{
      status: 'idle', provider: 'ctrip', route_key: 'PEK|FCO|2099-05-01|2099-05-08|economy|any|1',
      route_type: 'one_way', origin: 'PEK', destination: 'FCO', departure_date: '2099-05-01',
      return_date: '2099-05-08', cabin: 'economy', transfer_policy: 'any', preferred_airlines: [],
    }],
  })})`, ctx);
  assert.ok(detailRow.innerHTML.includes('data-task-action="delete-route"'));

  const acRow = vm.runInContext(`renderTaskRow(${JSON.stringify({
    status: 'ok',
    provider: 'airchina',
    route_key: 'PEK|SHA|2099-06-01||economy|any|1',
    route_type: 'one_way',
    origin: 'PEK',
    destination: 'SHA',
    departure_date: '2099-06-01',
    cabin: 'economy',
    transfer_policy: 'any',
    preferred_airlines: [],
    latest_price: 720,
    currency: 'CNY',
    quote_terms: {price_basis: 'per_person', tax_included: false, priced_passengers: 1},
  })})`, ctx);
  assert.ok(acRow.innerHTML.includes('不含税起价'));
});

test('airport UI resolves Chinese cities to preferred airports and parses trailing codes', async () => {
  const {ctx} = await createEsmContext({
    localStorage: {getItem: () => null},
    window: {},
    document: {addEventListener() {}},
  }, ['app/store.js', 'airport_ui.js']);
  assert.equal(vm.runInContext('resolveAirportCode("北京")', ctx), 'PEK');
  assert.equal(vm.runInContext('resolveAirportCode("上海")', ctx), 'SHA');
  assert.equal(vm.runInContext('resolveAirportCode("首尔")', ctx), 'ICN');
  assert.equal(vm.runInContext('resolveAirportCode("北京 (PEK)")', ctx), 'PEK');
  const meta = vm.runInContext('resolveAirportEntry("北京 (PEK)").code', ctx);
  assert.equal(meta, 'PEK');
  assert.equal(vm.runInContext('resolveAirportEntry("首尔 (ICN)/釜山 (PUS)")', ctx), null);
  assert.equal(vm.runInContext('airportDisplayText(resolveAirportEntry("BJS"))', ctx), '北京 · 全部机场 (BJS)');
  assert.equal(vm.runInContext('airportDisplayText(resolveAirportEntry("成都"))', ctx), '成都 · 全部机场 (CTU)');
  assert.equal(vm.runInContext('airportInputDisplayText(resolveAirportEntry("成都"))', ctx), '成都全部 (CTU)');
  assert.equal(vm.runInContext('airportDisplayText(resolveAirportEntry("双流"))', ctx), '成都 双流 (CTU)');
  assert.equal(vm.runInContext('airportInputDisplayText(resolveAirportEntry("PEK"))', ctx), '北京 首都 (PEK)');
  assert.equal(vm.runInContext('airportShortLabel("PEK")', ctx), '北京 PEK');
  assert.equal(vm.runInContext('airportShortLabel("FCO")', ctx), '罗马 FCO');
  assert.equal(vm.runInContext('airportShortLabel("ZZZ")', ctx), 'ZZZ');
  assert.equal(vm.runInContext('airportInputDisplayText(resolveAirportEntry("成都 双流 (CTU)"))', ctx), '成都 双流 (CTU)', 'picking Shuangliu must not flip to city-all CTU');
  assert.equal(vm.runInContext('airportInputDisplayText(resolveAirportEntry("成都全部 (CTU)"))', ctx), '成都全部 (CTU)', 'picking city-all CTU must not flip to Shuangliu');
  assert.equal(vm.runInContext('airportInputDisplayText(resolveAirportEntry("上海全部 (SHA)"))', ctx), '上海全部 (SHA)', 'city-all SHA must not flip to Hongqiao');
  assert.equal(vm.runInContext('resolveAirportEntry("上海全部 (SHA)").airport', ctx), '上海城市');
  assert.equal(vm.runInContext('resolveAirportCode("xyz123")', ctx), '', 'invalid long codes must not pass through uppercased');
});

test('disabled platforms never produce a login guide even when previously awaiting login', async () => {
  const {ctx} = await createEsmContext({
    localStorage: {getItem: () => null},
    window: {},
    document: {getElementById: () => null, addEventListener() {}},
  }, ['app/store.js', 'app/browser_profiles.js']);
  const guide = vm.runInContext(`resolveLoginGuide({
    enabledProviders: ['feizhu'],
    awaitingProvider: 'ctrip',
    hints: [{provider: 'ctrip', needs_login: true, kind: 'missing', has_activity: true}],
    profiles: [],
  })`, ctx);
  assert.equal(guide, null);
  const alsoDisabledItem = vm.runInContext(`resolveLoginGuide({
    enabledProviders: ['ctrip'],
    profiles: [{provider: 'ctrip', login_state: 'disabled', chrome_enabled: false, chrome_profile: {}}],
    awaitingProvider: 'ctrip',
  })`, ctx);
  assert.equal(alsoDisabledItem, null);
});

test('login guide surfaces deployment switch, login wall, waiting state and post-login recovery', async () => {
  const {ctx} = await createEsmContext({
    localStorage: {getItem: () => null},
    window: {},
    document: {getElementById: () => null, addEventListener() {}},
  }, ['app/store.js', 'app/browser_profiles.js']);

  // Fresh install with no routes or history stays quiet.
  assert.equal(vm.runInContext(`resolveLoginGuide({
    hints: [{provider: 'ctrip', needs_login: true, kind: 'missing', has_activity: false}],
    profiles: [{provider: 'ctrip', chrome_enabled: true, login_state: 'missing', has_activity: false, chrome_profile: {selected_exists: false, selected_ok: false}}],
  })`, ctx), null);

  // Switching deployment with existing tasks/routes prompts a 3-step re-login guide.
  const switched = vm.runInContext(`resolveLoginGuide({
    hints: [{provider: 'ctrip', needs_login: true, kind: 'missing', has_activity: true}],
    profiles: [{provider: 'ctrip', chrome_enabled: true, login_state: 'missing', has_activity: true, chrome_profile: {selected_exists: false, selected_ok: false}}],
  })`, ctx);
  assert.equal(switched.mode, 'action');
  assert.equal(switched.kind, 'missing');
  assert.match(switched.title, /携程尚未登录/);

  // Profile exists on disk but Ctrip blocked the query with a login overlay.
  const blocked = vm.runInContext(`resolveLoginGuide({
    profiles: [{provider: 'ctrip', chrome_enabled: true, login_state: 'ready', has_activity: true, chrome_profile: {selected_exists: true, selected_ok: true}}],
    tasks: [{provider: 'ctrip', last_error: '携程要求登录后才能查看票价（Ctrip login overlay）'}],
  })`, ctx);
  assert.equal(blocked.kind, 'login_required');
  assert.match(vm.runInContext(`loginErrorActionHtml('Ctrip login overlay', 'ctrip')`, ctx), /data-login-provider="ctrip"/);

  // Waiting while Chrome window is open.
  const waiting = vm.runInContext(`resolveLoginGuide({
    profiles: [{provider: 'ctrip', chrome_enabled: true, login_state: 'locked', has_activity: true, chrome_profile: {locked: true, selected_exists: true, selected_ok: false}}],
  })`, ctx);
  assert.equal(waiting.mode, 'waiting');

  // After manual login completes, old login_required hint at the same timestamp is suppressed;
  // a newer login block re-triggers the guide.
  const resolved = vm.runInContext(`resolveLoginGuide({
    hints: [{provider: 'ctrip', needs_login: true, kind: 'login_required', blocked_at: '2026-12-13T01:00:00Z', has_activity: true}],
    profiles: [{provider: 'ctrip', chrome_enabled: true, login_state: 'login_required', login_blocked_at: '2026-12-13T01:00:00Z', has_activity: true, chrome_profile: {selected_exists: true, selected_ok: true}}],
    resolvedProvider: 'ctrip',
    resolvedBlockedAt: '2026-12-13T01:00:00Z',
  })`, ctx);
  assert.equal(resolved, null);

  const reblocked = vm.runInContext(`resolveLoginGuide({
    hints: [{provider: 'ctrip', needs_login: true, kind: 'login_required', blocked_at: '2026-12-13T02:00:00Z', has_activity: true}],
    profiles: [{provider: 'ctrip', chrome_enabled: true, login_state: 'login_required', login_blocked_at: '2026-12-13T02:00:00Z', has_activity: true, chrome_profile: {selected_exists: true, selected_ok: true}}],
    resolvedProvider: 'ctrip',
    resolvedBlockedAt: '2026-12-13T01:00:00Z',
  })`, ctx);
  assert.equal(reblocked.kind, 'login_required');
});

test('route form locks batch toggle while editing and submits distinct group payloads', async () => {
  const makeInput = (extra = {}) => ({
    value: '', checked: false, disabled: false, hidden: false, textContent: '', innerHTML: '',
    classList: {add() {}, remove() {}, toggle() {}},
    querySelectorAll: () => [],
    scrollIntoView() {},
    focus() {},
    closest() { return makeInput(); },
    ...extra,
  });
  const elements = {
    routeForm: makeInput({reset() {}}),
    routeFieldError: makeInput(),
    routeMoreOptions: makeInput({open: false}),
    multiCityBuilder: makeInput(),
    routeSavedNextSteps: makeInput({hidden: true}),
    segmentRows: makeInput({children: [], appendChild(child) { this.children.push(child); }}),
    segmentRowTemplate: {content: {firstElementChild: {cloneNode: () => makeInput({querySelector: () => makeInput(), querySelectorAll: () => []})}}},
    routeEditingBanner: makeInput(),
    previousRouteKey: makeInput(),
    previousGroupId: makeInput(),
    singleMemberGroupId: makeInput(),
    routeGroupEnabled: makeInput(),
    routeGroupLockHint: makeInput({hidden: true}),
    routeTypeSelect: makeInput({value: 'one_way'}),
    expansionModeSelect: makeInput({value: 'cartesian'}),
    routeGroupLabelInput: makeInput({value: '京沪组合'}),
    originInput: makeInput({value: 'PEK'}),
    destinationInput: makeInput({value: 'SHA'}),
    originOptionsInput: makeInput({value: 'PEK/PKX'}),
    destinationOptionsInput: makeInput({value: 'SHA'}),
    departureDateInput: makeInput({value: '2099-08-01'}),
    returnDateInput: makeInput(),
    cabinSelect: makeInput({value: 'economy', options: [{value: 'economy'}]}),
    transferPolicySelect: makeInput({value: 'any'}),
    passengersInput: makeInput({value: '1'}),
    targetPriceInput: makeInput(),
    targetCurrencyInput: makeInput({value: 'CNY'}),
    airlinesInput: makeInput(),
    saveRouteBtn: makeInput(),
  };
  const sent = [];
  const fetchStub = async (url, options = {}) => {
    if (url === '/api/routes') sent.push(JSON.parse(options.body));
    return {ok: true, json: async () => ({saved: true, route: {}}), text: async () => '{}'};
  };
  const {ctx} = await createEsmContext({
    localStorage: {getItem: () => null},
    window: {setTimeout: () => 0, clearTimeout() {}},
    fetch: fetchStub,
    document: {
      getElementById: id => elements[id] || null,
      querySelector: () => makeInput({querySelectorAll: () => []}),
      querySelectorAll: selector => selector === '.segment-row'
        ? elements.segmentRows.children
        : selector.includes(':checked')
          ? [{value: 'ctrip', checked: true, disabled: false}] : [],
      createElement: () => makeInput(),
    },
  }, ['app/store.js', 'app/common.js', 'app/dashboard.js', 'app/route_form.js']);
  ctx.parseCityList = value => String(value || '').split('/').filter(Boolean);
  ctx.normalizeCode = value => String(value || '').trim().toUpperCase();
  ctx.normalizeAirlines = () => [];
  ctx.fetchDashboard = async () => {};
  ctx.notifyComplete = () => {};

  const setBatchInputs = () => {
    elements.routeGroupLabelInput.value = '京沪组合';
    elements.originOptionsInput.value = 'PEK/PKX';
    elements.destinationOptionsInput.value = 'SHA';
    elements.departureDateInput.value = '2099-08-01';
  };

  vm.runInContext('syncRouteGroupToggleState()', ctx);
  assert.equal(elements.routeGroupEnabled.disabled, false);
  assert.equal(elements.routeGroupLockHint.hidden, true);

  elements.routeGroupEnabled.checked = true;
  await vm.runInContext('submitRouteForm({preventDefault() {}})', ctx);
  assert.equal(sent[0].route_batch, true);
  assert.equal(sent[0].previous_group_id, '');
  assert.deepEqual(Array.from(sent[0].origin_options), ['PEK', 'PKX']);
  assert.ok(!('dissolve_group' in sent[0]));

  elements.previousGroupId.value = 'grp-1';
  elements.routeGroupEnabled.checked = true;
  setBatchInputs();
  vm.runInContext('syncRouteGroupToggleState()', ctx);
  assert.equal(elements.routeGroupEnabled.disabled, true);
  assert.equal(elements.routeGroupEnabled.checked, true);
  assert.equal(elements.routeGroupLockHint.hidden, false);
  await vm.runInContext('submitRouteForm({preventDefault() {}})', ctx);
  assert.equal(sent[1].route_batch, true);
  assert.equal(sent[1].previous_group_id, 'grp-1');
  assert.equal(sent[1].group_id, 'grp-1');
  assert.ok(!('dissolve_group' in sent[1]));

  elements.routeTypeSelect.value = 'multi_city';
  elements.previousGroupId.value = 'grp-1';
  elements.routeGroupEnabled.checked = false;
  vm.runInContext('syncRouteGroupToggleState()', ctx);
  assert.equal(elements.routeGroupEnabled.checked, false);
  assert.equal(elements.routeTypeSelect.disabled, true);
  const segValues = [['PEK', 'CTU', '2099-08-01'], ['CTU', 'SIN', '2099-08-03']];
  const segInputs = segValues.map(([o, d, dt]) => ({
    '.segment-origin': makeInput({value: o}),
    '.segment-destination': makeInput({value: d}),
    '.segment-date': makeInput({value: dt}),
  }));
  elements.segmentRows.children = segInputs.map(map => makeInput({querySelector: sel => map[sel] || makeInput()}));
  await vm.runInContext('submitRouteForm({preventDefault() {}})', ctx);
  assert.equal(sent[2].route_batch, false);
  assert.equal(sent[2].previous_group_id, '');
  assert.equal(sent[2].group_id, null);
  assert.ok(!('origin_options' in sent[2]));
  assert.ok(!('destination_options' in sent[2]));
  elements.routeTypeSelect.value = 'one_way';

  elements.previousGroupId.value = '';
  elements.previousRouteKey.value = 'PEK|SHA|2099-08-01||economy|any|1';
  elements.singleMemberGroupId.value = 'grp-1';
  elements.routeGroupEnabled.checked = false;
  vm.runInContext('syncRouteGroupToggleState()', ctx);
  assert.equal(elements.routeGroupEnabled.disabled, true);
  assert.equal(elements.routeGroupEnabled.checked, false);
  await vm.runInContext('submitRouteForm({preventDefault() {}})', ctx);
  assert.equal(sent[3].route_batch, false);
  assert.equal(sent[3].previous_group_id, '');
  assert.equal(sent[3].group_id, 'grp-1');
  assert.ok(!('dissolve_group' in sent[3]));
});

test('segmented trip mode toggles return field, quick dates adjust return and swap exchanges airports', async () => {
  const makeInput = (extra = {}) => ({
    value: '', checked: false, disabled: false, hidden: false, required: false,
    dataset: {}, attrs: {},
    classList: {toggle() {}, add() {}, remove() {}},
    setAttribute(k, v) { this.attrs[k] = v; },
    dispatchEvent() {},
    ...extra,
  });
  const elements = {
    routeTypeSelect: makeInput({value: 'one_way'}),
    returnDateField: makeInput({hidden: true}),
    returnDateInput: makeInput({min: '', max: ''}),
    departureDateInput: makeInput({min: '', max: ''}),
    originInput: makeInput({value: 'PEK'}),
    destinationInput: makeInput({value: 'SHA'}),
    originOptionsInput: makeInput(),
    destinationOptionsInput: makeInput(),
    multiCityBuilder: makeInput({hidden: true}),
  };
  const modeBtns = ['one_way', 'round_trip', 'multi_city'].map(mode => makeInput({dataset: {tripMode: mode}}));
  const {ctx} = await createEsmContext({
    localStorage: {getItem: () => null},
    window: {},
    document: {
      getElementById: id => elements[id] || null,
      querySelectorAll: sel => sel === '[data-trip-mode]' ? modeBtns : [],
      querySelector: () => null,
    },
  }, ['app/store.js', 'app/route_form.js']);

  vm.runInContext('setTripMode("one_way")', ctx);
  assert.equal(elements.returnDateField.hidden, true);
  assert.equal(elements.returnDateInput.required, false);
  assert.equal(modeBtns[0].attrs['aria-pressed'], 'true');

  vm.runInContext('applyQuickDepartureDate(7)', ctx);
  assert.match(elements.departureDateInput.value, /^\d{4}-\d{2}-\d{2}$/);
  assert.equal(elements.returnDateInput.value, '');

  vm.runInContext('setTripMode("round_trip")', ctx);
  assert.equal(elements.returnDateField.hidden, false);
  assert.equal(elements.returnDateInput.required, true);
  assert.ok(elements.returnDateInput.value > elements.departureDateInput.value);

  vm.runInContext('swapRouteAirports()', ctx);
  assert.equal(elements.originInput.value, 'SHA');
  assert.equal(elements.destinationInput.value, 'PEK');

  elements.routeTypeSelect.disabled = false;
  vm.runInContext('setTripMode("one_way")', ctx);
  assert.equal(elements.returnDateInput.value, '');
  assert.equal(elements.returnDateField.hidden, true);
});

test('monitor metrics and task rows surface prominent price, inline sparkline and auto switch', async () => {
  const metricsEl = {hidden: true, innerHTML: ''};
  const {ctx} = await createEsmContext({
    localStorage: {getItem: () => null},
    window: {},
    document: {
      getElementById: id => id === 'monitorMetrics' ? metricsEl : null,
      createElement: () => ({className: '', innerHTML: '', classList: {add() {}}, setAttribute() {}}),
    },
  }, ['app/store.js', 'app/common.js', 'app/dashboard.js']);
  ctx.airportCodeDisplayText = code => String(code || '');

  const tasks = [
    {
      status: 'ok', provider: 'ctrip', route_key: 'PEK|SHA|2099-06-01||economy|any|1',
      route_type: 'one_way', origin: 'PEK', destination: 'SHA', departure_date: '2099-06-01',
      cabin: 'economy', transfer_policy: 'any', preferred_airlines: [],
      latest_price: 520, currency: 'CNY', latest_price_delta_direction: 'down', latest_price_delta_amount: -40,
      target_price: 600, target_price_hit: true, auto_query_enabled: true,
      quote_terms: { tax_included: true, price_basis: 'per_person', priced_passengers: 1 },
    },
    {
      status: 'ok', provider: 'ctrip', route_key: 'CAN|CTU|2099-06-03||economy|any|1',
      route_type: 'one_way', origin: 'CAN', destination: 'CTU', departure_date: '2099-06-03',
      cabin: 'economy', transfer_policy: 'any', preferred_airlines: [],
      latest_price: 780, currency: 'CNY', auto_query_enabled: false,
      quote_terms: { tax_included: true, price_basis: 'per_person', priced_passengers: 1 },
    },
  ];
  const ctripSparklineRaw = JSON.stringify({ quote_terms: { tax_included: true, price_basis: 'per_person', priced_passengers: 1 } });
  vm.runInContext(`dashboardState.data.snapshots = ${JSON.stringify([
    {provider: 'ctrip', route_key: tasks[0].route_key, price: 600, observed_at: '2026-12-10T00:00:00Z', departure_date: '2099-06-01', currency: 'CNY', raw_payload: ctripSparklineRaw},
    {provider: 'ctrip', route_key: tasks[0].route_key, price: 560, observed_at: '2026-12-11T00:00:00Z', departure_date: '2099-06-01', currency: 'CNY', raw_payload: ctripSparklineRaw},
    {provider: 'ctrip', route_key: tasks[0].route_key, price: 520, observed_at: '2026-12-12T00:00:00Z', departure_date: '2099-06-01', currency: 'CNY', raw_payload: ctripSparklineRaw},
  ])}`, ctx);

  vm.runInContext(`renderMonitorMetrics(${JSON.stringify(tasks)})`, ctx);
  assert.equal(metricsEl.hidden, false);
  assert.match(metricsEl.innerHTML, /监控航线/);
  assert.match(metricsEl.innerHTML, /¥520/);
  assert.match(metricsEl.innerHTML, /目标价达标/);

  const row = vm.runInContext(`renderTaskRow(${JSON.stringify(tasks[0])})`, ctx);
  assert.match(row.innerHTML, /task-price-amount/);
  assert.match(row.innerHTML, /task-sparkline down/);
  assert.match(row.innerHTML, /role="switch" aria-checked="true"/);
  assert.match(row.innerHTML, /data-task-action="toggle-auto"/);
});

test('settings page masks configured endpoints, preserves secrets on save and never echoes passwords', async () => {
  const elements = {
    notifyEnabledInput: {checked: false},
    notifyBarkInput: {value: '', placeholder: ''},
    notifyWebhookInput: {value: '', placeholder: ''},
    notifyBarkStatus: {innerHTML: ''},
    notifyWebhookStatus: {innerHTML: ''},
    notifyMacosInput: {checked: false, disabled: false},
    notifyTargetHitInput: {checked: true},
    notifyPriceDropInput: {checked: true},
    notifyMinDropInput: {value: '50'},
    clear_bark_endpoint: {checked: true},
    masterKeyBadge: {className: '', textContent: ''},
    masterKeyBlock: {innerHTML: ''},
    credentialList: {innerHTML: ''},
    platformToggleList: {innerHTML: ''},
    schedulerBadge: {className: '', textContent: ''},
    autostartSwitch: {
      disabled: false,
      attrs: {},
      classList: {toggle() {}},
      setAttribute(k, v) { this.attrs[k] = v; },
    },
    autostartHint: {textContent: ''},
    runtimeInfoList: {innerHTML: ''},
  };
  const {ctx} = await createEsmContext({
    localStorage: {getItem: () => null},
    window: {},
    document: {
      getElementById: id => elements[id] || null,
      querySelectorAll: () => [],
      activeElement: null,
    },
  }, ['app/settings.js']);

  ctx.renderSettings({
    master_key: {configured: true, can_decrypt_credentials: true},
    notifications: {
      enabled: true, bark_configured: true, bark_masked: 'https://api.day.app/••••',
      webhook_configured: false, webhook_masked: '', macos_notify: true, macos_supported: true,
      notify_target_hit: true, notify_price_drop: true, min_drop_amount: 80,
    },
    credentials: [
      {provider: 'ctrip', label: '携程', configured: true, username_masked: '138****8000', source: 'encrypted', kind: 'password'},
      {provider: 'airchina', label: '国航', configured: false, username_masked: '', source: null, kind: 'password'},
      {
        provider: 'feizhu', label: '飞猪 (FlyAI)', configured: true, kind: 'api_key',
        key_masked: 'fz_l****abcd', sign_secret_configured: false, source: 'encrypted',
        cli_installed: true, cli_command: '/tools/flyai/bin/flyai', cli_path: '',
      },
    ],
    platforms: [
      {name: 'ctrip', label: '携程', enabled: true, has_handler: true},
      {name: 'airchina', label: '国航官网', enabled: false, has_handler: true},
    ],
    runtime: {scheduler_running: true, timezone: 'Asia/Shanghai', config_path: '/tmp/config.json', database_path: '/tmp/db.sqlite'},
    autostart: {supported: true, installed: false, running: false},
  });

  assert.match(elements.notifyBarkStatus.innerHTML, /••••/);
  assert.match(elements.credentialList.innerHTML, /138\*\*\*\*8000/);
  assert.doesNotMatch(elements.credentialList.innerHTML, /13800138000/);
  assert.match(elements.credentialList.innerHTML, /fz_l\*\*\*\*abcd/);
  assert.match(elements.credentialList.innerHTML, /CLI 已就绪/);
  assert.match(elements.credentialList.innerHTML, /\/tools\/flyai\/bin\/flyai/);
  assert.match(elements.credentialList.innerHTML, /data-credential-action="edit" data-provider="feizhu"/);
  assert.match(elements.platformToggleList.innerHTML, /data-platform-name="airchina"[^>]*aria-checked="false"|aria-checked="false"[^>]*data-platform-name="airchina"/);
  assert.doesNotMatch(elements.credentialList.innerHTML, /data-provider="airchina"/);
  assert.equal(elements.notifyBarkInput.value, '');

  const payload = vm.runInContext('buildNotificationPayload()', ctx);
  assert.equal(payload.enabled, true);
  assert.equal(payload.bark_url, '');
  assert.equal(payload.clear_bark, true);
  assert.equal(payload.min_drop_amount, 80);
  assert.equal(payload.macos_notify, true);
});


test('airport entry resolves spaced names and airport aliases without flipping to city-all', async () => {
  const {ctx} = await createEsmContext({
    localStorage: {getItem: () => null}, window: {}, document: {addEventListener() {}},
  }, ['app/store.js', 'airport_ui.js']);
  const airportOf = (value) => vm.runInContext(`(resolveAirportEntry(${JSON.stringify(value)}) || {}).airport || ''`, ctx);
  assert.equal(airportOf('双流 (CTU)'), '双流国际机场');
  assert.equal(airportOf('双流机场 (CTU)'), '双流国际机场');
  assert.equal(airportOf('成都双流国际机场 (CTU)'), '双流国际机场');
  assert.equal(airportOf('虹桥机场 (SHA)'), '虹桥国际机场');
  assert.equal(airportOf('成都全部 (CTU)'), '成都城市');
  assert.equal(airportOf('上海全部 (SHA)'), '上海城市');
  assert.equal(vm.runInContext('resolveAirportEntry("成都xyz (CTU)")', ctx), null);
  assert.equal(vm.runInContext('resolveAirportCode("成都xyz (CTU)")', ctx), '');
  assert.equal(vm.runInContext('resolveAirportEntry("上海 虹桥")?.airport', ctx), '虹桥国际机场');
  const labelMatches = vm.runInContext('matchAirportSuggestions("成都 双流 (CTU)")', ctx);
  assert.equal(labelMatches[0]?.code, 'CTU');
  assert.equal(labelMatches[0]?.airport, '双流国际机场');
  assert.equal(vm.runInContext('matchAirportSuggestions("桂林")[0]?.code', ctx), 'KWL');
  assert.equal(vm.runInContext('resolveAirportCode("KWL")', ctx), 'KWL');
});

test('error-only log filter handles compound summary and benign lines precisely', async () => {
  const {ctx} = await createEsmContext({
    localStorage: {getItem: () => null}, window: {}, document: {addEventListener() {}},
  }, ['app/store.js', 'app/common.js', 'app/dashboard.js']);
  const check = (line) => vm.runInContext(`isAnomalousLogLine(${JSON.stringify(line)})`, ctx);
  assert.equal(check('INFO 本轮查询汇总 saved=3 failed=0'), false);
  assert.equal(check('INFO 本轮统计 errors=0'), false);
  assert.equal(check('INFO 查询已恢复正常，无错误'), false);
  assert.equal(check('INFO 暂停已解除'), false);
  assert.equal(check('INFO 未失效'), false);
  assert.equal(check('INFO 验证通过'), false);
  assert.equal(check('ERROR 重试失败，随后暂停已解除'), true);
  assert.equal(check('任务完成（errors=0 failed=0）但有一条 warning 记录'), true);
  assert.equal(check('ERROR 携程查询超时'), true);
});


test('notifyComplete positions toast below visible workspace tabs without overlapping them', async () => {
  const props = {};
  const toast = {
    id: 'completionToast', hidden: true, title: '', textContent: '', className: '',
    style: {setProperty: (k, v, p) => { props[k] = {v, p}; }},
    setAttribute() {}, classList: {toggle() {}}, addEventListener() {},
  };
  const tabs = {getBoundingClientRect: () => ({top: 65, bottom: 134, height: 69})};
  const documentStub = {
    getElementById: (id) => id === 'completionToast' ? toast : (id === 'workspaceTabs' ? tabs : null),
    createElement: () => toast,
    body: {appendChild() {}},
    addEventListener() {},
  };
  const {ctx} = await createEsmContext({
    document: documentStub,
    window: {innerWidth: 1440, innerHeight: 960, clearTimeout, setTimeout, addEventListener() {}},
    localStorage: {getItem: () => null},
  }, ['app/store.js', 'app/common.js']);
  toast.hidden = false;
  vm.runInContext('notifyComplete("提示消息", {durationMs: 5000})', ctx);
  assert.equal(toast.hidden, false);
  assert.equal(props.top.v, '142px', 'toast sits 8px below nav bottom at scrollY=0 (134+8=142)');
  assert.equal(props.top.p, 'important');
});
