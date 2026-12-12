const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const apiSource = fs.readFileSync(path.join(__dirname, '../static/app/api.js'), 'utf8');
const storeSource = fs.readFileSync(path.join(__dirname, '../static/app/store.js'), 'utf8');

function storeContext(savedTab = null) {
  return vm.createContext({
    localStorage: {getItem: key => key === 'activeWorkspaceTab' ? savedTab : null},
    window: {tailCandidateNames: {}},
  });
}

test('store provides independent initial dashboard and browser profile state', () => {
  const ctx = storeContext();
  vm.runInContext(storeSource, ctx);
  assert.equal(vm.runInContext('dashboardState.activeTaskView', ctx), 'all');
  assert.equal(vm.runInContext('dashboardState.data.tasks.length', ctx), 0);
  assert.equal(vm.runInContext('browserProfileState.data.providers.length', ctx), 0);
  assert.equal(vm.runInContext('dashboardState.pollInFlight', ctx), false);
});

test('workspace state restores the saved tab and falls back to routes', () => {
  const restored = storeContext('tail');
  vm.runInContext(storeSource, restored);
  assert.equal(vm.runInContext('workspaceState.activeTab', restored), 'tail');
  const initial = storeContext();
  vm.runInContext(storeSource, initial);
  assert.equal(vm.runInContext('workspaceState.activeTab', initial), 'routes');
});

test('fetchApi passes ordinary requests through unchanged', async () => {
  let call;
  const response = {ok: true};
  const ctx = vm.createContext({
    fetch: async (...args) => { call = args; return response; },
  });
  vm.runInContext(apiSource, ctx);
  const result = await vm.runInContext('fetchApi("/api/test", {method:"POST"})', ctx);
  assert.equal(result, response);
  assert.equal(call[0], '/api/test');
  assert.equal(call[1].method, 'POST');
  assert.deepEqual(Object.keys(call[1]), ['method']);
});

test('fetchApi applies a timeout signal without leaking timeoutMs and clears the timer', async () => {
  let call, timerCallback, cleared = false;
  const ctx = vm.createContext({
    AbortController,
    fetch: async (...args) => { call = args; return {ok: true}; },
    setTimeout: callback => { timerCallback = callback; return 'timer'; },
    clearTimeout: timer => { cleared = timer === 'timer'; },
  });
  vm.runInContext(apiSource, ctx);
  await vm.runInContext('fetchApi("/api/test", {method:"POST", timeoutMs:1500})', ctx);
  assert.equal(call[1].method, 'POST');
  assert.equal(Object.hasOwn(call[1], 'timeoutMs'), false);
  assert.ok(call[1].signal instanceof AbortSignal);
  assert.equal(typeof timerCallback, 'function');
  assert.equal(cleared, true);
});

test('responseErrorMessage preserves JSON detail, error and plain text fallbacks', async () => {
  const ctx = vm.createContext({});
  vm.runInContext(apiSource, ctx);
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

test('tail state exposes independent form, job, results and connection groups', () => {
  const ctx = storeContext();
  vm.runInContext(storeSource, ctx);
  assert.equal(vm.runInContext('tailState.form.safeBatchSize', ctx), 3);
  assert.equal(vm.runInContext('tailState.job.activeId', ctx), '');
  assert.equal(vm.runInContext('tailState.results.view', ctx), 'current');
  assert.equal(vm.runInContext('tailState.connection.unknown', ctx), false);
  assert.equal(vm.runInContext('tailState.form !== tailState.job && tailState.job !== tailState.results', ctx), true);
});

test('tail candidate names retain their window compatibility mirror', () => {
  const ctx = vm.createContext({
    localStorage: {getItem: () => null},
    window: {tailCandidateNames: {CA: '中国国航'}},
  });
  vm.runInContext(storeSource, ctx);
  assert.equal(vm.runInContext('tailState.form.candidateNames.CA', ctx), '中国国航');
  assert.equal(vm.runInContext('tailState.form.candidateNames === window.tailCandidateNames', ctx), true);
});

test('fetchApi relies on the HttpOnly session cookie and never reads URL or web storage tokens', async () => {
  let call;
  const ctx = vm.createContext({
    window: {
      get location() { throw new Error('location token access is forbidden'); },
      get sessionStorage() { throw new Error('session token access is forbidden'); },
    },
    fetch: async (...args) => { call = args; return {ok: true}; },
  });
  vm.runInContext(apiSource, ctx);
  await vm.runInContext('fetchApi("/api/dashboard")', ctx);
  assert.equal(call[0], '/api/dashboard');
  assert.deepEqual(Object.keys(call[1]), []);
});

test('dashboard render functions escape untrusted route and snapshot text', () => {
  const commonSource = fs.readFileSync(path.join(__dirname, '../static/app/common.js'), 'utf8');
  const dashboardSource = fs.readFileSync(path.join(__dirname, '../static/app/dashboard.js'), 'utf8');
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
  const ctx = vm.createContext({
    window: {},
    Intl,
    Date,
    JSON,
    Number,
    String,
    Boolean,
    Array,
    Set,
    Map,
    document: {
      getElementById: id => elementsById[id] || null,
      createElement: tag => makeElement(tag),
    },
    dashboardState: {routeRenderSignature: '', activeTaskView: 'all', data: {tasks: []}},
    airportCodeDisplayText: code => String(code || ''),
  });
  vm.runInContext(commonSource, ctx);
  vm.runInContext(dashboardSource, ctx);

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

test('dashboard task groups never compare different currencies or quote terms', () => {
  const commonSource = fs.readFileSync(path.join(__dirname, '../static/app/common.js'), 'utf8');
  const dashboardSource = fs.readFileSync(path.join(__dirname, '../static/app/dashboard.js'), 'utf8');
  const ctx = vm.createContext({
    window: {},
    Intl,
    Date,
    JSON,
    Number,
    String,
    Boolean,
    Array,
    Set,
    Map,
  });
  vm.runInContext(commonSource, ctx);
  vm.runInContext(dashboardSource, ctx);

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

test('workspace tab persistence writes and reads the same localStorage key with ARIA tabs', () => {
  const workspaceSource = fs.readFileSync(path.join(__dirname, '../static/app/workspace.js'), 'utf8');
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
  const ctx = vm.createContext({
    localStorage: {
      getItem: key => saved.get(key) ?? null,
      setItem: (key, value) => saved.set(key, value),
    },
    window: {tailCandidateNames: {}},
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
  });
  vm.runInContext(storeSource, ctx);
  vm.runInContext(workspaceSource, ctx);
  vm.runInContext('setWorkspaceTab("tail")', ctx);
  assert.equal(saved.get('activeWorkspaceTab'), 'tail');
  // Re-initialize store against the same storage to verify round-trip restore.
  const reloaded = vm.createContext({
    localStorage: {getItem: key => saved.get(key) ?? null},
    window: {tailCandidateNames: {}},
  });
  vm.runInContext(storeSource, reloaded);
  assert.equal(vm.runInContext('workspaceState.activeTab', reloaded), 'tail');
});

test('renderPriceHistorySparkline renders SVG trend line, ignores null targetPrice/prices and escapes labels', () => {
  const commonSource = fs.readFileSync(path.join(__dirname, '../static/app/common.js'), 'utf8');
  const dashboardSource = fs.readFileSync(path.join(__dirname, '../static/app/dashboard.js'), 'utf8');
  const ctx = vm.createContext({window: {}, Intl, Date, JSON, Number, String, Boolean, Array, Set, Map});
  vm.runInContext(commonSource, ctx);
  vm.runInContext(dashboardSource, ctx);
  const html = vm.runInContext(`renderPriceHistorySparkline([
    {observed_at: '2099-01-01T00:00:00Z', price: 900, currency: 'CNY', flight_no: 'CA1501'},
    {observed_at: '2099-01-02T00:00:00Z', price: 780, currency: 'CNY', flight_no: '<img src=x>'}
  ], 800)`, ctx);
  assert.ok(html.includes('<svg'));
  assert.ok(html.includes('history-chart-line'));
  assert.ok(html.includes('history-target-line'));
  assert.ok(!html.includes('<img src=x>'));

  // Without targetPrice, y-axis must scale to [800, 900], NOT down to 0.
  const noTargetHtml = vm.runInContext(`renderPriceHistorySparkline([
    {observed_at: '2099-01-01T00:00:00Z', price: null, currency: 'CNY'},
    {observed_at: '2099-01-02T00:00:00Z', price: 800, currency: 'CNY'},
    {observed_at: '2099-01-03T00:00:00Z', price: 900, currency: 'CNY'}
  ], null)`, ctx);
  assert.ok(!noTargetHtml.includes('history-target-line'));
  // Lowest price (800) maps to bottom of plot area (padY + innerH = 132), highest (900) to top (16).
  assert.ok(noTargetHtml.includes('points="46,132 446,16"'));
  assert.ok(noTargetHtml.includes('history-y-label'));
});

test('syncRoundTripDateBounds does not auto-fill returnDate for one-way edits', () => {
  const routeFormSource = fs.readFileSync(path.join(__dirname, '../static/app/route_form.js'), 'utf8');
  const elements = {
    routeTypeSelect: {value: 'one_way'},
    departureDateInput: {value: '2099-06-10', min: '', max: ''},
    returnDateInput: {value: '', min: '', max: ''},
  };
  const ctx = vm.createContext({
    Date,
    Number,
    String,
    Boolean,
    document: {getElementById: id => elements[id] || null},
  });
  vm.runInContext(routeFormSource, ctx);
  vm.runInContext('syncRoundTripDateBounds("departure")', ctx);
  assert.equal(elements.returnDateInput.value, '');

  // When returnDate IS set and earlier than departure + 1, it is pushed forward.
  elements.returnDateInput.value = '2099-06-09';
  vm.runInContext('syncRoundTripDateBounds("departure")', ctx);
  assert.equal(elements.returnDateInput.value, '2099-06-11');
});

test('renderTaskRow surfaces error reason, stale price and round-trip return date', () => {
  const commonSource = fs.readFileSync(path.join(__dirname, '../static/app/common.js'), 'utf8');
  const dashboardSource = fs.readFileSync(path.join(__dirname, '../static/app/dashboard.js'), 'utf8');
  const ctx = vm.createContext({
    window: {}, Intl, Date, JSON, Number, String, Boolean, Array, Set, Map,
    document: {createElement: () => ({className: '', innerHTML: '', setAttribute() {}})},
    airportCodeDisplayText: code => String(code || ''),
  });
  vm.runInContext(commonSource, ctx);
  vm.runInContext(dashboardSource, ctx);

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

  ctx.document.createElement = () => ({className: '', innerHTML: '', setAttribute() {}});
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

test('airport UI resolves Chinese cities to preferred airports and parses trailing codes', () => {
  const airportSource = fs.readFileSync(path.join(__dirname, '../static/airport_ui.js'), 'utf8');
  const ctx = vm.createContext({
    window: {
      AIRPORT_SUGGESTIONS: [
        {code: 'BJS', city: '北京', airport: '北京城市', aliases: []},
        {code: 'PEK', city: '北京', airport: '首都国际机场', aliases: []},
        {code: 'PKX', city: '北京', airport: '大兴国际机场', aliases: []},
        {code: 'PVG', city: '上海', airport: '浦东国际机场', aliases: []},
        {code: 'SHA', city: '上海', airport: '虹桥国际机场', aliases: []},
        {code: 'GMP', city: '首尔', airport: '金浦国际机场', aliases: []},
        {code: 'ICN', city: '首尔', airport: '仁川国际机场', aliases: []},
      ],
      tailCandidateNames: {},
    },
    document: {addEventListener() {}},
  });
  vm.runInContext(airportSource, ctx);
  assert.equal(vm.runInContext('resolveAirportCode("北京")', ctx), 'PEK');
  assert.equal(vm.runInContext('resolveAirportCode("上海")', ctx), 'SHA');
  assert.equal(vm.runInContext('resolveAirportCode("首尔")', ctx), 'ICN');
  assert.equal(vm.runInContext('resolveAirportCode("北京 (PEK)")', ctx), 'PEK');
  const meta = vm.runInContext('resolveAirportEntry("北京 (PEK)").code', ctx);
  assert.equal(meta, 'PEK');
  assert.equal(vm.runInContext('resolveAirportEntry("首尔 (ICN)/釜山 (PUS)")', ctx), null);
  assert.equal(vm.runInContext('airportDisplayText(resolveAirportEntry("BJS"))', ctx), '北京 · 全部机场 (BJS)');
  assert.equal(vm.runInContext('airportInputDisplayText(resolveAirportEntry("PEK"))', ctx), '北京 首都 (PEK)');
  assert.equal(vm.runInContext('airportShortLabel("PEK")', ctx), '北京 PEK');
  assert.equal(vm.runInContext('airportShortLabel("FCO")', ctx), 'FCO');
});

test('route form locks batch toggle while editing and submits distinct group payloads', async () => {
  const routeFormSource = fs.readFileSync(path.join(__dirname, '../static/app/route_form.js'), 'utf8');
  const elements = {
    previousRouteKey: {value: ''},
    previousGroupId: {value: ''},
    singleMemberGroupId: {value: ''},
    routeGroupEnabled: {checked: false, disabled: false},
    routeGroupLockHint: {hidden: true, textContent: ''},
    routeTypeSelect: {value: 'one_way'},
    expansionModeSelect: {value: 'cartesian'},
    routeGroupLabelInput: {value: '京沪组合'},
    originInput: {value: 'PEK'},
    destinationInput: {value: 'SHA'},
    originOptionsInput: {value: 'PEK/PKX'},
    destinationOptionsInput: {value: 'SHA'},
    departureDateInput: {value: '2099-08-01'},
    returnDateInput: {value: ''},
    cabinSelect: {value: 'economy'},
    transferPolicySelect: {value: 'any'},
    passengersInput: {value: '1'},
    targetPriceInput: {value: ''},
    targetCurrencyInput: {value: 'CNY'},
    airlinesInput: {value: ''},
    saveRouteBtn: {disabled: false},
  };
  const sent = [];
  const ctx = vm.createContext({
    Date, Number, String, Boolean, Array, JSON, console,
    document: {
      getElementById: id => elements[id] || null,
      querySelectorAll: selector => selector.includes('#providerCheckboxes')
        ? [{value: 'ctrip', checked: true, disabled: false}] : [],
    },
    parseCityList: value => String(value || '').split('/').filter(Boolean),
    normalizeCode: value => String(value || '').trim().toUpperCase(),
    normalizeAirlines: () => [],
    markFieldError() {},
    fetchApi: async (url, options) => {
      sent.push(JSON.parse(options.body));
      return {ok: true};
    },
    fetchDashboard: async () => {},
    notifyComplete() {},
    showSavedRouteNextSteps() {},
  });
  vm.runInContext(routeFormSource, ctx);
  ctx.validateRouteFormFields = () => true;
  ctx.collectSegmentRows = () => [];
  ctx.resetRouteForm = () => {};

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
  vm.runInContext('syncRouteGroupToggleState()', ctx);
  assert.equal(elements.routeGroupEnabled.checked, false);
  assert.equal(elements.routeTypeSelect.disabled, true);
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
  vm.runInContext('syncRouteGroupToggleState()', ctx);
  assert.equal(elements.routeGroupEnabled.disabled, true);
  assert.equal(elements.routeGroupEnabled.checked, false);
  await vm.runInContext('submitRouteForm({preventDefault() {}})', ctx);
  assert.equal(sent[3].route_batch, false);
  assert.equal(sent[3].previous_group_id, '');
  assert.equal(sent[3].group_id, 'grp-1');
  assert.ok(!('dissolve_group' in sent[3]));
});





