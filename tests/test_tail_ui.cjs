const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { createEsmContext, staticDir } = require('./esm_ui_harness.cjs');

const source = [
  'app/api.js', 'app/store.js', 'app/common.js', 'app/route_form.js', 'app/dashboard.js',
  'app/browser_profiles.js', 'app/tail_form.js', 'app/tail_jobs.js', 'app/tail_results.js',
  'app/workspace.js',
].map(file => fs.readFileSync(path.join(staticDir, file), 'utf8')).join('\n');

const tailStateFields = {
  tailSafeBatchSize: ['form', 'safeBatchSize'],
  tailDefaultProfiles: ['form', 'defaultProfiles'],
  tailCandidateProfileOverride: ['form', 'candidateProfileOverride'],
  tailCandidatesManual: ['form', 'candidatesManual'],
  tailSavedCandidates: ['form', 'savedCandidates'],
  tailCandidatesLoaded: ['form', 'candidatesLoaded'],
  tailFormTouched: ['form', 'touched'],
  tailCandidateNames: ['form', 'candidateNames'],
  activeTailJobId: ['job', 'activeId'],
  activeTailJobTimer: ['job', 'activeTimer'],
  tailDiscoveryJobs: ['job', 'items'],
  tailHistoryJobs: ['job', 'historyItems'],
  tailSelectedJobId: ['job', 'selectedId'],
  tailSelectedJob: ['job', 'selected'],
  tailPollFailures: ['job', 'pollFailures'],
  tailDiscoveryResults: ['results', 'items'],
  tailResultView: ['results', 'view'],
  tailResultRequest: ['results', 'request'],
  tailResultOffset: ['results', 'offset'],
  tailHasMore: ['results', 'hasMore'],
  tailResultsLoaded: ['results', 'loaded'],
  tailDisclosureState: ['results', 'disclosureState'],
  tailConnectionUnknown: ['connection', 'unknown'],
  tailSubmitting: ['connection', 'submitting'],
};

function assignTailState(ctx, values) {
  const state = ctx.tailState;
  for (const [key, value] of Object.entries(values)) {
    const target = tailStateFields[key];
    if (target) state[target[0]][target[1]] = value;
    else ctx[key] = value;
  }
}

async function ui() {
  const elements = {
    tailLatestOnlyInput: {checked:true}, tailSortSelect:{value:'price'}, tailTrustInput:{value:'all'},
    tailDateFilter:{value:''}, tailMaxPriceInput:{value:''}, tailResults:{innerHTML:''},
    tailSearchScopeInput:{value:'open'},tailProviderSelect:{value:'feizhu'},tailModeInput:{value:'explore'},
    tailOpenScopeNotice:{hidden:true},
    tailHybridScopeNotice:{hidden:true},
    tailScheduleIntervalInput:{value:'2'},tailScheduleTimeInput:{value:'09:00'},
    tailScheduleSummary:{textContent:''},tailScheduleList:{innerHTML:''},
    tailHistoryPanel:{innerHTML:'',hidden:false},
    candidates:{hidden:false},
    tailRunBtn:{disabled:false,classList:{toggle(){}},textContent:''},
    tailQueryFields:{disabled:false},
    tailSummary:{textContent:'',innerHTML:''},
    tailResultCount:{textContent:''},
    tailOriginInput:{value:''},
    tailTransferInput:{value:''},
    tailDateInput:{value:''},
    tailCabinSelect:{value:'economy'},
    tailPassengersInput:{value:'1'},
    tailFilterScopeInput:{value:'first_leg'},
    tailLoadMoreBtn:{hidden:false,disabled:false},
    tailPageNote:{textContent:''},
  };
  const documentStub = {
    getElementById: id => elements[id],
    querySelector: () => elements.candidates,
    querySelectorAll: () => [],
    createElement: () => ({innerHTML: '', textContent: '', className: '', setAttribute() {}, appendChild() {}, addEventListener() {}, classList: {toggle() {}}}),
    body: {appendChild() {}},
    addEventListener() {},
  };
  const windowStub = {innerHeight: 900, scrollBy() {}, addEventListener() {}, setTimeout, clearTimeout};
  const localStorageStub = {getItem: () => null, setItem() {}};
  const fetchStub = async () => ({ok: true, status: 200, json: async () => ({}), text: async () => '{}'});
  const harness = await createEsmContext({
    window: windowStub,
    localStorage: localStorageStub,
    document: documentStub,
    fetch: fetchStub,
  });
  const {ctx} = harness;
  ctx.tailState = harness.namespace.tailState;
  harness.namespace.AIRPORT_SUGGESTIONS.length = 0;
  globalThis.setTimeout = (...args) => ctx.setTimeout(...args);
  globalThis.clearTimeout = (...args) => ctx.clearTimeout(...args);
  globalThis.fetch = (...args) => ctx.fetch(...args);
  // Keep concise formatting test doubles where assertions expect raw codes/labels.
  ctx.airportCodeDisplayText = x => x || '';
  ctx.airportShortLabel = x => x || '';
  ctx.airportFullDisplayText = x => x || '';
  ctx.airportInputDisplayText = x => x || '';
  ctx.providerLabel = x => x;
  ctx.cabinLabel = x => x || '';
  ctx.formatQueryDate = x => x;
  ctx.formatQueryTime = x => x;
  ctx.tailResultConfidence = () => ({level: 'medium', label: '需复核'});
  ctx.tailResultConfidenceScore = () => 50;
  ctx.cleanVisibleText = () => {};
  ctx.updateWorkspaceTabs = () => {};
  ctx.updateTailBusyControls = () => {};
  assignTailState(ctx, {tailResultView: 'history', tailResultsLoaded: true, tailSelectedJobId: 'job'});
  return {ctx, elements, harness, documentStub};
}

function quote(extra={}) {
  return {id:1,itinerary_key:'one',first_leg_key:'CA1001',origin:'BJS',transfer:'SHA',destination:'CAN',
    provider:'feizhu',currency:'CNY',cabin:'economy',passengers:1,price:700,departure_date:'2027-06-20',
    observed_at:'2026-10-27T00:00:00Z',expires_at:new Date(Date.now()+60000).toISOString(),
    validation:{status:'valid'},flight_details:[{origin:'BJS',destination:'SHA',flight_no:'CA1001',departure_time:'09:00',arrival_time:'11:00'}],
    ...extra};
}
test('latest identity is chosen before price filtering; stale cheap quote cannot reappear',async()=>{
  const {ctx,elements}=await ui(); elements.tailMaxPriceInput.value='800';
  assert.equal(ctx.prepareTailResults([quote({price:600}),quote({id:2,price:900,observed_at:'2026-10-27T01:00:00Z'})]).length,0);
});
test('swapTailAirports exchanges origin and destination, suppresses popups and marks draft touched', async () => {
  const {ctx, elements} = await ui();
  let saved = null;
  const savedStore = new Map();
  const box = {hidden: false, innerHTML: '<button>suggestion</button>'};
  const shell = {classList: {add() {}}, querySelector: () => box};
  Object.assign(elements.tailOriginInput, {value: 'PEK', disabled: false, dataset: {}, closest: () => shell});
  Object.assign(elements.tailTransferInput, {value: 'SHA', disabled: false, dataset: {}, closest: () => shell});
  elements.tailSwapBtn = {classList: {remove() {}, add() {}}, offsetWidth: 32};
  ctx.tailState.form.touched = false;
  ctx.swapTailAirports();
  assert.equal(elements.tailOriginInput.value, 'SHA');
  assert.equal(elements.tailTransferInput.value, 'PEK');
  assert.equal(elements.tailOriginInput.dataset.suggestionSuppressed, 'true');
  assert.equal(box.hidden, true);
  assert.equal(box.innerHTML, '');
  assert.equal(ctx.tailState.form.touched, true);

  elements.tailOriginInput.disabled = true;
  elements.tailOriginInput.value = 'CAN';
  ctx.swapTailAirports();
  assert.equal(elements.tailOriginInput.value, 'CAN');
  assert.equal(elements.tailTransferInput.value, 'PEK');
});

test('tail quick dates resolve tomorrow and upcoming Friday and update the date input', async () => {
  const {ctx, elements} = await ui();
  const saturday = new Date(2027, 5, 19);
  assert.equal(ctx.tailQuickDateValue('1', saturday), '2027-06-20');
  assert.equal(ctx.tailQuickDateValue('2', saturday), '2027-06-21');
  assert.equal(ctx.tailQuickDateValue('weekend', saturday), '2027-06-25');
  const thursday = new Date(2027, 5, 17);
  assert.equal(ctx.tailQuickDateValue('weekend', thursday), '2027-06-25', 'Thursday click of next-Friday must not pick tomorrow');
  const friday = new Date(2027, 5, 18);
  assert.equal(ctx.tailQuickDateValue('weekend', friday), '2027-06-25', 'Friday click of next-Friday picks next week');
  elements.tailDateInput.disabled = false;
  ctx.applyTailQuickDate('1');
  assert.match(elements.tailDateInput.value, /^\d{4}-\d{2}-\d{2}$/);
  assert.equal(ctx.tailState.form.touched, true);
});

test('tail boot phase shows calm loading label instead of disconnect warning', async () => {
  const {ctx, elements} = await ui();
  elements.tailRunBtn = {textContent: '', classList: {toggle() {}}};
  elements.tailRunHint = {textContent: ''};
  ctx.tailState.connection.booting = true;
  ctx.tailState.connection.unknown = false;
  ctx.updateTailRunAction();
  assert.equal(elements.tailRunBtn.textContent, '读取状态中…');
  assert.match(elements.tailRunHint.textContent, /正在读取后台任务状态/);
  assert.doesNotMatch(elements.tailRunHint.textContent, /连接中断/);
  ctx.tailState.connection.booting = false;
  ctx.updateTailRunAction();
  assert.notEqual(elements.tailRunBtn.textContent, '读取状态中…');
});

test('single quote recheck stays inline without switching selected job or clearing other results', async () => {
  const {ctx, elements} = await ui();
  elements.tailJobSummary = {innerHTML: '', hidden: false};
  elements.tailResults = {innerHTML: ''};
  elements.tailListError = {textContent: '', hidden: true};
  elements.tailActionError = {textContent: '', hidden: true};
  elements.tailLoadMoreBtn = {disabled: false, hidden: true};
  elements.tailPageNote = {textContent: ''};
  elements.tailDateFilter = elements.tailDateFilter || {value: ''};
  const q1 = quote({id: 11, itinerary_key: 'it-a', first_leg_key: 'CA1001', destination: 'CAN', price: 700});
  const q2 = quote({id: 22, itinerary_key: 'it-b', first_leg_key: 'CA1003', destination: 'SZX', price: 720});
  const q3 = quote({id: 33, itinerary_key: 'it-c', first_leg_key: 'CA1005', destination: 'HGH', price: 810});
  ctx.tailState.results.view = 'current';
  ctx.tailState.job.selectedId = 'job-main';
  ctx.tailState.job.activeId = '';
  ctx.tailState.job.selected = {job_id: 'job-main', status: 'finished', payload: {provider: 'feizhu'}};
  ctx.tailState.results.items = [q1, q2, q3];
  ctx.tailState.results.loaded = true;

  const freshRechecked = quote({id: 99, itinerary_key: 'it-a', first_leg_key: 'CA1001', destination: 'CAN', price: 555});
  const okJson = body => ({ok: true, status: 200, json: async () => body, text: async () => JSON.stringify(body)});
  const originalFetch = globalThis.fetch;
  let midFlightHtml = '';
  let midFlightSubmitting = null;
  ctx.fetch = globalThis.fetch = async (url, options = {}) => {
    const u = String(url);
    if (u.includes('/results/11/recheck')) {
      return okJson({job_id: 'recheck-1', status: 'running'});
    }
    if (u.includes('/jobs/recheck-1')) {
      if (!midFlightHtml) {
        midFlightHtml = elements.tailResults.innerHTML;
        midFlightSubmitting = ctx.tailState.connection.submitting;
      }
      return okJson({job_id: 'recheck-1', status: 'finished', payload: {provider: 'feizhu', mode: 'recheck'}});
    }
    if (u.includes('job_id=recheck-1')) return okJson({results: [freshRechecked], has_more: false, next_offset: 1});
    if (u.includes('/api/tail-discovery/results')) return okJson({results: [{...q1, recheck_outcome: {status: 'found', result_ids: [99]}}, q2, q3], has_more: false, next_offset: 3});
    return okJson({jobs: []});
  };
  try {
    await ctx.startInlineTailRecheck('11');
  } finally {
    globalThis.fetch = originalFetch;
  }
  assert.equal(ctx.tailState.job.selectedId, 'job-main', 'selected job must stay unchanged after recheck');
  assert.equal(ctx.tailState.job.activeId, '', 'inline recheck must not hijack global activeId');
  assert.equal(midFlightSubmitting, false, 'inline recheck must not set global submitting flag');
  assert.match(midFlightHtml, /复核中…/, 'rechecking card shows inline progress');
  assert.ok((midFlightHtml.match(/data-tail-action="recheck"[^>]*disabled/g) || []).length >= 3, 'all recheck buttons disabled while one recheck runs');
  assert.deepEqual(ctx.tailState.results.items.map(i => i.id), [99, 22, 33], 'rechecked quote replaces original in place');
  assert.equal(elements.tailActionError.textContent, '', 'recheck must not report an error');
  assert.equal(ctx.tailState.results.recheckingIds.size, 0);
});

test('cooldown countdown renders and invalid until never leaves an active timer', async () => {
  const {ctx, elements} = await ui();
  const until = new Date(Date.now() + 65000).toISOString();
  elements.tailCooldownCountdown = {dataset: {until}, textContent: ''};
  try {
    ctx.syncCooldownTimer();
    assert.ok(tailStateTimer(ctx) !== null, 'valid countdown starts interval');
    assert.match(elements.tailCooldownCountdown.textContent, /^\d{2}:\d{2}$/);
  } finally {
    if (tailStateTimer(ctx)) clearInterval(tailStateTimer(ctx));
    ctx.tailState.job.cooldownTimer = null;
  }
  elements.tailCooldownCountdown = {dataset: {until: 'not-a-date'}, textContent: ''};
  ctx.syncCooldownTimer();
  assert.equal(tailStateTimer(ctx), null, 'invalid until does not create interval');
});

function tailStateTimer(ctx) {
  return ctx.tailState.job.cooldownTimer;
}

test('skip cooldown button stays enabled while job is running (real busy controls)', async () => {
  const {ctx, elements, harness, documentStub} = await ui();
  harness.resetOverride('app/tail_jobs.js', 'updateTailBusyControls');
  ctx.updateTailRunAction = () => {};
  elements.tailRunBtn = {disabled: false};
  elements.tailQueryFields = {disabled: false};
  elements.tailLoadTaskBtn = {disabled: false};
  const skipButton = {dataset: {tailAction: 'skip-cooldown'}, disabled: true};
  const resumeButton = {dataset: {tailAction: 'resume'}, disabled: false};
  documentStub.querySelectorAll = selector => selector.includes("data-tail-action") ? [skipButton, resumeButton] : [];
  ctx.tailState.job.activeId = 'running-job';
  ctx.tailState.connection.submitting = false;
  ctx.tailState.connection.unknown = false;
  ctx.updateTailBusyControls();
  assert.equal(skipButton.disabled, false, 'skip cooldown must be clickable during active cooling');
  assert.equal(resumeButton.disabled, true, 'resume of other tasks stays disabled while busy');
  ctx.tailState.connection.unknown = true;
  ctx.updateTailBusyControls();
  assert.equal(skipButton.disabled, true, 'skip cooldown disabled when connection unknown');
});

test('run button becomes continue-job when form matches a paused task with pending work', async () => {
  const {ctx, elements} = await ui();
  elements.tailRunBtn = {textContent: '', dataset: {}, classList: {toggle() {}}};
  elements.tailRunHint = {textContent: ''};
  for (const id of ctx.tailFormFieldIds()) elements[id] ||= {value: ''};
  elements.tailOriginInput.value = 'BJS'; elements.tailTransferInput.value = 'SHA';
  elements.tailDateInput.value = '2027-06-20'; elements.tailProviderSelect.value = 'ctrip';
  elements.tailCabinSelect.value = 'economy'; elements.tailPassengersInput.value = '1';
  elements.tailSearchScopeInput.value = 'candidates'; elements.tailFilterScopeInput.value = 'first_leg';
  ctx.tailState.form.touched = false;
  ctx.tailState.connection.booting = false;
  ctx.tailState.connection.submitting = false;
  ctx.tailState.connection.unknown = false;
  ctx.tailState.job.activeId = '';
  ctx.tailState.job.selectedId = 'job-p';
  const payload = {
    provider: 'ctrip', origin: 'BJS', transfer: 'SHA', departure_date: '2027-06-20',
    search_scope: 'candidates', cabin: 'economy', passengers: 1, filter_scope: 'first_leg',
  };
  ctx.tailState.job.selected = {job_id: 'job-p', status: 'paused', payload, progress: {queue: {items: [{destination: 'CAN', status: 'matched'}, {destination: 'SZX', status: 'pending'}]}}};
  // Align payload fields with defaults produced by buildTailQueryPayload
  ctx.tailState.job.selected.payload = ctx.buildTailQueryPayload();
  ctx.updateTailRunAction();
  assert.equal(elements.tailRunBtn.textContent, '继续此任务');
});

test('job picker labels include saved count and seconds so two tasks are distinguishable', async () => {
  const {ctx, elements} = await ui();
  elements.tailJobPicker = {innerHTML: '', value: ''};
  ctx.tailState.job.items = [
    {job_id: 'abc111', status: 'cancelled', created_at: '2026-12-18T23:40:10+08:00', payload: {origin: 'BJS', transfer: 'SHA', departure_date: '2027-06-20'}, progress: {saved: 2}},
    {job_id: 'abc222', status: 'cancelled', created_at: '2026-12-18T23:40:48+08:00', payload: {origin: 'BJS', transfer: 'SHA', departure_date: '2027-06-20'}, progress: {saved: 9}},
  ];
  ctx.tailState.job.selected = null;
  ctx.tailState.job.selectedId = '';
  ctx.renderTailJobPicker();
  assert.match(elements.tailJobPicker.innerHTML, /已存 2 条/);
  assert.match(elements.tailJobPicker.innerHTML, /已存 9 条/);
  assert.notEqual(elements.tailJobPicker.innerHTML.match(/<option[^>]*>(.*?)<\/option>/g)[0], elements.tailJobPicker.innerHTML.match(/<option[^>]*>(.*?)<\/option>/g)[1]);
});

test('candidate summary previews actual city names without nested card jargon', async () => {
  const {ctx, elements} = await ui();
  elements.tailCandidateSummary = {textContent: '', innerHTML: ''};
  elements.tailSearchSummary = {textContent: ''};
  ctx.tailState.form.candidateNames = {CAN: '广州', SZX: '深圳', XMN: '厦门'};
  ctx.tailState.form.candidatesManual = true;
  ctx.document.querySelectorAll = sel => sel.includes(':checked')
    ? [{value: 'CAN'}, {value: 'SZX'}, {value: 'XMN'}] : [{value: 'CAN'}, {value: 'SZX'}, {value: 'XMN'}];
  ctx.updateTailCandidateSummary();
  assert.match(elements.tailCandidateSummary.textContent, /广州、深圳、厦门/);
  assert.match(elements.tailCandidateSummary.textContent, /共 3 个 · 自定义勾选/);
  assert.equal(elements.tailCandidateSummary.innerHTML, '', 'uses plain text content without inner card markup');
});

test('open destination controls hide candidates and reset on unsupported platform',async()=>{
  const {ctx,elements}=await ui();
  ctx.updateTailSearchScope();
  assert.equal(elements.tailOpenScopeNotice.hidden,false);
  assert.equal(elements.candidates.hidden,true);
  assert.equal(elements.tailSearchScopeInput.disabled,false);
  assert.deepEqual({...ctx.tailDefaultBudgets()},{max_candidates:0,max_minutes:0,target_results:0,max_baseline_queries:0,max_followup_candidates:5,max_provider_calls:20});
  elements.tailProviderSelect.value='ctrip';
  ctx.updateTailSearchScope();
  assert.equal(elements.tailSearchScopeInput.value,'candidates');
  assert.equal(elements.tailSearchScopeInput.disabled,true);
  assert.equal(elements.candidates.hidden,false);
  elements.tailProviderSelect.value='feizhu';elements.tailModeInput.value='refresh';
  elements.tailSearchScopeInput.value='open';
  ctx.updateTailSearchScope();
  assert.equal(elements.tailSearchScopeInput.value,'candidates');
});
test('two flights to the same tail city both remain visible',async()=>{
  const {ctx}=await ui(); assert.equal(ctx.prepareTailResults([quote(),quote({itinerary_key:'two',first_leg_key:'CA1003'})]).length,2);
});
test('fresh verified and earlier retrieval partitions are separate',async()=>{
  const {ctx,elements}=await ui(); elements.tailTrustInput.value='verified';
  assert.equal(ctx.prepareTailResults([quote(),quote({itinerary_key:'old',observed_at:'2020-01-01T00:00:00Z',expires_at:'2020-01-01T00:00:00Z'})]).length,1);
  elements.tailTrustInput.value='all';
  ctx.renderTailResults([quote(),quote({itinerary_key:'old',observed_at:'2020-01-01T00:00:00Z',expires_at:'2020-01-01T00:00:00Z'})]);
  assert.match(elements.tailResults.innerHTML,/航段已核对/); assert.match(elements.tailResults.innerHTML,/检索 2020-01-01T00:00:00Z/);
});
test('same first flight groups tail alternatives without mixing currencies',async()=>{
  const {ctx}=await ui(); let html=ctx.renderTailFlightGroups([quote(),quote({destination:'SZX',itinerary_key:'two'})]);
  assert.equal((html.match(/<h4>/g)||[]).length,1);
  html=ctx.renderTailFlightGroups([quote(),quote({currency:'USD',itinerary_key:'two'})]);
  assert.equal((html.match(/<h4>/g)||[]).length,2);
});
test('results render as flat directly visible option cards sorted by selected sort order',async()=>{
  const {ctx,elements}=await ui();
  const rows=['CAN','SZX','KMG','XMN','TAO'].map((destination,index)=>quote({
    id:index+1,price:900-index*100,destination,first_leg_key:`CA${1000+index}`,itinerary_key:`route-${index}`,
  }));
  ctx.renderTailResults(rows);
  const html=elements.tailResults.innerHTML;
  assert.match(html,/可选方案/);
  assert.equal((html.match(/class="tail-option-card /g)||[]).length,5);
  assert.doesNotMatch(html,/tail-overview-item/);
  for (const code of ['CAN','SZX','KMG','XMN','TAO']) assert.ok(html.includes(`买到</span><strong>${code}`), `${code} should be visible without expanding`);
  assert.ok(html.indexOf('¥500') < html.indexOf('¥900'), 'cards should be sorted cheapest first by default');
});

test('flat option list keeps distinct tail destinations separate even on the same first flight',async()=>{
  const {ctx,elements}=await ui();
  const rows=['CAN','SZX','KMG','XMN'].map((destination,index)=>quote({
    id:index+1,destination,itinerary_key:`same-leg-${index}`,
  }));
  ctx.renderTailResults(rows);
  const html=elements.tailResults.innerHTML;
  assert.equal((html.match(/class="tail-option-card /g)||[]).length,4);
  assert.match(html,/CA1001 · 09:00 → 11:00/);
});
test('flat option cards list provider prices separately without merging or repeating them',async()=>{
  const {ctx,elements}=await ui();
  ctx.renderTailResults([quote({id:1,provider:'ctrip',price:800,itinerary_key:'ctrip-route'}),
    quote({id:2,provider:'feizhu',price:700,itinerary_key:'feizhu-route'})]);
  const html=elements.tailResults.innerHTML;
  assert.match(html,/tail-quote-provider">ctrip<\/span>[\s\S]*?¥800/);
  assert.match(html,/tail-quote-provider">feizhu<\/span>[\s\S]*?¥700/);
  assert.equal((html.match(/¥800/g)||[]).length,1,'price must appear once per platform, not duplicated in header and row');
  assert.equal((html.match(/¥700/g)||[]).length,1);
  assert.doesNotMatch(html,/全网|合并最低价/);
});
test('all earlier-retrieved results sit in one collapsible group with retrieval dates and prices',async()=>{
  const {ctx,elements}=await ui();
  const rows=['CAN','SZX','KMG','XMN'].map((destination,index)=>quote({
    id:index+1,destination,first_leg_key:`OLD${index}`,itinerary_key:`old-${index}`,
    observed_at:'2020-01-01T00:00:00Z',expires_at:'2020-01-01T00:00:00Z',
  }));
  ctx.renderTailResults(rows);
  const html=elements.tailResults.innerHTML;
  assert.match(html,/较早检索的报价 <span>4 条<\/span>/);
  assert.equal((html.match(/class="tail-option-card /g)||[]).length,4);
  assert.match(html,/检索 2020-01-01T00:00:00Z/);
});
test('explicit earlier-retrieval filter opens stale group with option rows',async()=>{
  const {ctx,elements}=await ui();
  elements.tailTrustInput.value='stale';
  ctx.renderTailResults([quote({id:1,observed_at:'2020-01-01T00:00:00Z',expires_at:'2020-01-01T00:00:00Z'})]);
  const html=elements.tailResults.innerHTML;
  assert.match(html,/class="tail-state-section tail-stale-group" data-disclosure="stale-results" open/);
  assert.match(html,/class="tail-option-card /);
  assert.match(html,/data-provider="feizhu"/);
});
test('new-query disclosure reset clears result expansion state',async()=>{
  const {ctx}=await ui();
  ctx.tailState.results.disclosureState.set('tail-more-results',true);
  ctx.tailState.results.disclosureState.set('stale-results',true);
  ctx.resetTailResultDisclosure();
  assert.equal(ctx.tailState.results.disclosureState.size,0);
});
test('selected task conditions can be loaded back into the query form without hidden budgets',async()=>{
  const {ctx,elements}=await ui();
  const ids=['tailOriginInput','tailTransferInput','tailDateInput','tailProviderSelect','tailFeizhuScopeInput',
    'tailCabinSelect','tailQueryMaxPriceInput','tailDepartureTimeStartInput','tailDepartureTimeEndInput',
    'tailAirlineSelect','tailAirlineInput','tailFilterScopeInput','tailPassengersInput','tailSearchScopeInput',
    'tailCandidateProfileSelect','tailModeInput'];
  for (const id of ids) elements[id]={value:'',disabled:false};
  elements.tailAirlineSelect.options=[{value:''},{value:'MU'},{value:'CA'}];
  elements.tailQueryEditor={open:false};
  assignTailState(ctx,{tailSelectedJobId:'job',tailSelectedJob:{job_id:'job',payload:{
    origin:'JHG',transfer:'CTU',departure_date:'2027-01-03',provider:'feizhu',cabin:'economy',max_price:800,
    departure_time_start:'08:00',departure_time_end:'20:00',preferred_airlines:['MU'],filter_scope:'all_legs',
    passengers:1,search_scope:'candidates',candidates:['KMG','TAO'],max_candidates:6,max_minutes:10,
    target_results:0,max_baseline_queries:1,max_followup_candidates:0,max_provider_calls:0,
  }}});
  ctx.normalizeCode=value=>String(value||'').toUpperCase();
  loadFunctions(ctx,['tailFormFieldIds']);
  for (const name of ['updateTailSearchScope','applyTailAirlineDefaults','updateTailCandidateSummary','updateTailFormSummary','saveTailForm','updateTailResultContext']) ctx[name]=()=>{};
  ctx.loadSelectedTailJobConditions();
  assert.equal(elements.tailOriginInput.value,'JHG');
  assert.equal(elements.tailTransferInput.value,'CTU');
  assert.equal(elements.tailDateInput.value,'2027-01-03');
  assert.equal(elements.tailProviderSelect.value,'feizhu');
  assert.equal(elements.tailQueryMaxPriceInput.value,'');
  assert.equal(elements.tailDepartureTimeStartInput.value,'');
  assert.equal(elements.tailFilterScopeInput.value,'first_leg');
  assert.equal(elements.tailAirlineSelect.value,'MU');
  assert.equal(elements.tailAirlineInput.value,'MU');
  assert.equal(elements.tailBudgetCitiesInput,undefined);
  assert.equal(elements.tailCallBudgetInput,undefined);
  assert.ok(!ctx.tailFormFieldIds().some(id=>/Budget|Target/.test(id)));
  assert.deepEqual(Array.from(ctx.tailState.form.savedCandidates),['KMG','TAO']);
  assert.equal(elements.tailQueryEditor.open,true);
});

test('loading tasks restores candidate_profile, open recommendations and empty hybrid seeds',async()=>{
  const {ctx,elements}=await ui();
  const ids=['tailOriginInput','tailTransferInput','tailDateInput','tailProviderSelect','tailFeizhuScopeInput',
    'tailCabinSelect','tailQueryMaxPriceInput','tailDepartureTimeStartInput','tailDepartureTimeEndInput',
    'tailAirlineInput','tailFilterScopeInput','tailPassengersInput','tailSearchScopeInput',
    'tailCandidateProfileSelect','tailModeInput'];
  for (const id of ids) elements[id]={value:'',disabled:false};
  elements.tailQueryEditor={open:false};
  const boxes=[{value:'CAN',checked:false},{value:'SZX',checked:false},{value:'KMG',checked:true}];
  ctx.document.querySelectorAll=sel=>sel.includes('#tailCandidateList')?(sel.includes(':checked')?boxes.filter(b=>b.checked):boxes):[];
  ctx.normalizeCode=value=>String(value||'').trim().toUpperCase();
  loadFunctions(ctx,['tailFormFieldIds','tailDefaultCodesForAirlines','excludedTailDestinationCodes','applyTailAirlineDefaults','selectedTailCandidates']);
  for (const name of ['updateTailSearchScope','updateTailCandidateSummary','updateTailFormSummary','saveTailForm','updateTailResultContext']) ctx[name]=()=>{};
  assignTailState(ctx,{tailDefaultProfiles:{ALL_DOMESTIC:['CAN','SZX']},tailSavedCandidates:['KMG']});

  const openPayload={origin:'BJS',transfer:'SHA',departure_date:'2027-01-03',provider:'feizhu',search_scope:'open',
    candidates:[],candidate_profile:'ALL_DOMESTIC'};
  assignTailState(ctx,{tailSelectedJobId:'job',tailSelectedJob:{job_id:'job',payload:openPayload}});
  ctx.loadSelectedTailJobConditions();
  assert.equal(ctx.tailState.form.candidateProfileOverride,'ALL_DOMESTIC');
  assert.equal(elements.tailCandidateProfileSelect.value,'ALL_DOMESTIC');
  assert.equal(ctx.tailState.form.candidatesManual,false);
  assert.equal(ctx.tailState.form.savedCandidates,null);
  assert.deepEqual(boxes.map(b=>b.checked),[true,true,false]);

  const hybridPayload={...openPayload,search_scope:'hybrid',candidates:[]};
  assignTailState(ctx,{tailSelectedJobId:'job',tailSelectedJob:{job_id:'job',payload:hybridPayload}});
  ctx.loadSelectedTailJobConditions();
  assert.equal(ctx.tailState.form.candidatesManual,true);
  assert.deepEqual(boxes.map(b=>b.checked),[false,false,false]);
  assert.deepEqual(Array.from(ctx.selectedTailCandidates()),[]);
  assert.equal(ctx.tailQueryDiffers(hybridPayload,{...hybridPayload,candidates:[]}),false);
});
test('tail schedules render next run, last status and management actions safely',async()=>{
  const {ctx,elements}=await ui();
  loadFunctions(ctx,['tailFormFieldIds']);
  ctx.renderTailSchedules([{schedule_id:'<bad>',enabled:true,interval_days:2,run_time:'09:00',
    next_run_at:'2027-01-01T01:00:00Z',last_error:'<script>bad</script>',
    route:{origin:'BJS',transfer:'CTU',departure_date:'2027-01-01',provider:'feizhu'},
    last_job_status:'finished',last_job_saved:4}]);
  const html=elements.tailScheduleList.innerHTML;
  assert.equal(elements.tailScheduleSummary.textContent,'1 个计划');
  assert.match(html,/每 2 天 09:00/);
  assert.match(html,/上次 已完成 · 保存 4 条/);
  assert.match(html,/&lt;script&gt;bad&lt;\/script&gt;/);
  assert.doesNotMatch(html,/<script>bad/);
  assert.match(html,/data-tail-schedule-action="toggle"/);
  assert.match(html,/data-tail-schedule-action="delete"/);
  assert.ok(ctx.tailFormFieldIds().includes('tailScheduleIntervalInput'));
  assert.ok(ctx.tailFormFieldIds().includes('tailScheduleTimeInput'));
});
test('history jobs render route, date, status, progress and escaped details',async()=>{
  const {ctx,elements}=await ui();
  assignTailState(ctx,{tailHistoryJobs:[{job_id:'job-1',status:'finished',updated_at:'2027-01-02T01:00:00Z',min_price:580,
    payload:{origin:'BJS',transfer:'CTU',departure_date:'2027-01-03',provider:'both',search_scope:'candidates',candidates:['CAN','SHA']},
    progress:{saved:11,attempted:6,total:6,message:'<script>bad</script>'},result:null}]});
  ctx.renderTailHistoryJobs();
  const html=elements.tailHistoryPanel.innerHTML;
  assert.match(html,/按任务查看/);
  assert.doesNotMatch(html,/检查点/);
  assert.match(html,/BJS → CTU/);
  assert.match(html,/有报价 · 保存 11 条/);
  assert.match(html,/已完成 · 2 个尾段城市/);
  assert.match(html,/已查 6 \/ 6/);
  assert.match(html,/<strong>2027-01-03<\/strong>/);
  assert.match(html,/最低 ¥580/);
  assert.ok(html.indexOf('2027-01-03') < html.indexOf('有报价 · 保存 11 条'), 'date column before result column');
  assert.match(html,/查询条件/);
  assert.match(html,/尾段城市/);
  assert.match(html,/指定城市/);
  assert.match(html,/data-history-select-job="job-1"/);
  assert.match(html,/&lt;script&gt;bad&lt;\/script&gt;/);
  assert.doesNotMatch(html,/<script>bad/);
});
test('history jobs surface result state, preview and effective candidate count',async()=>{
  const {ctx,elements}=await ui();
  assignTailState(ctx,{tailHistoryJobs:[
    {job_id:'job-eff',status:'paused',updated_at:'2027-01-02T01:00:00Z',
      payload:{origin:'BJS',transfer:'CTU',departure_date:'2027-01-03',provider:'ctrip',search_scope:'candidates',
        candidates:['CAN','SHA','SZX','KMG','HGH','NKG','WUH'],cabin:'economy',passengers:2,max_price:1500},
      progress:{saved:4,attempted:6,total:6,effective_candidates:['CAN','SHA','SZX','KMG','HGH','NKG']},result:null},
    {job_id:'job-open',status:'cancelled',
      payload:{origin:'SHA',transfer:'CTU',departure_date:'2027-02-01',provider:'feizhu',search_scope:'open',candidates:[]},
      progress:{},result:null},
    {job_id:'job-none',status:'finished',
      payload:{origin:'SHA',transfer:'PEK',departure_date:'2027-03-01',provider:'ctrip',search_scope:'candidates',candidates:['CAN']},
      progress:{saved:0},result:null},
  ]});
  ctx.renderTailHistoryJobs();
  const html=elements.tailHistoryPanel.innerHTML;
  assert.match(html,/部分完成 · 保存 4 条/);
  assert.match(html,/实际查询 6 个城市/);
  assert.doesNotMatch(html,/7 个尾段城市/);
  assert.match(html,/尾段城市<\/dt><dd>CAN \/ SHA \/ SZX \+4/);
  assert.match(html,/暂无最低价/);
  assert.match(html,/economy/);
  assert.match(html,/2 人/);
  assert.match(html,/¥1500/);
  assert.match(html,/已取消 · 未保存报价/);
  assert.match(html,/开放目的地发现/);
  assert.match(html,/无报价/);
});
test('history jobs sort by departure date by default and support origin/transfer sort',async()=>{
  const {ctx,elements}=await ui();
  const job=(id,origin,transfer,date)=>({job_id:id,status:'finished',
    payload:{origin,transfer,departure_date:date,provider:'ctrip',search_scope:'candidates',candidates:[]},
    progress:{},result:null});
  assignTailState(ctx,{tailHistoryJobs:[
    job('j1','SHA','CTU','2027-03-01'),
    job('j2','BJS','SHA','2027-01-15'),
    job('j3','CAN','BJS','2027-02-01'),
    job('j4','BJS','CTU',''),
  ]});
  const order=()=>[...elements.tailHistoryPanel.innerHTML.matchAll(/data-job-id="([^"]+)"/g)].map(m=>m[1]);
  ctx.renderTailHistoryJobs();
  assert.match(elements.tailHistoryPanel.innerHTML,/data-history-sort="date" aria-pressed="true"/);
  assert.deepEqual(order(),['j2','j3','j1','j4']);
  ctx.tailState.results.historySort='origin';ctx.renderTailHistoryJobs();
  assert.match(elements.tailHistoryPanel.innerHTML,/data-history-sort="origin" aria-pressed="true"/);
  assert.deepEqual(order(),['j4','j2','j3','j1']);
  ctx.tailState.results.historySort='transfer';ctx.renderTailHistoryJobs();
  assert.deepEqual(order(),['j3','j4','j1','j2']);
});
test('history jobs sharing route and date merge into one expandable group',async()=>{
  const {ctx,elements}=await ui();
  const job=(id,date,status,saved,minPrice,updated)=>({job_id:id,status,updated_at:updated,min_price:minPrice,
    payload:{origin:'CTU',transfer:'JHG',departure_date:date,provider:'ctrip',search_scope:'candidates',candidates:['CAN']},
    progress:{saved,attempted:6,total:6},result:null});
  assignTailState(ctx,{tailHistoryJobs:[
    job('g1','2027-01-01','finished',2,890,'2027-01-04T02:00:00Z'),
    job('g2','2027-01-01','paused',4,610,'2027-01-04T03:00:00Z'),
    job('g3','2027-01-01','cancelled',0,null,'2027-01-04T01:00:00Z'),
    job('solo','2027-01-22','finished',0,null,'2027-01-04T04:00:00Z'),
  ]});
  ctx.renderTailHistoryJobs();
  const html=elements.tailHistoryPanel.innerHTML;
  assert.match(html,/tail-history-group/);
  assert.match(html,/3 次查询/);
  assert.match(html,/有报价 · 共保存 6 条/);
  assert.match(html,/最低 ¥610/);
  assert.match(html,/最近：已停止，可继续/);
  const groupHtml=html.slice(html.indexOf('tail-history-group'),html.indexOf('data-job-id="solo"'));
  assert.equal([...groupHtml.matchAll(/data-job-id="([^"]+)"/g)].length,3);
  const solo=html.slice(html.indexOf('data-job-id="solo"'));
  assert.doesNotMatch(solo,/次查询/);
});
test('unknown terms show recheck action and caveats without direct-flight savings',async()=>{
  const {ctx}=await ui(); const html=ctx.renderTailResultCard(quote(),1);
  assert.doesNotMatch(html,/节省金额|比直飞/); assert.match(html,/data-tail-action="recheck"/);
  assert.match(html,/行李：未核实/); assert.match(html,/人数库存未核实/);
});
test('review links reject executable schemes and escape source text',async()=>{
  const {ctx}=await ui(); const html=ctx.renderTailResultCard(quote({review_url:'javascript:alert(1)',destination:'<img src=x>'}),1);
  assert.doesNotMatch(html,/href="javascript:/); assert.doesNotMatch(html,/<img src=x>/);
  assert.equal(ctx.safeTailReviewUrl('https://example.test/x'),'https://example.test/x');
});
test('CLI trial notice survives public metadata and is escaped, price scope stays unknown',async()=>{
  const {ctx}=await ui();
  const html=ctx.renderTailResultCard(quote({search_metadata:{system_message:'体验模式 <script>alert(1)</script>'}}),1);
  assert.match(html,/体验模式/);
  assert.doesNotMatch(html,/<script>/);
  assert.match(html,/整段总价未核实/);
  assert.match(html,/未返回不代表无航线/);
});
test('documented adultPrice source is displayed without asserting a total fare',async()=>{
  const {ctx}=await ui();
  const html=ctx.renderTailResultCard(quote({quote_terms:{source_price_field:'adultPrice'}}),1);
  assert.match(html,/平台 adultPrice · 整段总价未核实/);
});
test('inconclusive and legacy not_found rechecks do not assert delisting',async()=>{
  const {ctx}=await ui();
  for (const status of ['inconclusive','not_found']) {
    const html=ctx.renderTailResultCard(quote({recheck_outcome:{status}}),1);
    assert.match(html,/无法确认原行程/);
    assert.match(html,/可重试/);
    assert.match(html,/不代表已下架/);
    assert.doesNotMatch(html,/旧价已失效/);
  }
});
test('result cards distinguish first-leg and entire-itinerary filter scopes',async()=>{
  const {ctx}=await ui();
  assert.match(ctx.renderTailResultCard(quote({filter_scope:'first_leg'}),1),/舱位／航司仅约束我要乘坐的航段/);
  assert.match(ctx.renderTailResultCard(quote({filter_scope:'all_legs'}),1),/舱位／航司约束完整购票行程/);
});
test('hybrid controls retain seed cities and show hybrid notice',async()=>{
  const {ctx,elements}=await ui();
  elements.tailSearchScopeInput.value='hybrid';
  ctx.updateTailSearchScope();
  assert.equal(elements.candidates.hidden,false);
  assert.equal(elements.tailHybridScopeNotice.hidden,false);
  assert.equal(elements.tailOpenScopeNotice.hidden,true);
  assert.equal(elements.tailSearchScopeInput.disabled,false);
  elements.tailProviderSelect.value='ctrip';
  ctx.updateTailSearchScope();
  assert.equal(elements.tailSearchScopeInput.value,'candidates');
  assert.equal(elements.tailSearchScopeInput.disabled,true);
});
test('priority explanations escape source data and do not promise bookability',async()=>{
  const {ctx}=await ui();
  const policy={ranking:'contextual_history_v1',
    provider_calls:{used:3,limit:20},next_candidates:[{destination:'CAN',reasons:['<img src=x onerror=x>','近期有效联程证据']}]};
  const html=ctx.renderTailPriorities(policy);
  assert.match(html,/3 \/ 20/);
  assert.match(html,/非可售保证/);
  assert.match(html,/近期有效联程证据/);
  assert.doesNotMatch(html,/<img/);
  assert.doesNotMatch(ctx.renderTailPriorities(policy,true),/<details/);
  assert.equal(ctx.renderTailPriorities({}),'');
});
test('inconclusive search stays retryable and UI no longer offers absence cache bypass',async()=>{
  const {ctx}=await ui();
  assert.match(ctx.tailAttemptPhaseLabel('search_inconclusive'),/覆盖未确认，可重试/);
  assert.doesNotMatch(ctx.tailAttemptPhaseLabel('search_inconclusive'),/确认无航班/);
  assert.doesNotMatch(source,/忽略 6 小时无结果缓存/);
});
test('unknown date evidence is distinguished from a conflicting date',async()=>{
  const {ctx}=await ui();
  assert.match(ctx.tailAttemptPhaseLabel('date_unconfirmed'),/证据不足，可重试/);
  assert.match(ctx.tailAttemptPhaseLabel('date_mismatch'),/不一致/);
  assert.doesNotMatch(ctx.tailAttemptPhaseLabel('date_unconfirmed'),/无航班/);
});

test('query comparison normalizes code lists and numbers and detects visible edits',async()=>{
  const {ctx}=await ui();
  ctx.normalizeCode=value=>String(value).trim().toUpperCase();
  const saved={origin:'BJS',transfer:'SHA',provider:'feizhu',departure_date:'2027-06-20',
    preferred_airlines:['CA','ZH'],candidates:['CAN','SZX'],max_price:null,max_minutes:10,passengers:1};
  const draft={...saved,origin:' bjs ',preferred_airlines:'ZH, CA,CA',candidates:['SZX','CAN'],
    max_price:0,max_minutes:'10'};
  assert.equal(ctx.tailQueryDiffers(saved,draft),false);
  assert.equal(ctx.tailQueryDiffers(saved,{...draft,max_minutes:11}),false);
  for (const patch of [{departure_date:'2027-06-21'},{max_price:500},{passengers:2},{candidates:['CAN']},
    {preferred_airlines:'MU'},{provider:'ctrip'}]) {
    assert.equal(ctx.tailQueryDiffers(saved,{...draft,...patch}),true);
  }
  assert.equal(ctx.tailQueryDiffers({origin:'BJS'},{origin:'BJS',passengers:2}),false,
    'missing legacy settings must not be guessed');
});

test('query comparison ignores open-scope candidates and non-editable budgets',async()=>{
  const {ctx}=await ui();ctx.normalizeCode=x=>x;
  assert.equal(ctx.tailQueryDiffers({provider:'ctrip',max_provider_calls:0},
    {provider:'ctrip',max_provider_calls:20}),false);
  const saved={provider:'feizhu',search_scope:'open',candidates:['CAN'],max_candidates:10,
    target_results:2,max_minutes:15,max_provider_calls:20};
  assert.equal(ctx.tailQueryDiffers(saved,{...saved,candidates:[],max_candidates:0,target_results:0}),false);
  assert.equal(ctx.tailQueryDiffers(saved,{...saved,max_minutes:20,max_provider_calls:10}),false);
  assert.equal(ctx.tailQueryDiffers(saved,{...saved,search_scope:'hybrid'}),true);
});

test('result identity stays tied to selected task while draft changes, history has separate context',async()=>{
  const {ctx,elements}=await ui();
  for (const id of ['tailResultIdentity','tailDraftNotice','tailTaskConditions']) elements[id]={};
  const payload={origin:'BJS',transfer:'SHA',departure_date:'2027-06-20',provider:'ctrip'};
  for (const id of ctx.tailFormFieldIds()) elements[id] ||= {value:''};
  elements.tailOriginInput.value='BJS';elements.tailTransferInput.value='SHA';
  elements.tailDateInput.value='2027-06-20';elements.tailProviderSelect.value='ctrip';
  elements.tailCabinSelect.value='economy';elements.tailPassengersInput.value='1';
  assignTailState(ctx,{tailResultView:'current',tailSelectedJobId:'a',
    tailSelectedJob:{job_id:'a',payload},tailFormTouched:true});
  ctx.updateTailResultContext();
  assert.equal(elements.tailDraftNotice.hidden,true);
  const identity=elements.tailResultIdentity.textContent;
  elements.tailDateInput.value='2027-06-21';
  ctx.updateTailResultContext();
  assert.equal(elements.tailResultIdentity.textContent,identity);
  assert.match(elements.tailDraftNotice.textContent,/条件已修改.*所选任务/);
  assert.equal(elements.tailDraftNotice.hidden,false);
  ctx.tailState.job.selectedId='loading';
  ctx.updateTailResultContext();
  assert.doesNotMatch(elements.tailResultIdentity.textContent,/BJS/);
  assert.match(elements.tailResultIdentity.textContent,/正在读取/);
  ctx.tailState.results.view='history';ctx.updateTailResultContext();
  assert.equal(elements.tailResultIdentity.textContent,'');
  assert.equal(elements.tailDraftNotice.hidden,true);
  assert.equal(elements.tailTaskConditions.textContent,'');
});

test('filter summary remains visible when controls close; clear restores latest-only',async()=>{
  const {ctx,elements}=await ui();
  elements.tailResultFilterSummary={};elements.tailViewResultsBtn={hidden:true};
  elements.tailDateFilter.value='2027-06-20';elements.tailMaxPriceInput.value='800';
  elements.tailLatestOnlyInput.checked=false;ctx.tailState.results.items=[quote()];
  ctx.updateTailResultTools();
  assert.match(elements.tailResultFilterSummary.textContent,/3 项/);
  assert.equal(elements.tailViewResultsBtn.hidden,false);
  loadFunctions(ctx,['clearTailResultFilters']);
  ctx.clearTailResultFilters();
  assert.equal(elements.tailLatestOnlyInput.checked,true);
  assert.equal(elements.tailResultFilterSummary.textContent,'筛选');
});

function comparableQuote(extra={}) {
  const terms={currency:'CNY',price_basis:'per_person',tax_included:true,priced_passengers:1,
    inventory_verified:true,fare_conditions:'same-flex'};
  return quote({provider:'ctrip',quote_terms:terms,baselines:{
    market:{status:'comparable',price:1000,savings_amount:300,quote_terms:{...terms}},
    same_flight:{status:'comparable',price:1100,savings_amount:400,quote_terms:{...terms}},
  },...extra});
}

test('result cards never display direct-flight price comparisons even for legacy baseline rows',async()=>{
  const {ctx}=await ui(); const item=comparableQuote();
  const html=ctx.renderTailResultCard(item,1);
  assert.doesNotMatch(html,/比直飞|比同首段|同口径参考|可比价差|无法判断能省多少|tail-baselines|tail-decision-difference/);
  assert.match(html,/完整行程与待核实事项/);
  assert.match(html,/航段已核对/);
});

test('cards distinguish desired first leg, actual full route and visible unresolved risks',async()=>{
  const {ctx}=await ui();
  const item=quote({flight_details:[
    {origin:'BJS',destination:'SHA',departure_airport:'PEK',arrival_airport:'SHA',flight_no:'CA1001'},
    {origin:'SHA',destination:'CAN',departure_airport:'SHA',arrival_airport:'CAN'},
  ]});
  const html=ctx.renderTailFlightGroups([item]);
  assert.match(html,/我要乘坐 · BJS → SHA/);
  assert.match(html,/完整购票行程/);
  assert.match(html,/PEK → SHA → CAN/);
  assert.ok(html.indexOf('我要乘坐')<html.indexOf('完整购票行程'));
  assert.ok(html.indexOf('出票、行李与票规需复核')<html.indexOf('<details'));
  assert.match(html,/人数库存未核实/);
  assert.match(html,/航段已核对 · 价格未复核/);
  assert.match(ctx.renderTailResultCard(quote(),1),/候选购票行程 · 待核实/);
});

test('full itinerary preserves an airport change rather than silently skipping its departure airport',async()=>{
  const {ctx}=await ui();
  const html=ctx.renderTailResultCard(quote({flight_details:[
    {departure_airport:'PEK',arrival_airport:'SHA'},
    {departure_airport:'PVG',arrival_airport:'CAN'},
  ],suitability:{airport_change:true}}),1);
  assert.match(html,/PEK → SHA → PVG → CAN/);
  assert.match(html,/涉及换机场/);
});

test('dual provider controls retain Ctrip candidates and separate Fliggy scope',async()=>{
  const {ctx,elements}=await ui();
  elements.tailProviderSelect.value='both';
  elements.tailFeizhuScopeInput={value:'open',closest:()=>elements.tailFeizhuScopeField};
  elements.tailFeizhuScopeField={hidden:true};
  elements.tailBothNotice={hidden:true};
  ctx.updateTailSearchScope();
  assert.equal(elements.tailSearchScopeInput.value,'candidates');
  assert.equal(elements.tailSearchScopeInput.disabled,true);
  assert.equal(elements.candidates.hidden,false);
  assert.equal(elements.tailFeizhuScopeInput.disabled,false);
  assert.equal(elements.tailFeizhuScopeField.hidden,false);
  assert.equal(elements.tailBothNotice.hidden,false);
  elements.tailProviderSelect.value='ctrip';ctx.updateTailSearchScope();
  assert.equal(elements.tailFeizhuScopeInput.value,'open');
  assert.equal(elements.tailFeizhuScopeInput.disabled,true);
  assert.equal(elements.tailFeizhuScopeField.hidden,true);
});

test('dual submission builds one payload with fixed default budgets',async()=>{
  const {ctx,elements}=await ui();
  loadFunctions(ctx,['tailFormFieldIds','buildTailQueryPayload']);
  for (const id of ctx.tailFormFieldIds()) elements[id] ||= {value:''};
  const canBox={value:'CAN',checked:true};
  ctx.document.querySelectorAll=sel=>sel.includes(':checked')?[canBox]:[canBox];
  assignTailState(ctx,{tailCandidateProfileOverride:''});
  elements.tailProviderSelect.value='both';elements.tailFeizhuScopeInput.value='open';
  elements.tailSearchScopeInput.value='candidates';
  elements.tailOriginInput.value='BJS';elements.tailTransferInput.value='SHA';
  elements.tailDateInput.value='2027-06-20';
  const draft=ctx.buildTailQueryPayload();
  assert.equal(draft.provider,'both');assert.equal(draft.feizhu_search_scope,'open');
  assert.equal(draft.search_scope,'candidates');
  assert.deepEqual(Array.from(draft.candidates),['CAN']);
  assert.equal(draft.max_candidates,0);
  assert.equal(draft.target_results,0);
  assert.equal(draft.max_baseline_queries,0);
  assert.equal(draft.max_followup_candidates,5);
  assert.equal(draft.max_provider_calls,20);
});

test('dual draft comparison detects Fliggy scope and ignores non-editable budgets',async()=>{
  const {ctx}=await ui();
  const saved={provider:'both',search_scope:'candidates',feizhu_search_scope:'hybrid',max_followup_candidates:5};
  assert.equal(ctx.tailQueryDiffers(saved,{...saved,max_followup_candidates:6}),false);
  assert.equal(ctx.tailQueryDiffers(saved,{...saved,feizhu_search_scope:'open'}),true);
});

test('form summary renders route, filters and dual-provider search scope',async()=>{
  const {ctx,elements}=await ui();
  for (const id of ['tailOriginInput','tailTransferInput','tailDateInput','tailCabinSelect',
    'tailAirlineInput','tailFilterScopeInput','tailSearchScopeInput']) elements[id]={value:''};
  elements.tailQuerySummary={textContent:''};elements.tailFilterSummary={textContent:''};elements.tailSearchSummary={textContent:''};
  elements.tailProviderSelect.value='both';
  elements.tailFeizhuScopeInput={value:'open'};elements.tailBothNotice={hidden:true};
  elements.tailCabinSelect.value='economy';elements.tailFilterScopeInput.value='first_leg';elements.tailPassengersInput={value:'1'};
  const canBox={value:'CAN',checked:true};
  ctx.document.querySelectorAll=sel=>sel.includes(':checked')?[canBox]:[canBox];
  ctx.updateTailFormSummary();
  assert.equal(elements.tailSearchSummary.textContent,'携程查 1 个 · 飞猪自动找尾段');
  elements.tailProviderSelect.value='feizhu';elements.tailSearchScopeInput.value='open';
  ctx.updateTailFormSummary();
  assert.equal(elements.tailSearchSummary.textContent,'自动找尾段（非全量）');
});

test('complete itinerary groups align providers only with matching evidence and terms',async()=>{
  const {ctx}=await ui();ctx.tailState.job.selected={job_id:'both',payload:{provider:'both'}};
  const legs=[
    {flight_no:'CA1001',departure_airport:'PEK',arrival_airport:'SHA',departure_time:'09:00',arrival_time:'11:00',cabin:'economy'},
    {flight_no:'CA2002',departure_airport:'SHA',arrival_airport:'CAN',departure_time:'13:00',arrival_time:'15:00',cabin:'economy'},
  ];
  const first=quote({provider:'ctrip',itinerary_key:'ctrip-route',flight_details:legs,quote_terms:{price_basis:'per_person'}});
  const second=quote({id:2,provider:'feizhu',itinerary_key:'feizhu-route',price:650,flight_details:legs,quote_terms:{price_basis:'per_person'}});
  assert.equal(ctx.tailItineraryKey(first),ctx.tailItineraryKey(second));
  const html=ctx.renderTailItineraryGroups([first,second]).join('');
  assert.equal((html.match(/has-multiple-providers/g)||[]).length,1);
  assert.match(html,/同行程平台独立报价/);assert.doesNotMatch(html,/暂无同行程报价/);
  assert.ok(html.indexOf('data-provider="ctrip"')<html.indexOf('data-provider="feizhu"'));
  assert.match(html,/data-result-id="1"/);assert.match(html,/data-result-id="2"/);
  const single=ctx.renderTailItineraryGroups([first]).join('');
  assert.match(single,/feizhu暂无同行程报价/);
  ctx.tailState.job.selected.payload.provider='ctrip';
  assert.doesNotMatch(ctx.renderTailItineraryGroups([first]).join(''),/暂无同行程报价/);
  const different=quote({id:3,provider:'feizhu',destination:'XMN',flight_details:legs.map((leg,index)=>index?{...leg,arrival_airport:'XMN',destination:'XMN'}:leg)});
  assert.notEqual(ctx.tailItineraryKey(first),ctx.tailItineraryKey(different));
  assert.equal(ctx.renderTailItineraryGroups([first,different]).length,2);
  const partial=quote({id:4,provider:'feizhu',itinerary_key:'partial',flight_details:[legs[0]]});
  assert.ok(ctx.renderTailItineraryGroups([first,partial]).every(html=>!html.includes('has-multiple-providers')));
  assert.notEqual(ctx.tailItineraryKey(first),ctx.tailItineraryKey({...first,currency:'USD'}));
  assert.notEqual(ctx.tailItineraryKey(first),ctx.tailItineraryKey({...first,passengers:2}));
  assert.notEqual(ctx.tailItineraryKey(first),ctx.tailItineraryKey({...first,quote_terms:{}}));
});

test('provider filter does not deduplicate or price-compare different platforms as one quote',async()=>{
  const {ctx,elements}=await ui();
  const rows=[quote({id:1,provider:'ctrip'}),quote({id:2,provider:'feizhu',price:650})];
  assert.equal(ctx.prepareTailResults(rows).length,2);
  const html=ctx.renderTailFlightGroups(rows);
  assert.equal((html.match(/<h4>/g)||[]).length,1);
  assert.equal((html.match(/class="tail-result-card"/g)||[]).length,2);
  assert.match(html,/data-provider="ctrip"/);assert.match(html,/data-provider="feizhu"/);
  assert.match(html,/按完整行程比较/);assert.doesNotMatch(html,/同平台最低参考/);
  const differentBasis=ctx.renderTailFlightGroups([rows[0],quote({id:2,provider:'feizhu',quote_terms:{price_basis:'per_person'}})]);
  assert.equal((differentBasis.match(/<h4>/g)||[]).length,2);
  const quickButtons=['','ctrip','feizhu'].map(provider=>({dataset:{tailProvider:provider},textContent:'',attributes:{},
    setAttribute(name,value){this.attributes[name]=value;}}));
  elements.tailProviderQuickFilter={hidden:true,querySelectorAll:()=>quickButtons};
  ctx.tailState.results.items=rows;ctx.updateTailResultTools();
  assert.equal(elements.tailProviderQuickFilter.hidden,false);
  assert.deepEqual(quickButtons.map(button=>button.textContent),['全部 2','携程 1','飞猪 1']);
  elements.tailResultProviderFilter={value:'ctrip'};
  assert.deepEqual(Array.from(ctx.prepareTailResults(rows),r=>r.provider),['ctrip']);
  elements.tailResultFilterSummary={};ctx.updateTailResultTools();
  assert.match(elements.tailResultFilterSummary.textContent,/1 项/);
  assert.equal(quickButtons[1].attributes['aria-pressed'],'true');
  loadFunctions(ctx,['clearTailResultFilters']);ctx.clearTailResultFilters();
  assert.equal(elements.tailResultProviderFilter.value,'');
  assert.equal(quickButtons[0].attributes['aria-pressed'],'true');
  ctx.tailState.results.items=[rows[0]];ctx.updateTailResultTools();
  assert.equal(elements.tailProviderQuickFilter.hidden,true);
});

test('batch progress shows sibling success and failure, escapes errors and offers only valid recovery',async()=>{
  const {ctx,elements}=await ui();
  elements.tailJobSummary={innerHTML:''};
  assignTailState(ctx,{tailBusy:()=>false,tailJobStatusLabel:x=>x,renderTailJobCandidate:()=>'',providerLabel:x=>({ctrip:'携程',feizhu:'飞猪'}[x]||x),ACTIVE_TAIL_JOB_STATUSES:['running','queued','needs_verification']});
  loadFunctions(ctx,['renderTailJobProgress','renderTailBatchProgress']);
  const job={job_id:'batch',status:'partial',payload:{provider:'both'},progress:{saved:2,children:[
    {job_id:'c',provider:'ctrip',status:'finished',payload:{provider:'ctrip'},saved:2},
    {job_id:'f',provider:'feizhu',status:'failed',payload:{provider:'feizhu',search_scope:'open'},error:'<img src=x>'},
  ]}};
  ctx.renderTailJobProgress(job);
  const html=elements.tailJobSummary.innerHTML;
  assert.match(html,/携程 · 已完成/);assert.match(html,/飞猪 · 失败/);
  assert.match(html,/重试飞猪/);
  assert.match(html,/class="primary compact" data-tail-action="retry-failed"/);
  assert.doesNotMatch(html,/data-tail-action="resume"/);
  assert.doesNotMatch(html,/<img src=x>/);
  assert.equal((html.match(/class="tail-provider-progress-card"/g)||[]).length,2);
  assert.equal((html.match(/data-disclosure="child-f"/g)||[]).length,1);
  assert.doesNotMatch(html,/class="tail-provider-progress-card"[^>]*open/);
  assert.match(html,/<summary><strong>飞猪 · 失败<\/strong>[\s\S]*?class="tail-warning"/);
  job.status='running';ctx.renderTailJobProgress(job);
  assert.doesNotMatch(elements.tailJobSummary.innerHTML,/data-tail-action="resume"|data-tail-action="retry-failed"/);
  job.payload={...job.payload,origin:'BJS',transfer:'SHA',departure_date:'2027-06-20'};
  elements.tailActiveRunBanner={innerHTML:'',hidden:true};
  ctx.tailState.job.activeId='batch';ctx.tailState.job.activeSnapshot={...job,status:'running'};
  ctx.tailState.job.selectedId='other';ctx.tailState.results.view='current';
  loadFunctions(ctx,['renderTailActiveRunBanner']);
  ctx.renderTailActiveRunBanner();
  assert.equal(elements.tailActiveRunBanner.hidden,false);
  assert.match(elements.tailActiveRunBanner.innerHTML,/后台正在查询/);
  assert.match(elements.tailActiveRunBanner.innerHTML,/下方为另一任务的报价/);
  ctx.tailState.job.selectedId='batch';
  ctx.renderTailActiveRunBanner();
  assert.equal(elements.tailActiveRunBanner.hidden,true);
  ctx.tailState.job.activeId='';ctx.tailState.job.activeSnapshot=null;
  job.status='needs_verification';ctx.renderTailJobProgress(job);
  assert.match(elements.tailJobSummary.innerHTML,/class="primary compact" data-tail-action="continue"/);
  assert.match(elements.tailJobSummary.innerHTML,/飞猪子任务不受影响/);
});

test('query progress and task switching keep route identity clear between background and selected tasks',async()=>{
  const {ctx,elements}=await ui();
  elements.tailJobSummary={innerHTML:'',hidden:false,dataset:{}};
  elements.tailActiveRunBanner={innerHTML:'',hidden:true};
  elements.tailCancelBtn={hidden:true,disabled:false,textContent:''};
  for (const id of ['tailResultIdentity','tailDraftNotice','tailTaskConditions','tailTaskContextSummary','tailLoadTaskBtn']) elements[id]={};
  for (const id of ctx.tailFormFieldIds()) elements[id] ||= {value:''};
  ctx.tailPlaceLabel = code => ({BJS:'北京 (BJS)',SHA:'上海 (SHA)',CTU:'成都 (CTU)',HGH:'杭州 (HGH)',CAN:'广州 (CAN)'}[code] || code);
  assignTailState(ctx,{
    tailJobStatusLabel:x=>({running:'查询中',paused:'已暂停'}[x]||x),
    providerLabel:x=>({ctrip:'携程',feizhu:'飞猪',both:'携程 + 飞猪'}[x]||x),
    ACTIVE_TAIL_JOB_STATUSES:['running','queued','needs_verification'],
    renderTailJobCandidate:()=>'',
  });
  loadFunctions(ctx,['renderTailJobProgress','renderTailBatchProgress','tailActiveContext','renderTailActiveRunBanner','updateTailCancelButton']);

  const runningJob={
    job_id:'job-bjs',status:'running',created_at:'2026-12-13T08:00:00Z',
    payload:{origin:'BJS',transfer:'SHA',departure_date:'2026-12-20',provider:'ctrip',search_scope:'candidates'},
    progress:{attempted:1,total:3,saved:1,message:'批次冷却',
      queue:{items:[{destination:'CAN',status:'running'},{destination:'SZX',status:'pending'}]},
      attempts:[{destination:'CAN',status:'running'}]},
  };
  ctx.tailState.job.activeId='job-bjs';
  ctx.tailState.job.selectedId='job-bjs';
  ctx.tailState.job.selected=runningJob;
  ctx.tailState.job.items=[runningJob];
  ctx.tailState.results.view='current';
  ctx.tailBusy=()=>true;
  ctx.renderTailJobProgress(runningJob);
  const headText=elements.tailJobSummary.innerHTML.split('<details')[0];
  assert.match(headText,/北京 \(BJS\) → 上海 \(SHA\)/,'running task headline must show route directly');
  assert.match(headText,/2026-12-20/,'running task headline must show departure date');
  assert.match(headText,/尾段城市.*广州/,'candidate query must be explained as tail-end city, not user destination');
  assert.doesNotMatch(headText,/正在查询：广州/,'bare city name must not masquerade as the queried route');
  assert.doesNotMatch(headText,/后台执行：/,'active task card must not repeat background label for itself');

  // Dual-provider progress headline also shows route and date.
  const dualJob={...runningJob,payload:{...runningJob.payload,provider:'both'},progress:{saved:2,children:[]}};
  ctx.renderTailJobProgress(dualJob);
  assert.match(elements.tailJobSummary.innerHTML.split('<details')[0],/北京 \(BJS\) → 上海 \(SHA\)/);

  // Viewing a different paused task while BJS->SHA runs in background:
  // banner tracks background run with a return action; card shows the selected CTU->HGH task.
  const pausedJob={job_id:'job-ctu',status:'paused',payload:{origin:'CTU',transfer:'HGH',departure_date:'2026-12-25',provider:'feizhu'},progress:{saved:2,attempted:1,total:2,queue:{items:[{destination:'TAO',status:'matched'},{destination:'DLC',status:'pending'}]}}};
  ctx.tailState.job.selectedId='job-ctu';
  ctx.tailState.job.selected=pausedJob;
  ctx.renderTailActiveRunBanner();
  assert.equal(elements.tailActiveRunBanner.hidden,false);
  assert.match(elements.tailActiveRunBanner.innerHTML,/后台正在查询/);
  assert.match(elements.tailActiveRunBanner.innerHTML,/北京 \(BJS\) → 上海 \(SHA\)/);
  assert.match(elements.tailActiveRunBanner.innerHTML,/data-tail-action="select-active"/);

  ctx.tailBusy=()=>false;
  ctx.renderTailJobProgress(pausedJob);
  assert.match(elements.tailJobSummary.innerHTML,/成都 \(CTU\) → 杭州 \(HGH\)/);
  assert.match(elements.tailJobSummary.innerHTML,/data-tail-action="resume"/);
  assert.doesNotMatch(elements.tailJobSummary.innerHTML,/另有所属/);

  ctx.updateTailCancelButton(runningJob);
  assert.match(elements.tailCancelBtn.textContent,/北京.*上海/,'cancel button must name the route it stops');

  // Draft notice names both the form route and the viewed result route.
  elements.tailOriginInput.value='CTU';elements.tailTransferInput.value='SHA';
  elements.tailDateInput.value='2099-12-25';elements.tailProviderSelect.value='ctrip';
  elements.tailCabinSelect.value='economy';elements.tailPassengersInput.value='1';
  ctx.tailState.form.touched=true;
  ctx.updateTailResultContext();
  assert.equal(elements.tailDraftNotice.hidden,false);
  assert.match(elements.tailDraftNotice.textContent,/表单为 .*CTU → SHA/,'notice should name the edited form route');
  assert.match(elements.tailDraftNotice.textContent,/所选任务.*CTU → HGH/,'notice should name the viewed result route');
});

test('task condition snapshot hides fixed defaults and load-task button only shows on draft diff', async () => {
  const {ctx, elements} = await ui();
  for (const id of ['tailResultIdentity','tailDraftNotice','tailTaskConditions','tailTaskContextSummary','tailLoadTaskBtn']) elements[id] = {};
  for (const id of ctx.tailFormFieldIds()) elements[id] ||= {value: ''};
  elements.tailOriginInput.value = 'BJS'; elements.tailTransferInput.value = 'SHA';
  elements.tailDateInput.value = '2099-06-20'; elements.tailProviderSelect.value = 'ctrip';
  elements.tailCabinSelect.value = 'economy_plus'; elements.tailPassengersInput.value = '1';
  elements.tailSearchScopeInput.value = 'candidates';
  ctx.document.querySelectorAll = sel => sel.includes(':checked') ? [{value: 'CAN'}, {value: 'SZX'}] : [];
  const payload = {...ctx.buildTailQueryPayload(), max_price: null, max_minutes: 0, max_candidates: 0, target_results: 0};
  assignTailState(ctx, {tailResultView: 'current', tailSelectedJobId: 'a', tailSelectedJob: {job_id: 'a', payload}, tailFormTouched: false});
  ctx.tailState.form.candidateNames = {CAN: '广州', SZX: '深圳'};
  ctx.updateTailResultContext();
  assert.equal(elements.tailLoadTaskBtn.hidden, true);
  const text = elements.tailTaskConditions.textContent;
  assert.match(text, /广州、深圳/);
  for (const noise of ['时间上限', '查询城市上限', '停止目标', '查询价格上限', '起飞时间：不限', '未记录', '任务未记录', '预算']) {
    assert.ok(!text.includes(noise), `snapshot must not contain noise: ${noise} in ${text}`);
  }
  elements.tailDateInput.value = '2099-06-21';
  ctx.updateTailResultContext();
  assert.equal(elements.tailLoadTaskBtn.hidden, false, 'load-task button appears once form date differs');
  assert.ok(elements.tailDraftNotice.textContent.includes('2099-06-21') && elements.tailDraftNotice.textContent.includes('2099-06-20'),
    'date diff notice shows both dates explicitly');
  elements.tailDateInput.value = '2099-06-20';
  // Legacy non-default filters are still surfaced compactly to explain old results.
  ctx.tailState.job.selected = {job_id: 'a', payload: {...payload, max_price: 800, departure_time_start: '08:00'}};
  ctx.updateTailResultContext();
  assert.match(elements.tailTaskConditions.textContent, /当时价格上限 ¥800/);
  assert.match(elements.tailTaskConditions.textContent, /当时起飞时段 08:00/);
  // Cancel button uses compact city names without airport codes.
  ctx.tailPlaceLabel = code => ({BJS: '北京 (BJS)', SHA: '上海 (SHA)'}[code] || code);
  elements.tailCancelBtn = {hidden: false, disabled: false, textContent: ''};
  ctx.updateTailCancelButton({job_id: 'a', status: 'running', payload: {origin: 'BJS', transfer: 'SHA'}});
  assert.match(elements.tailCancelBtn.textContent, /北京.*上海/);
  assert.ok(!elements.tailCancelBtn.textContent.includes('(BJS)'));
});

test('dual recovery separates failed providers from pending work and escapes provider names',async()=>{
  const {ctx,elements}=await ui();elements.tailJobSummary={innerHTML:''};
  assignTailState(ctx,{tailBusy:()=>false,tailJobStatusLabel:x=>x,renderTailJobCandidate:()=>'',providerLabel:x=>({ctrip:'携程',feizhu:'飞猪'}[x]||x),ACTIVE_TAIL_JOB_STATUSES:['running','queued','needs_verification']});
  loadFunctions(ctx,['renderTailBatchProgress']);
  const job={job_id:'batch',status:'paused',payload:{provider:'both'},progress:{saved:2,children:[
    {job_id:'c',provider:'ctrip',status:'failed',saved:1,payload:{provider:'ctrip'}},
    {job_id:'f',provider:'feizhu',status:'paused',saved:1,payload:{provider:'feizhu'}},
  ]}};
  ctx.renderTailBatchProgress(job,elements.tailJobSummary);
  let html=elements.tailJobSummary.innerHTML;
  assert.match(html,/class="primary compact" data-tail-action="retry-failed"/);
  assert.match(html,/class="ghost compact" data-tail-action="resume"/);
  assert.match(html,/重试携程/);assert.match(html,/继续未查项/);
  assert.match(html,/重试只运行失败平台；继续只处理未查项/);
  job.progress.children[0].provider='ctrip<img src=x>';
  ctx.renderTailBatchProgress(job,elements.tailJobSummary);
  assert.doesNotMatch(elements.tailJobSummary.innerHTML,/<img src=x>/);
  job.progress.children=[{job_id:'f',provider:'feizhu',status:'paused',saved:1,payload:{provider:'feizhu'},
    progress:{queue:{items:[{destination:'SZX',status:'pending'}]}}}];
  ctx.renderTailBatchProgress(job,elements.tailJobSummary);
  html=elements.tailJobSummary.innerHTML;
  assert.match(html,/class="primary compact" data-tail-action="resume"/);
  assert.doesNotMatch(html,/data-tail-action="retry-failed"/);
  job.status='finished';ctx.renderTailBatchProgress(job,elements.tailJobSummary);
  assert.doesNotMatch(elements.tailJobSummary.innerHTML,/data-tail-action="resume"/);
});

test('new search is secondary to an existing task and clearly distinguishes edited conditions',async()=>{
  const {ctx,elements}=await ui();const classes=new Set(),viewClasses=new Set();
  elements.tailRunBtn={classList:{toggle:(name,force)=>force?classes.add(name):classes.delete(name)}};
  elements.tailViewResultsBtn={classList:{toggle:(name,force)=>force?viewClasses.add(name):viewClasses.delete(name)}};
  elements.tailRunHint={};
  for (const id of ctx.tailFormFieldIds()) elements[id] ||= {value:''};
  elements.tailOriginInput.value='BJS';elements.tailTransferInput.value='SHA';
  elements.tailDateInput.value='2027-06-20';elements.tailProviderSelect.value='ctrip';
  elements.tailCabinSelect.value='economy';elements.tailPassengersInput.value='1';
  const payload={origin:'BJS',transfer:'SHA',departure_date:'2027-06-20',provider:'ctrip'};
  assignTailState(ctx,{tailResultView:'current',tailSelectedJobId:'paused',tailSelectedJob:{job_id:'paused',payload},
    tailBusy:()=>false,tailDiscoveryResults:[quote()]});
  ctx.updateTailRunAction();
  assert.equal(elements.tailRunBtn.textContent,'使用表单条件重新查询');
  assert.equal(classes.has('ghost'),true);assert.equal(classes.has('primary'),false);
  assert.equal(viewClasses.has('primary'),false);
  elements.tailDateInput.value='2027-06-21';
  ctx.tailState.form.touched=false;ctx.updateTailRunAction();
  assert.equal(elements.tailRunBtn.textContent,'使用新条件查询');
  ctx.tailState.form.touched=true;ctx.updateTailRunAction();
  assert.equal(elements.tailRunBtn.textContent,'使用新条件查询');
  assert.match(elements.tailRunHint.textContent,/原任务结果/);
  ctx.tailBusy=()=>true;ctx.updateTailRunAction();
  assert.equal(elements.tailRunBtn.textContent,'查询进行中');
  ctx.tailBusy=()=>false;ctx.tailState.results.view='history';ctx.updateTailRunAction();
  assert.match(elements.tailRunHint.textContent,/历史方案/);
  assert.equal(viewClasses.has('primary'),false);
  ctx.tailState.results.view='current';ctx.tailState.job.selected={job_id:'paused',payload,status:'finished'};ctx.updateTailRunAction();
  assert.equal(viewClasses.has('primary'),false);assert.equal(elements.tailViewResultsBtn.textContent,'查看方案 ↓');
  ctx.tailBusy=()=>true;ctx.updateTailRunAction();assert.equal(viewClasses.has('primary'),false);
  ctx.tailBusy=()=>false;ctx.tailState.results.view='history';ctx.updateTailRunAction();
  assert.match(elements.tailRunHint.textContent,/历史方案/);
  ctx.tailState.job.selectedId='';ctx.tailState.job.selected=null;ctx.tailState.results.view='current';ctx.updateTailRunAction();
  assert.equal(elements.tailRunBtn.textContent,'开始查询');assert.equal(classes.has('primary'),true);
});

test('empty summary distinguishes first use, filters, running, history and saved empty results',async()=>{
  const {ctx,elements}=await ui();elements.tailSummary={};
  assignTailState(ctx,{tailResultView:'current',tailSelectedJobId:'',tailResultsLoaded:true,activeTailJobId:''});
  loadFunctions(ctx,['renderTailSummary']);
  ctx.renderTailSummary([],[]);assert.equal(elements.tailSummary.textContent,'尚未开始查询');
  ctx.renderTailSummary([],[quote()]);assert.equal(elements.tailSummary.textContent,'当前筛选下暂无结果');
  ctx.tailState.job.selectedId='run';ctx.tailState.job.activeId='run';ctx.renderTailSummary([],[]);
  assert.match(elements.tailSummary.textContent,/查询进行中/);
  ctx.tailState.results.view='history';ctx.tailState.results.loaded=false;ctx.renderTailSummary([],[]);
  assert.match(elements.tailSummary.textContent,/正在读取/);
  ctx.tailState.results.loaded=true;ctx.renderTailSummary([],[]);
  assert.match(elements.tailSummary.textContent,/历史方案/);
  ctx.tailState.results.view='current';ctx.tailState.job.activeId='';ctx.renderTailSummary([],[]);
  assert.match(elements.tailSummary.textContent,/暂未保存/);assert.doesNotMatch(elements.tailSummary.textContent,/暂无命中/);
});

function loadFunctions() {}

test('review and expired filters are distinct and do not upgrade unknown data',async()=>{
  const {ctx,elements}=await ui();
  const rows=[quote(),quote({id:2,itinerary_key:'partial',validation:{status:'needs_review'}}),
    quote({id:3,itinerary_key:'old',expires_at:'2020-01-01'})];
  elements.tailTrustInput.value='review';
  assert.deepEqual(Array.from(ctx.prepareTailResults(rows),r=>r.id),[2]);
  elements.tailTrustInput.value='stale';
  assert.deepEqual(Array.from(ctx.prepareTailResults(rows),r=>r.id),[3]);
});

test('cards show explicit state, taxes and airport-change warnings without raw quality or confidence scores',async()=>{
  const {ctx}=await ui();
  const html=ctx.renderTailResultCard(quote({detail_quality:'complete',suitability:{airport_change:true}}),1);
  assert.match(html,/航段已核对/);
  assert.match(html,/税费未确认/);
  assert.match(html,/涉及换机场/);
  assert.doesNotMatch(html,/高可信|中可信|>complete</);
  assert.match(ctx.renderTailResultCard(quote({observed_at:'2020-01-01T00:00:00Z',expires_at:'2020-01-01'}),1),/检索 2020-01-01/);
});

test('empty states separate hidden results, first search, running and historical empty',async()=>{
  const {ctx,elements}=await ui();
  elements.tailMaxPriceInput.value='1'; ctx.renderTailResults([quote()]);
  assert.match(elements.tailResults.innerHTML,/被列表筛选隐藏/);
  elements.tailMaxPriceInput.value='';
  ctx.tailState.results.view='current';ctx.tailState.job.selectedId='';ctx.renderTailResults([]);
  assert.match(elements.tailResults.innerHTML,/先选择我要乘坐的行程/);
  ctx.tailState.job.selectedId='running';ctx.tailState.job.activeId='running';ctx.renderTailResults([]);
  assert.match(elements.tailResults.innerHTML,/正在查找/);
  ctx.tailState.results.view='history';ctx.renderTailResults([]);
  assert.match(elements.tailResults.innerHTML,/还没有已保存/);
});

test('manual candidates survive route/airline edits while newly excluded endpoints are unchecked',async()=>{
  const {ctx}=await ui();
  const boxes=[{value:'CAN',checked:true},{value:'SZX',checked:false},{value:'BJS',checked:true}];
  ctx.tailState.form.candidatesManual=true;
  const {elements}=arguments[0] || {};
  ctx.document.querySelectorAll=()=>boxes;
  ctx.document.getElementById=id=>({tailOriginInput:{value:'BJS'},tailTransferInput:{value:''},tailAirlineInput:{value:''}}[id]);
  assignTailState(ctx,{tailDefaultProfiles:{DEFAULT:['SZX','BJS']}});
  ctx.applyTailAirlineDefaults();
  assert.equal(boxes[0].checked,true);
  assert.equal(boxes[1].checked,false);
  assert.equal(boxes[2].checked,false);
  assert.equal(boxes[2].disabled,true);
  ctx.tailState.form.candidatesManual=false;ctx.applyTailAirlineDefaults();
  assert.equal(boxes[0].checked,false);assert.equal(boxes[1].checked,true);
});

test('platform-specific scope inputs hide labels on unsupported providers',async()=>{
  const {ctx,elements}=await ui();
  elements.tailFeizhuScopeInput={value:'open'};
  for (const id of ['tailSearchScopeInput','tailFeizhuScopeInput']) {
    elements[id].label={hidden:false};
    elements[id].closest=()=>elements[id].label;
  }
  elements.tailProviderSelect.value='ctrip';ctx.updateTailSearchScope();
  assert.equal(elements.tailSearchScopeInput.label.hidden,true);
  assert.equal(elements.tailFeizhuScopeInput.label.hidden,true);
});

test('disclosure state including explicitly closed sections survives replacement',async()=>{
  const {ctx}=await ui();
  let children=[{dataset:{disclosure:'quote-1'},open:true},{dataset:{disclosure:'quote-2'},open:false}];
  const container={_html:'old',querySelectorAll:q=>q.startsWith('details')?children:[],
    contains:()=>false,get innerHTML(){return this._html},
    set innerHTML(v){this._html=v;children=[{dataset:{disclosure:'quote-1'},open:false},{dataset:{disclosure:'quote-2'},open:true}]}};
  ctx.replaceTailMarkup(container,'new');
  assert.equal(children[0].open,true);
  assert.equal(children[1].open,false);
});

test('task result requests include explicit job scope and history requests do not',async()=>{
  const {ctx,elements}=await ui();const urls=[];
  elements.tailLoadMoreBtn={disabled:false};
  assignTailState(ctx,{tailResultRequest:0,tailResultOffset:0,tailHasMore:false,tailDiscoveryResults:[],
    tailResultView:'current',tailSelectedJobId:'a/b',updateTailPagination:()=>{},updateTailDateFilter:()=>{},
    renderTailResults:()=>{},showTailError:()=>{}});
  ctx.fetch=async url=>{urls.push(url);return {ok:true,status:200,json:async()=>({results:[quote()],has_more:false,next_offset:1})};};
  await ctx.fetchTailResults();
  assert.match(urls[0],/job_id=a%2Fb/);
  ctx.tailState.results.view='history';await ctx.fetchTailResults();
  assert.doesNotMatch(urls[1],/job_id/);
});

test('a delayed response from a previous tab cannot overwrite the new context',async()=>{
  const {ctx,elements}=await ui();elements.tailLoadMoreBtn={disabled:false};
  let release;
  assignTailState(ctx,{tailResultRequest:0,tailResultOffset:0,tailHasMore:false,tailDiscoveryResults:[],
    tailResultView:'current',tailSelectedJobId:'a',updateTailPagination:()=>{},updateTailDateFilter:()=>{},
    renderTailResults:()=>{},showTailError:()=>{}});
  ctx.fetch=url=>new Promise(resolve=>{release=body=>resolve({ok:true,status:200,json:async()=>body})});
  const old=ctx.fetchTailResults();
  const releaseOld=release;
  ctx.tailState.results.view='history';
  const newer=ctx.fetchTailResults();
  release({results:[quote({id:9})],next_offset:1});await newer;
  releaseOld({results:[quote({id:1})],next_offset:1});await old;
  assert.deepEqual(Array.from(ctx.tailState.results.items,r=>r.id),[9]);
});

test('failed polling retains active identity, prevents duplicate starts, and backs off',async()=>{
  const {ctx,elements}=await ui();elements.tailConnectionStatus={};
  const timers=[];let busyUpdates=0;
  assignTailState(ctx,{activeTailJobId:'running',activeTailJobTimer:null,tailPollFailures:0,tailConnectionUnknown:false,
    setTimeout:(fn,delay)=>{timers.push({fn,delay});return timers.length},
    clearTimeout:()=>{},updateTailBusyControls:()=>{busyUpdates++}});
  ctx.fetch=async()=>{throw new Error('offline')};
  loadFunctions(ctx,['pollTailDiscoveryJob','tailBusy']);ctx.tailState.connection.submitting=false;
  ctx.pollTailDiscoveryJob('running',true);
  await timers[0].fn();
  assert.equal(ctx.tailState.job.activeId,'running');assert.equal(ctx.tailState.connection.unknown,true);
  assert.equal(ctx.tailBusy(),true);assert.equal(elements.tailRunBtn.disabled,true);
  assert.equal(timers.at(-1).delay,2000);assert.match(elements.tailConnectionStatus.textContent,/后台状态待确认/);
});

test('running polling refreshes saved results before task completion; quote failure does not stop job',async()=>{
  const {ctx,elements}=await ui();elements.tailConnectionStatus={};
  const timers=[];let resultCalls=0;
  assignTailState(ctx,{activeTailJobId:'running',activeTailJobTimer:null,tailSelectedJobId:'running',tailResultView:'current',
    tailPollFailures:0,tailConnectionUnknown:false,ACTIVE_TAIL_JOB_STATUSES:['queued','running','needs_verification'],
    setTimeout:(fn,delay)=>{timers.push({fn,delay});return timers.length},clearTimeout:()=>{},
    renderTailJobProgress:()=>{},updateTailCancelButton:()=>{},updateTailBusyControls:()=>{},
    fetchTailResults:async()=>{resultCalls++;throw new Error('results offline')},fetchTailJobs:async()=>{}});
  ctx.fetch=async url=>{
    if (url.includes('/results')) { resultCalls++; throw new Error('results offline'); }
    return {ok:true,status:200,json:async()=>url.includes('/jobs/running')?{job_id:'running',status:'running'}:{jobs:[]}};
  };
  loadFunctions(ctx,['pollTailDiscoveryJob']);
  ctx.pollTailDiscoveryJob('running',true);await timers[0].fn();
  assert.equal(resultCalls,1);assert.equal(ctx.tailState.job.activeId,'running');
  assert.equal(ctx.tailState.connection.unknown,false);assert.equal(timers.filter(t=>t.delay!==15000).length,2);
});

test('superseded poll tick cannot overwrite completion or schedule extra chains',async()=>{
  const {ctx,elements}=await ui();elements.tailConnectionStatus={hidden:true,textContent:''};
  const timers=[];let jobCalls=0,releaseFirst;
  assignTailState(ctx,{activeTailJobId:'j1',activeTailJobTimer:null,tailSelectedJobId:'j1',tailResultView:'current',
    tailPollFailures:0,tailConnectionUnknown:false,setTimeout:(fn,delay)=>{timers.push({fn,delay});return timers.length},
    clearTimeout:()=>{},renderTailJobProgress:()=>{},renderTailActiveRunBanner:()=>{},updateTailCancelButton:()=>{},
    updateTailBusyControls:()=>{},fetchTailResults:async()=>{},fetchTailJobs:async()=>{},showTailError:()=>{}});
  ctx.tailState.job.pollSeq=0;ctx.tailState.job.activeSnapshot=null;
  ctx.fetch=async url=>{
    if (String(url).includes('/jobs/j1')) {
      jobCalls++;
      if (jobCalls===1) return new Promise(r=>{releaseFirst=()=>r({ok:true,status:200,json:async()=>({job_id:'j1',status:'running',progress:{attempted:2}})})});
      return {ok:true,status:200,json:async()=>({job_id:'j1',status:'finished',progress:{attempted:4}})};
    }
    return {ok:true,status:200,json:async()=>({jobs:[]})};
  };
  ctx.pollTailDiscoveryJob('j1',true);
  const t1=timers.find(t=>t.delay===0);
  const p1=t1.fn();
  ctx.pollTailDiscoveryJob('j1',true);
  const t2=timers.filter(t=>t.delay===0).pop();
  await t2.fn();
  assert.equal(ctx.tailState.job.activeId,'');
  assert.equal(ctx.tailState.job.activeSnapshot,null);
  releaseFirst();
  await p1;
  assert.equal(ctx.tailState.job.activeId,'');
  assert.equal(ctx.tailState.job.activeSnapshot,null);
  assert.equal(timers.filter(t=>t.delay===0||t.delay===3000).length,2,'stale tick must not schedule a third poll chain');
});

test('starting or resuming job polling never touches conditions editor open state', () => {
  const src = fs.readFileSync(path.join(staticDir, 'app/tail_jobs.js'), 'utf8');
  const start = src.indexOf('export function startTailJobPolling');
  const end = src.indexOf('export async function handleTailJobAction', start);
  assert.ok(start >= 0 && end > start);
  assert.doesNotMatch(src.slice(start, end), /tailQueryEditor/);
});

test('404 is distinguished from temporary disconnect and releases vanished job',async()=>{
  const {ctx,elements}=await ui();elements.tailConnectionStatus={};let timer;
  assignTailState(ctx,{activeTailJobId:'gone',activeTailJobTimer:null,tailPollFailures:0,
    setTimeout:fn=>{timer=fn},clearTimeout:()=>{},updateTailCancelButton:()=>{}});
  ctx.fetch=async()=>({ok:false,status:404,json:async()=>({detail:'missing'})});
  loadFunctions(ctx,['pollTailDiscoveryJob']);
  ctx.pollTailDiscoveryJob('gone',true);await timer();
  assert.equal(ctx.tailState.job.activeId,'');assert.equal(ctx.tailState.connection.unknown,false);
  assert.match(elements.tailConnectionStatus.textContent,/找不到此任务/);
});

test('completed jobs do not offer meaningless resume and failed jobs get targeted retry',async()=>{
  const {ctx,elements}=await ui();elements.tailJobSummary={innerHTML:''};
  assignTailState(ctx,{tailBusy:()=>false,tailJobStatusLabel:x=>x,renderTailJobCandidate:()=>'',providerLabel:x=>({ctrip:'携程',feizhu:'飞猪'}[x]||x),ACTIVE_TAIL_JOB_STATUSES:['running','queued']});
  loadFunctions(ctx,['renderTailJobProgress']);
  ctx.renderTailJobProgress({job_id:'done',status:'finished',progress:{saved:3}});
  assert.doesNotMatch(elements.tailJobSummary.innerHTML,/data-tail-action="resume"/);
  assert.match(elements.tailJobSummary.innerHTML,/重新查价/);
  assert.ok(elements.tailJobSummary.innerHTML.indexOf('<details') <
    elements.tailJobSummary.innerHTML.indexOf('data-tail-action="explore"'),
    'secondary completed-task operations are collapsed');
  assert.match(elements.tailJobSummary.innerHTML,/重新查询此任务/);
  ctx.renderTailJobProgress({job_id:'bad',status:'failed',progress:{failed:2}});
  assert.match(elements.tailJobSummary.innerHTML,/data-tail-action="retry-failed"/);
  assert.ok(elements.tailJobSummary.innerHTML.indexOf('data-tail-action="retry-failed"') <
    elements.tailJobSummary.innerHTML.indexOf('<details'),
    'failure recovery must remain visible');
});

test('lost POST response locks competing actions and reconciles rather than resubmitting',async()=>{
  const {ctx,elements}=await ui();elements.tailConnectionStatus={};const timers=[];let posts=0;
  assignTailState(ctx,{tailSubmitting:false,tailConnectionUnknown:false,
    fetch:async()=>{posts++;throw new Error('connection lost')},
    setTimeout:(fn,delay)=>{timers.push({fn,delay});return timers.length},clearTimeout:()=>{},
    initializeTailWorkspace:async()=>{}});
  loadFunctions(ctx,['tailPostJob','tailBusy']);
  await assert.rejects(ctx.tailPostJob('/api/tail-discovery/run'),/connection lost/);
  assert.equal(posts,1);assert.equal(ctx.tailState.connection.submitting,false);
  assert.equal(ctx.tailState.connection.unknown,true);assert.equal(ctx.tailBusy(),true);
  assert.equal(timers[1].delay,3500);
  assert.match(elements.tailConnectionStatus.textContent,/不会自动重复提交/);
});

test('authoritative input rejection does not trap the form in an unknown state',async()=>{
  const {ctx,elements}=await ui();elements.tailConnectionStatus={};let scheduled=0;
  assignTailState(ctx,{tailSubmitting:false,tailConnectionUnknown:false,
    fetch:async()=>({ok:false,json:async()=>({detail:'bad input'})}),
    setTimeout:()=>{scheduled++;return 1},clearTimeout:()=>{}});
  loadFunctions(ctx,['tailPostJob','tailBusy']);
  await assert.rejects(ctx.tailPostJob('/api/tail-discovery/run'),/bad input/);
  assert.equal(ctx.tailBusy(),false);assert.equal(scheduled,1); // timeout only; no reconciliation needed.
});

test('refresh preserves paginated depth and append removes duplicate IDs',async()=>{
  const {ctx,elements}=await ui();elements.tailLoadMoreBtn={disabled:false};
  const calls=[];
  assignTailState(ctx,{tailResultRequest:0,tailResultOffset:400,tailHasMore:true,tailDiscoveryResults:[],
    tailResultView:'current',tailSelectedJobId:'a',updateTailPagination:()=>{},updateTailDateFilter:()=>{},
    renderTailResults:()=>{},showTailError:()=>{}});
  let pageTwo=false;
  ctx.fetch=globalThis.fetch=async url=>{
    const offset=Number(new URL('http://local'+url).searchParams.get('offset'));
    const body=pageTwo?{results:[quote({id:201}),quote({id:401})],has_more:false,next_offset:402}
      :(calls.push(offset),{results:[quote({id:offset+1})],has_more:true,next_offset:offset+200});
    return {ok:true,status:200,json:async()=>body};
  };
  await ctx.fetchTailResults({background:true});
  assert.deepEqual(calls,[0,200]);assert.equal(ctx.tailState.results.items.length,2);
  pageTwo=true;
  await ctx.fetchTailResults({append:true});
  assert.deepEqual(Array.from(ctx.tailState.results.items,r=>r.id),[1,201,401]);
});

test('saved conditions use a fixed allowlist and ignore credential-like fields',async()=>{
  const {ctx,elements}=await ui();
  for (const id of ctx.tailFormFieldIds()) elements[id] ||= {value:''};
  elements.tailOriginInput={value:'BJS'};elements.tailCandidateProfileSelect={value:''};
  let saved;
  const canBox={value:'CAN',checked:true};
  ctx.document.querySelectorAll=sel=>sel.includes(':checked')?[canBox]:[canBox];
  assignTailState(ctx,{tailCandidatesManual:true,tailCandidateProfileOverride:'',tailSavedCandidates:null,
    localStorage:{setItem:(key,value)=>{saved=JSON.parse(value)},
      getItem:()=>JSON.stringify({fields:{tailOriginInput:'SHA',api_key:'not-a-credential',tailQueryMaxPriceInput:'800',
        tailDepartureTimeStartInput:'08:00',tailFilterScopeInput:'all_legs',tailAirlineInput:'XX',tailAirlineSelect:'CA'},
        manual:true,candidates:['SZX']})}});
  globalThis.localStorage=ctx.localStorage;
  loadFunctions(ctx,['tailFormFieldIds','saveTailForm','restoreTailForm']);
  ctx.saveTailForm();assert.equal(saved.fields.tailOriginInput,'BJS');
  assert.equal(saved.fields.api_key,undefined);
  ctx.restoreTailForm();assert.equal(elements.tailOriginInput.value,'SHA');
  assert.equal(elements.tailQueryMaxPriceInput.value,'');
  assert.equal(elements.tailDepartureTimeStartInput.value,'');
  assert.equal(elements.tailFilterScopeInput.value,'first_leg');
  assert.equal(elements.tailAirlineSelect.value,'CA');
  assert.equal(elements.tailAirlineInput.value,'CA');
  assert.equal(ctx.tailState.form.candidatesManual,true);
  assert.deepEqual(Array.from(ctx.tailState.form.savedCandidates),['SZX']);
});

test('buildTailQueryPayload pins retired filters to defaults and reads airline from select',async()=>{
  const {ctx,elements}=await ui();
  for (const id of ctx.tailFormFieldIds()) elements[id] ||= {value:''};
  Object.assign(elements.tailOriginInput,{value:'BJS'});
  elements.tailTransferInput.value='SHA';elements.tailDateInput.value='2099-06-20';
  elements.tailCabinSelect.value='economy';elements.tailPassengersInput.value='2';
  elements.tailAirlineSelect.value='MU';elements.tailAirlineInput.value='XX';
  elements.tailSearchScopeInput.value='candidates';elements.tailFilterScopeInput.value='all_legs';
  elements.tailQueryMaxPriceInput.value='800';elements.tailDepartureTimeStartInput.value='08:00';
  elements.tailDepartureTimeEndInput.value='20:00';
  ctx.document.querySelectorAll=sel=>sel.includes(':checked')?[{value:'CAN'}]:[{value:'CAN'}];
  const payload=ctx.buildTailQueryPayload();
  assert.equal(payload.max_price,null);
  assert.equal(payload.departure_time_start,'');
  assert.equal(payload.departure_time_end,'');
  assert.equal(payload.filter_scope,'first_leg');
  assert.equal(payload.preferred_airlines,'MU');
  assert.equal(payload.passengers,2);
});

test('refresh does not silently clear a date filter absent from the latest batch',async()=>{
  const {ctx,elements}=await ui();
  elements.tailDateFilter.value='2027-06-21';
  loadFunctions(ctx,['updateTailDateFilter']);
  ctx.updateTailDateFilter([quote()]);
  assert.equal(elements.tailDateFilter.value,'2027-06-21');
  assert.match(elements.tailDateFilter.innerHTML,/2027-06-21/);
});

test('tail errors preserve the page message and show a non-navigating warning toast',async()=>{
  const {ctx,elements}=await ui();elements.tailActionError={hidden:true};
  const notices=[];
  assignTailState(ctx,{notifyComplete:(message,options)=>notices.push({message,options})});
  loadFunctions(ctx,['showTailError']);
  ctx.showTailError('模拟复核失败');
  assert.equal(elements.tailActionError.textContent,'模拟复核失败');
  assert.equal(elements.tailActionError.hidden,false);
  assert.equal(notices.length,1);
  assert.equal(notices[0].message,'模拟复核失败');
  assert.equal(notices[0].options.kind,'warning');
  assert.equal(notices[0].options.durationMs,5200);
  ctx.showTailError('');
  assert.equal(elements.tailActionError.hidden,true);
  assert.equal(notices.length,1);
});

test('empty tail summary is visually hidden to avoid duplicate empty-state boxes', async () => {
  const {ctx, elements} = await ui();
  ctx.tailState.results.view = 'current';
  ctx.tailState.job.selectedId = '';
  ctx.renderTailResults([]);
  assert.equal(elements.tailSummary.hidden, true);
  assert.equal(elements.tailSummary.textContent, '尚未开始查询');
  ctx.renderTailResults([quote({fetched_at: '2099-01-01T00:00:00Z', expires_at: '2099-01-02T00:00:00Z'})]);
  assert.equal(elements.tailSummary.hidden, true);
  elements.tailMaxPriceInput.value = '750';
  ctx.renderTailResults([quote()]);
  assert.equal(elements.tailSummary.hidden, false);
  elements.tailMaxPriceInput.value = '';
});


test('next Friday preset always lands on next calendar week Friday across all weekdays', async () => {
  const {ctx} = await ui();
  const expected = '2027-06-25';
  const bases = [
    new Date(2027, 5, 14), new Date(2027, 5, 15), new Date(2027, 5, 16),
    new Date(2027, 5, 17), new Date(2027, 5, 18), new Date(2027, 5, 19), new Date(2027, 5, 20),
  ];
  for (const base of bases) {
    assert.equal(ctx.tailQuickDateValue('weekend', base), expected);
    assert.notEqual(ctx.tailQuickDateValue('weekend', base), ctx.tailQuickDateValue('1', base));
    assert.notEqual(ctx.tailQuickDateValue('weekend', base), ctx.tailQuickDateValue('2', base));
  }
});

test('airline recommendation uses two-letter airline codes and restores manual flag accurately', async () => {
  const {ctx, elements} = await ui();
  assignTailState(ctx, {
    tailDefaultProfiles: {
      DEFAULT: ['CAN', 'CTU', 'KMG'],
      CA: ['CAN', 'CTU', 'KMG', 'SZX', 'XMN', 'TAO'],
      MU: ['CAN', 'NKG'],
    },
    tailCandidatesManual: false,
    tailCandidateProfileOverride: '',
  });
  assert.deepEqual(Array.from(ctx.tailDefaultCodesForAirlines('CA')), ['CAN', 'CTU', 'KMG', 'SZX', 'XMN', 'TAO']);
  assert.deepEqual(Array.from(ctx.tailDefaultCodesForAirlines('MU')), ['CAN', 'NKG']);
  assert.deepEqual(Array.from(ctx.tailDefaultCodesForAirlines('ZH')), ['CAN', 'CTU', 'KMG']);
  assert.deepEqual(Array.from(ctx.tailDefaultCodesForAirlines('')), ['CAN', 'CTU', 'KMG']);

  const ids = ['tailOriginInput','tailTransferInput','tailDateInput','tailProviderSelect','tailFeizhuScopeInput',
    'tailCabinSelect','tailPassengersInput','tailSearchScopeInput','tailCandidateProfileSelect','tailModeInput',
    'tailAirlineInput','tailFilterScopeInput','tailQueryMaxPriceInput','tailDepartureTimeStartInput','tailDepartureTimeEndInput'];
  for (const id of ids) if (!elements[id]) elements[id] = {value: ''};
  elements.tailOriginInput.value = 'BJS';
  elements.tailTransferInput.value = 'SHA';
  elements.tailDateInput.value = '2099-06-20';
  elements.tailAirlineSelect = {value: 'CA', options: [{value: ''}, {value: 'CA'}]};
  elements.tailCandidateProfileSelect = {value: ''};
  const boxes = ['CAN', 'CTU', 'KMG', 'SZX', 'XMN', 'TAO'].map(value => ({value, checked: true, disabled: false}));
  ctx.document.querySelectorAll = sel => sel.includes('#tailCandidateList')
    ? (sel.includes(':checked') ? boxes.filter(b => b.checked) : boxes) : [];
  ctx.tailState.job.selectedId = 'job-auto';
  ctx.tailState.job.selected = {job_id: 'job-auto', payload: {
    origin: 'BJS', transfer: 'SHA', departure_date: '2099-06-20', provider: 'ctrip', preferred_airlines: ['CA'],
    search_scope: 'candidates', candidates: ['CAN', 'CTU', 'KMG', 'SZX', 'XMN', 'TAO'], candidate_profile: '',
  }};
  ctx.loadSelectedTailJobConditions({openEditor: false});
  assert.equal(ctx.tailState.form.candidatesManual, false);
  assert.equal(elements.tailCandidateProfileSelect.value, '');
  assert.equal(ctx.tailState.form.savedCandidates, null);
  assert.ok(boxes.every(b => b.checked));

  ctx.tailState.job.selectedId = 'job-custom';
  ctx.tailState.job.selected = {job_id: 'job-custom', payload: {
    ...ctx.tailState.job.selected.payload, candidates: ['CAN'], candidate_profile: '',
  }};
  ctx.loadSelectedTailJobConditions({openEditor: false});
  assert.equal(ctx.tailState.form.candidatesManual, true);
  assert.deepEqual(Array.from(ctx.tailState.form.savedCandidates), ['CAN']);
  assert.deepEqual(boxes.map(b => b.checked), [true, false, false, false, false, false]);
});

test('stopped candidates hide raw enums, progress text is localized and history runs are distinguishable', async () => {
  const {ctx} = await ui();
  const candHtml = ctx.renderTailJobCandidate({destination: 'CAN', status: 'cancelled_before_query', phase: 'cancelled_before_query'});
  assert.match(candHtml, /未查询（已停止）/);
  assert.doesNotMatch(candHtml, /<small/);
  assert.equal(ctx.tailProgressMessageText('任务结束：cancelled'), '任务结束：已手动停止，已保存的结果保留');
  assert.doesNotMatch(ctx.tailProgressMessageText('任务结束：time_budget'), /time_budget/);
  assert.equal(ctx.tailQueryCountText({payload: {provider: 'both', candidates: ['A','B','C','D','E','F']}, progress: {attempted: 7, total: null}, result: null}).includes('/ 6'), false);
  assert.equal(ctx.tailHistoryResultState({status: 'finished', progress: {saved: 3, failed: 1}, result: {saved: 3}}).tone, 'warn');

  const run1 = {job_id: 'r1', status: 'finished', created_at: '2027-06-20T08:00:01Z',
    payload: {origin: 'BJS', transfer: 'SHA', departure_date: '2099-06-20', provider: 'ctrip', passengers: 1, candidates: ['CAN','SZX','KMG']},
    progress: {saved: 3, attempted: 3, total: 3, failed: 1}, result: {saved: 3, newly_saved: 3}, checkpoint_saved: 4};
  const run2 = {job_id: 'r2', status: 'finished', created_at: '2027-06-20T08:00:06Z',
    payload: run1.payload,
    progress: {saved: 4, attempted: 1, total: 1, failed: 0}, result: {saved: 4, newly_saved: 1}, checkpoint_saved: 4};
  const sum1 = ctx.renderTailHistoryJob(run1).match(/<summary[\s\S]*?<\/summary>/)[0];
  const sum2 = ctx.renderTailHistoryJob(run2).match(/<summary[\s\S]*?<\/summary>/)[0];
  assert.notEqual(sum1, sum2);
  assert.match(sum1, /部分完成 · 保存 3 条/);
  assert.match(sum2, /有报价 · 保存 4 条/);
  assert.match(sum1, /本次新增 3 条/);
  assert.match(sum2, /本次新增 1 条/);
});

test('candidate select-filtered button counts only selectable cities', async () => {
  const {ctx} = await ui();
  const search = {value: '上海'};
  const labels = [{textContent: '上海 SHA', hidden: false, querySelector: () => ({disabled: true})}];
  const btn = {textContent: '', disabled: false, title: ''};
  const emptyHint = {hidden: true, textContent: ''};
  ctx.document.getElementById = id => ({tailCandidateSearch: search, tailCandidateList: {appendChild() {}}, tailCandidateEmptyHint: emptyHint}[id] || null);
  ctx.document.querySelectorAll = sel => sel.includes('#tailCandidateList label') ? labels : [];
  ctx.document.querySelector = sel => sel.includes("[data-candidates='all']") ? btn : null;
  ctx.filterTailCandidateList();
  assert.equal(btn.disabled, true);
  assert.match(btn.textContent, /已排除/);
  assert.equal(emptyHint.hidden, true);
});


test('candidate summary syncs profile select display to CUSTOM when manually edited', async () => {
  const {ctx} = await ui();
  const profileSelect = {value: ''};
  ctx.document.getElementById = (id) => {
    if (id === 'tailCandidateProfileSelect') return profileSelect;
    if (id === 'tailCandidateSummary') return {textContent: ''};
    if (id === 'tailOriginInput') return {value: 'BJS'};
    if (id === 'tailTransferInput') return {value: 'SHA'};
    return null;
  };
  ctx.document.querySelectorAll = (sel) => sel.includes(':checked') ? [{value: 'CAN'}] : [];
  ctx.tailState.form.candidateProfileOverride = '';
  ctx.tailState.form.candidatesManual = true;
  ctx.tailState.form.candidateNames = {CAN: '广州'};
  ctx.updateTailCandidateSummary();
  assert.equal(profileSelect.value, 'CUSTOM');
  ctx.tailState.form.candidatesManual = false;
  ctx.tailState.form.candidateProfileOverride = 'ALL_DOMESTIC';
  ctx.updateTailCandidateSummary();
  assert.equal(profileSelect.value, 'ALL_DOMESTIC');
});
