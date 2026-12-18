const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

function dashboard() {
  const elements = new Map();
  const element = () => ({
    open:false, focused:false, animations:[],
    showModal() { this.open=true; }, close() { this.open=false; }, focus() { this.focused=true; },
    animate(frames) { this.animations.push(frames); },
    children: [], textContent: '', value: '', handlers: {}, dataset:{}, attributes:{},
    toggleAttribute(key,on) { if (on) this.attributes[key] = ""; else delete this.attributes[key]; },
    setAttribute(key,value) { this.attributes[key] = String(value); },
    removeAttribute(key) { delete this.attributes[key]; },
    set innerHTML(value) { this.children = []; this.html = value; },
    get innerHTML() { return this.html || ''; },
    addEventListener(name, handler) { this.handlers[name] = handler; },
    style: { setProperty(key, value) { this[key] = value; } },
    appendChild(child) { this.children.push(child); },
    get firstElementChild() { return this.children[0]; },
    removeChild(child) { this.children.splice(this.children.indexOf(child), 1); },
    replaceChildren() { this.children = []; },
  });
  const charts = [];
  const context = vm.createContext({
    performance, localStorage: { getItem: () => null },
    setTimeout: () => 1, clearTimeout: () => {},
    document: {
      getElementById(id) {
        if (!elements.has(id)) elements.set(id, element());
        return elements.get(id);
      },
      createElement: element,
      createElementNS(ns, tag) { return {...element(), tag}; },
      querySelectorAll: () => [],
    },
    charts,
  });
  const source = fs.readFileSync(path.join(__dirname, '../server/static/app.js'), 'utf8');
  // Exercise the render functions with a mocked DOM. This harness excludes application startup.
  vm.runInContext(source.slice(0, source.lastIndexOf('boot().catch')), context);
  vm.runInContext(`
    const paintCellBars = drawBarChart;
    drawBarChart = (canvas, values, options) => charts.push({values, options});
    markVoltageFreshness = () => {};
    markHeatmapFreshness = () => {};
    drawHeatmap = () => {};
  `, context);
  const run = (snapshot, code = 'render(snapshot)') => {
    context.snapshot = snapshot;
    vm.runInContext(code, context);
  };
  return { context, run, elements, charts };
}

function snapshot() {
  const at = new Date().toISOString();
  return {
    connection: { connected: true },
    telemetry: { ISHN: [0, -1.23], IINS: [0, -1.25] },
    updated_at: { ISHN: at, CFRESH: at, IINS: at, IFRESH: at },
    derived: { shunts: [
      { cumulative_amps: 0, cumulative_fresh: true, instant_amps: 0, instant_fresh: true },
      { cumulative_amps: -1.23, cumulative_fresh: true, instant_amps: -1.25, instant_fresh: true },
    ] },
  };
}

function plotReadout(view, row, column) {
  const select = view.context.document.getElementById('currentStream');
  const before = select.value;
  select.value = column === 2 ? 'instant' : 'cumulative';
  vm.runInContext('renderCurrent(state.latest)', view.context);
  const description = view.elements.get('currentChart').attributes['aria-label'];
  const match = description.match(new RegExp('Shunt ' + (row+1) + ', (.*?)(?=\\. Shunt |\\.$)'));
  const result = column === 0 ? 'Shunt '+(row+1) : match[1];
  select.value = before;
  vm.runInContext('renderCurrent(state.latest)', view.context);
  return result;
}

function currentChart(view) {
  const labels = Array.from({length:8}, (_, i) => plotReadout(view,i,1));
  return {values:labels.map(text => text === 'Unavailable' ? null : parseFloat(text)),
    options:{held:labels.map(text => text.includes('held'))}};
}

test('fresh signed and zero readings render consistently; absent shunts stay unavailable', () => {
  const view = dashboard();
  view.run(snapshot());
  assert.deepEqual(Array.from(currentChart(view).values), [0, -1.23, null, null, null, null, null, null]);
  assert.equal(plotReadout(view, 0, 1), '0.000 A · live');
  assert.equal(plotReadout(view, 1, 1), '-1.230 A · live');
  assert.equal(plotReadout(view, 1, 2), '-1.250 A · live');
  assert.equal(plotReadout(view, 7, 1), 'Unavailable');
});

test('fresh instantaneous frames do not restore stale cumulative current', () => {
  const view = dashboard();
  const data = snapshot();
  data.derived.shunts[1].cumulative_fresh = false;
  view.run(data);
  assert.equal(currentChart(view).values[1], null);
  assert.equal(plotReadout(view, 1, 1), 'Unavailable');
  assert.equal(plotReadout(view, 1, 2), '-1.250 A · live');
});

test('receipt timeout holds plot values; disconnect clears both', () => {
  for (const expiredKey of ['ISHN', 'CFRESH', 'IINS', 'IFRESH', 'disconnect']) {
    const view = dashboard();
    const data = snapshot();
    view.run(data);
    if (expiredKey === 'disconnect') data.connection.connected = false;
    else data.updated_at[expiredKey] = new Date(Date.now() - 3100).toISOString();
    view.run(data, 'refreshAgeChips()');
    const cumulativeStale = ['ISHN', 'CFRESH'].includes(expiredKey);
    const instantStale = ['IINS', 'IFRESH'].includes(expiredKey);
    assert.equal(currentChart(view).values[1], expiredKey === 'disconnect' ? null : -1.23);
    assert.equal(vm.runInContext('currentReadings(state.latest)[1].cumulative', view.context), cumulativeStale || expiredKey === 'disconnect' ? null : -1.23);
    if (expiredKey === 'disconnect') {
      assert.equal(plotReadout(view, 1, 1), 'Unavailable');
      assert.equal(plotReadout(view, 1, 2), 'Unavailable');
    } else {
      assert.match(plotReadout(view, 1, 1), cumulativeStale ? /held/ : /live/);
      assert.match(plotReadout(view, 1, 2), instantStale ? /held/ : /live/);
    }
  }
});

test('malformed telemetry cannot crash rendering or claim freshness/trust', () => {
  const view = dashboard();
  const data = snapshot();
  data.telemetry = { ISHN: true, IINS: 'bad', TEMP: 'bad', PSOC: NaN, ICLK: null, SVAL: null };
  data.updated_at.CFRESH = 'bad date';
  data.derived.shunts[0] = { cumulative_amps: Infinity, cumulative_fresh: true, instant_amps: 'oops', instant_fresh: true };
  data.derived.shunts[1].instant_fresh = '1';
  view.run(data);
  assert.equal(currentChart(view).values[0], null);
  assert.equal(plotReadout(view, 0, 2), 'Unavailable');
  assert.equal(plotReadout(view, 1, 2), 'Unavailable');
  assert.equal(view.elements.get('ICLK').style.color, 'var(--muted)');
  assert.equal(view.elements.get('svalChip').textContent, 'Unavailable');
  assert.equal(view.elements.get('socRing').style['--soc-fill'], '0%');
  data.derived.shunts = 'bad';
  view.run(data);
  assert.equal(plotReadout(view, 0, 1), 'Unavailable');
});

test('missing or future receipt timestamps do not imply fresh readings', () => {
  const view = dashboard();
  for (const at of [undefined, 'invalid', new Date(Date.now() + 60000).toISOString()]) {
    const data = snapshot();
    data.updated_at.ISHN = at;
    view.run(data);
    assert.equal(currentChart(view).values[1], null);
    assert.equal(plotReadout(view, 1, 1), 'Unavailable');
  }
});

test('cell detail identifiers and voltages match the fresh chart extrema from C1 through C16', () => {
  const view = dashboard(), data = snapshot();
  data.connection.verified = true; data.updated_at.VCEL = new Date().toISOString();
  data.derived.cells = Array.from({length:16}, (_, i) => ({index:i+1, millivolts:3330, stale:false}));
  data.derived.cells[0].millivolts = 3324;
  data.derived.cells[15].millivolts = 3337;
  Object.assign(data.telemetry, {VCLV:3.324, VCLN:0, VCHV:3.337, VCHN:15});
  view.run(data);
  const text = id => view.elements.get(id).textContent;
  assert.equal(text('VCLN'), 'C1'); assert.equal(text('VCLV'), '3.324 V');
  assert.equal(text('VCHN'), 'C16'); assert.equal(text('VCHV'), '3.337 V');
  assert.equal(text('cellExtremes'), 'Min C1 3324 mV | Max C16 3337 mV');
  data.derived.cells[0].stale = data.derived.cells[15].stale = true;
  data.derived.cells[12].millivolts = 3325;
  data.derived.cells[6].millivolts = 3336;
  view.run(data);
  assert.equal(text('VCLN'), 'C13'); assert.equal(text('VCLV'), '3.325 V');
  assert.equal(text('VCHN'), 'C7'); assert.equal(text('VCHV'), '3.336 V');
  assert.equal(text('cellExtremes'), 'Min C13 3325 mV | Max C7 3336 mV');
});

test('absent cells and firmware temperature placeholders are unavailable', () => {
  const view = dashboard(), data = snapshot();
  Object.assign(data.telemetry, {VCLV:0, VCHV:0, VCLN:0, VCHN:0, TCLT:0, TCHT:0, TCLN:0, TCHN:0});
  data.derived.cells = Array.from({length:16}, (_, index) => ({index:index+1, millivolts:0, stale:true}));
  data.updated_at.VCEL = new Date().toISOString();
  view.run(data);
  for (const id of ['VCLV', 'VCHV', 'TCLT', 'TCHT']) assert.equal(view.elements.get(id).textContent, 'Unavailable');
  for (const id of ['VCLN', 'VCHN', 'TCLN', 'TCHN']) assert.equal(view.elements.get(id).textContent, '--');
  assert.equal(view.elements.get('voltageAge').textContent, 'No valid cells');
  view.run(data, 'refreshAgeChips()');
  assert.equal(view.elements.get('voltageAge').textContent, 'No valid cells');
});

test('disconnect remains usable under quarantine and shows backend progress truthfully', async () => {
  const view=dashboard(), data=snapshot();
  data.command_control={server_polling:true, writes_paused:true};
  view.run(data);
  vm.runInContext('state.auth={authenticated:true, role:"operator"}; applyPermissions()',view.context);
  assert.equal(view.elements.get('disconnect').disabled,false);
  const closing={...data, connection:{connected:true, disconnecting:true}};
  view.context.mockRequest=async () => closing;
  vm.runInContext('api=(route, options)=>mockRequest(route,options)',view.context);
  await vm.runInContext('changeSerialConnection("disconnect")',view.context);
  assert.match(view.elements.get('connectionBadge').textContent,/Not Connected/);
  assert.equal(vm.runInContext('state.connectionBusy',view.context),false);
  assert.equal(view.elements.get('disconnect').disabled,false);
  view.run({...data, connection:{connected:false, disconnecting:false}});
  assert.equal(view.elements.get('connectionBadge').textContent,'Not Connected');
  assert.equal(vm.runInContext('state.bnode.disconnecting',view.context),false);
});

test('disconnect errors reset local flags and survive subsequent telemetry renders', async () => {
  const view=dashboard(), data=snapshot();
  data.command_control={server_polling:true, writes_paused:true};
  view.run(data);
  vm.runInContext('state.auth={authenticated:true,role:"operator"}',view.context);
  view.context.mockRequest=async route => {
    if (route==='/api/disconnect') throw new Error('simulated network failure');
    return data;
  };
  vm.runInContext('api=(route,options)=>mockRequest(route,options)',view.context);
  await vm.runInContext('changeSerialConnection("disconnect")',view.context);
  assert.equal(vm.runInContext('state.bnode.disconnecting',view.context),false);
  assert.equal(vm.runInContext('state.bnode.enabled',view.context),true);
  assert.equal(vm.runInContext('state.connectionBusy',view.context),false);
  assert.equal(view.elements.get('disconnect').disabled,false);
  assert.match(view.elements.get('portStatus').textContent,/Disconnect failed: simulated network failure/);
  view.run(data);
  assert.match(view.elements.get('portStatus').textContent,/Disconnect failed/);
  assert.match(view.elements.get('connectionBadge').textContent,/Not Connected/);
});

test('delayed Disconnect HTTP acknowledgement cannot undo final WebSocket state', async () => {
  const view=dashboard(), data=snapshot();
  data.connection={connected:false, disconnecting:false};
  data.command_control={server_polling:true};
  view.run(data);
  view.context.document.querySelectorAll = selector => selector.includes('#connect,') ? [view.context.document.getElementById('connect')] : [];
  vm.runInContext('state.auth={authenticated:true, role:"admin", csrf:"nonce"}',view.context);
  let respond;
  const intermediate={...data, connection:{connected:false, disconnecting:true}};
  const final={...data, connection:{connected:false, disconnecting:false}};
  const calls=[];
  view.context.fetch=async route => {
    calls.push(route);
    if (route==='/api/disconnect') return new Promise(resolve => {respond=resolve;});
    return {ok:true, json:async()=>final};
  };
  const request=vm.runInContext('changeSerialConnection("disconnect")',view.context);
  view.context.final=final;
  vm.runInContext('receiveSnapshot(final)',view.context);
  assert.equal(view.elements.get('connectionBadge').textContent,'Not Connected');
  respond({ok:true, json:async()=>intermediate});
  await request;
  assert.deepEqual(calls,['/api/disconnect','/api/state']);
  assert.equal(view.elements.get('connectionBadge').textContent,'Not Connected');
  assert.equal(view.elements.get('connect').disabled,false);
  assert.equal(vm.runInContext('state.bnode.disconnecting',view.context),false);
});

test('older HTTP state refresh cannot replace a newer WebSocket connection snapshot', async () => {
  const view=dashboard(), data=snapshot();
  data.command_control={server_polling:true};
  view.run(data);
  let respond;
  view.context.fetch=async () => new Promise(resolve=>{respond=resolve;});
  const request=vm.runInContext('api("/api/state")',view.context);
  const final={...data, connection:{connected:false, disconnecting:false}};
  view.context.final=final;
  vm.runInContext('receiveSnapshot(final)',view.context);
  respond({ok:true, json:async()=>({...data, connection:{connected:true, disconnecting:true}})});
  view.context.late=await request;
  vm.runInContext('render(late)',view.context);
  assert.equal(view.elements.get('connectionBadge').textContent,'Not Connected');
  assert.equal(vm.runInContext('state.latest.connection.disconnecting',view.context),false);
});

test('late HTTP 401 cannot clear a replacement login', async () => {
  const view = dashboard();
  let finish;
  view.context.fetch = () => new Promise(resolve => { finish = resolve; });
  vm.runInContext('state.auth = {authenticated:true, role:"admin", username:"old"}; state.sessionEpoch = 1', view.context);
  const pending = vm.runInContext('api("/api/state")', view.context);
  vm.runInContext('state.sessionEpoch = 2; state.auth.username = "new"', view.context);
  finish({ok:false, status:401, json:async () => ({detail:'Expired'})});
  await assert.rejects(pending, /Session changed/);
  assert.equal(vm.runInContext('state.auth.username', view.context), 'new');
});

test('partial RTC and capture renders preserve quarantine and viewer permissions', () => {
  for (const role of ['viewer', 'operator']) {
    const view = dashboard();
    const start = {dataset:{action:'start_capture'}};
    view.context.document.querySelectorAll = selector => selector.includes('data-action') ? [start] : [];
    const data = snapshot();
    const at = new Date().toISOString();
    data.command_control = {writes_paused:true, server_polling:true};
    data.updated_at.BCAP = at;
    data.derived.b_node = {capture:{active:false, live_count:16, status_at:at}};
    vm.runInContext(`state.auth = {authenticated:true, role:${JSON.stringify(role)}}`, view.context);
    view.run(data, 'render(snapshot); renderRtc(snapshot); renderBNode(snapshot.derived.b_node, snapshot)');
    assert.equal(view.elements.get('setRtc').disabled, true);
    assert.equal(start.disabled, true);
  }
});

test('capture Start requires status from the current connection', () => {
  const view = dashboard();
  const start = {dataset:{action:'start_capture'}};
  view.context.document.querySelectorAll = selector => selector.includes('data-action') ? [start] : [];
  const data = snapshot();
  data.command_control = {server_polling:true};
  data.connection.last_connected_at = new Date().toISOString();
  const old = new Date(Date.now()-1000).toISOString();
  data.updated_at.BCAP = old;
  data.derived.b_node = {capture:{active:false, live_count:16, status_at:old}};
  vm.runInContext('state.auth = {authenticated:true, role:"operator"}', view.context);
  view.run(data);
  assert.equal(start.disabled, true);
});

test('late command feedback cannot appear in a replacement session', async () => {
  const view = dashboard();
  let finish;
  view.context.fetch = () => new Promise(resolve => { finish = resolve; });
  vm.runInContext('state.auth = {authenticated:true}; state.sessionEpoch = 1', view.context);
  const pending = vm.runInContext('sendCurrentCommand("GET+CAPA")', view.context);
  vm.runInContext('state.sessionEpoch = 2', view.context);
  view.elements.get('currentControlError').textContent = 'new account feedback';
  finish({ok:true, json:async () => ({sent:true})});
  await pending;
  assert.equal(view.elements.get('currentControlError').textContent, 'new account feedback');
});

test('logout releases old busy flags and queues', () => {
  const view = dashboard();
  vm.runInContext('state.rtc.busy = true; state.bnode.actionBusy = true; state.bnode.inFlight = true; clearAccount()', view.context);
  assert.equal(vm.runInContext('state.rtc.busy || state.bnode.actionBusy || state.bnode.inFlight', view.context), false);
});

function bindings(view) {
  view.context.setInterval = () => 1;
  view.context.ResizeObserver = class { constructor(callback) { this.callback=callback; } observe(el) { el.resize=this.callback; } };
  vm.runInContext('applyTheme = () => {}; setupPageNavigation = () => {}; setupHeatmapInteraction = () => {}', view.context);
}

test('startup authentication failure leaves login and logout handlers bound', async () => {
  const view = dashboard(); bindings(view);
  view.context.fetch = async () => { throw new Error('network unavailable'); };
  await vm.runInContext('boot()', view.context);
  assert.equal(typeof view.elements.get('loginForm').handlers.submit, 'function');
  assert.equal(typeof view.elements.get('logout').handlers.click, 'function');
  assert.match(view.elements.get('loginError').textContent, /Startup failed/);
});

test('startup state and scan failures leave Viewer restricted and logout usable', async () => {
  const view = dashboard(); bindings(view);
  view.context.WebSocket = class { close() {} };
  view.context.fetch = async route => {
    if (route === '/api/auth') return {ok:true, json:async () => ({authenticated:true, username:'viewer', role:'viewer'})};
    throw new Error('network unavailable');
  };
  await vm.runInContext('boot()', view.context);
  assert.equal(view.elements.get('setRtc').disabled, true);
  assert.equal(typeof view.elements.get('logout').handlers.click, 'function');
  assert.match(view.elements.get('portStatus').textContent, /State refresh failed.*Port scan failed/);
});

test('port scan errors survive snapshots and concurrent scans coalesce', async () => {
  const view = dashboard();
  let finish, calls = 0;
  view.context.fetch = () => { calls++; return new Promise(resolve => { finish = resolve; }); };
  view.run(snapshot());
  const pending = vm.runInContext('refreshPorts()', view.context);
  await vm.runInContext('refreshPorts()', view.context);
  assert.equal(calls, 1);
  finish({ok:false, status:500, json:async () => ({detail:'scan failed'})});
  await pending;
  view.run(snapshot());
  assert.match(view.elements.get('portStatus').textContent, /Port scan failed: scan failed/);
  assert.equal(view.elements.get('refreshPorts').disabled, false);
});

test('port selector follows actual initial connection, preserves edits and has an explicit disconnected choice', async () => {
  const view = dashboard();
  view.context.fetch = async () => ({ok:true, json:async () => ({ports:[{device:'/fake/debug'},{device:'/fake/central'}]})});
  const data = snapshot(); data.connection.port = '/fake/central'; data.command_control = {server_polling:true};
  view.run(data);
  await vm.runInContext('refreshPorts()', view.context);
  assert.equal(view.elements.get('portSelect').value, '/fake/central');
  vm.runInContext('state.portEdited = true; $("portSelect").value = "/fake/debug"', view.context);
  view.run(data);
  assert.equal(view.elements.get('portSelect').value, '/fake/debug');
  vm.runInContext('state.portEdited = false; $("portSelect").value = ""', view.context);
  data.connection.connected = false; view.run(data);
  await vm.runInContext('refreshPorts()', view.context);
  assert.equal(view.elements.get('portSelect').value, '');
});

test('selecting a port clears a previous manual override', async () => {
  const view = dashboard(); bindings(view);
  view.context.fetch = async () => ({ok:true, json:async () => ({authenticated:false})});
  await vm.runInContext('boot()', view.context);
  view.elements.get('manualPort').value = '/fake/old';
  view.elements.get('portSelect').value = '/fake/new';
  view.elements.get('portSelect').handlers.change();
  assert.equal(vm.runInContext('selectedPort()', view.context), '/fake/new');
});

test('Clear log keeps old rows hidden on updates and ring rollover, retaining new rows', () => {
  const view = dashboard();
  const old = [0,1,2].map(i => ({at:`2026-10-09T12:00:0${i}Z`, line:`old ${i}`}));
  const data = snapshot(); data.raw_log = old; data.command_control = {server_polling:true};
  view.run(data, 'state.activePage="debug"; receiveSnapshot(snapshot); clearLogView()');
  assert.equal(view.elements.get('rawLog').children.length, 0);
  view.run(data, 'receiveSnapshot(snapshot)');
  assert.equal(view.elements.get('rawLog').children.length, 0);
  const added = {at:'2026-10-09T12:00:03Z', line:'new'};
  data.raw_log = [...old.slice(1), added];
  view.run(data, 'receiveSnapshot(snapshot)');
  assert.equal(view.elements.get('rawLog').children.length, 1);
  assert.match(view.elements.get('rawLog').children[0].innerHTML, /new/);
  data.raw_log = [added]; view.run(data, 'receiveSnapshot(snapshot)');
  assert.equal(view.elements.get('rawLog').children.length, 1);
});

test('old RTC and capture completions cannot clear a new session action or feedback', async () => {
  for (const action of ['requestRtc("read")', 'sendBNodeAction("clear_order")']) {
    const view = dashboard();
    const data = snapshot(); data.command_control = {server_polling:true};
    view.run(data);
    let finish;
    view.context.mock = () => new Promise(resolve => { finish = resolve; });
    vm.runInContext('api = () => mock()', view.context);
    const pending = vm.runInContext(action, view.context);
    await new Promise(resolve => setImmediate(resolve));
    vm.runInContext('clearAccount(); state.auth = {authenticated:true, role:"operator"}', view.context);
    view.run(data);
    vm.runInContext('state.rtc.busy = true; state.bnode.actionBusy = true; state.rtc.message = "new request"; $("captureMessage").textContent = "new request"', view.context);
    finish({operation:{detail:'old success'}});
    await pending;
    assert.equal(vm.runInContext('state.rtc.busy && state.bnode.actionBusy', view.context), true);
    assert.equal(vm.runInContext('state.rtc.message', view.context), 'new request');
    assert.equal(view.elements.get('captureMessage').textContent, 'new request');
  }
});

test('raw command completion preserves newly typed text', async () => {
  const view = dashboard(); bindings(view);
  view.context.fetch = async () => ({ok:true, json:async () => ({authenticated:false})});
  await vm.runInContext('boot()', view.context);
  let finish;
  view.context.fetch = () => new Promise(resolve => { finish = resolve; });
  view.context.document.getElementById('commandInput').value = 'GET+CAPA';
  const pending = view.elements.get('commandForm').handlers.submit({preventDefault(){}});
  view.elements.get('commandInput').value = 'GET+PSOC';
  finish({ok:true, json:async () => ({sent:true})}); await pending;
  assert.equal(view.elements.get('commandInput').value, 'GET+PSOC');
});

test('recovery requests coalesce and errors persist across telemetry updates', async () => {
  const view = dashboard(); bindings(view);
  view.context.fetch = async () => ({ok:true, json:async () => ({authenticated:false})});
  await vm.runInContext('boot()', view.context);
  const data = snapshot(); data.command_control = {server_polling:true, writes_paused:true};
  vm.runInContext('state.auth = {authenticated:true, role:"operator"}', view.context);
  view.run(data);
  let finish, calls = 0;
  view.context.fetch = () => { calls++; return new Promise(resolve => { finish = resolve; }); };
  const pending = view.elements.get('reconcile').handlers.click();
  await view.elements.get('acknowledge').handlers.click();
  assert.equal(calls, 1);
  assert.equal(view.elements.get('acknowledge').disabled, true);
  finish({ok:false, status:409, json:async () => ({detail:'Wait for current operations.'})}); await pending;
  view.run(data);
  assert.equal(view.elements.get('writeStatus').textContent, 'Wait for current operations.');
  assert.equal(view.elements.get('reconcile').disabled, false);
});

function clock(view, at) {
  let now = at;
  view.context.performance = {now: () => now - at};
  view.context.Date = class extends Date {
    constructor(...args) { super(...(args.length ? args : [now])); }
    static now() { return now; }
  };
  return milliseconds => { now += milliseconds; };
}

test('last good current stays visible as held with increasing age and returns to fresh', () => {
  const view = dashboard(), data = snapshot();
  data.command_control = {server_polling:true, generation:1};
  const advance = clock(view, new Date(data.updated_at.ISHN).getTime());
  view.run(data);
  advance(3001); view.run(data, 'refreshAgeChips()');
  assert.equal(currentChart(view).values[1], -1.23);
  assert.equal(currentChart(view).options.held[1], true);
  assert.match(plotReadout(view, 1, 1), /-1.230 A · held · 3s old/);
  assert.equal(view.elements.get('currentAge').textContent, 'Held · 3s old');
  assert.equal(vm.runInContext('currentReadings(state.latest)[1].cumulative', view.context), null);
  advance(4000); view.run(data, 'refreshAgeChips()');
  assert.match(plotReadout(view, 1, 1), /held · 7s old/);
  data.updated_at.ISHN = data.updated_at.CFRESH = vm.runInContext('new Date().toISOString()', view.context);
  data.derived.shunts[1].cumulative_amps = -2;
  view.run(data);
  assert.equal(currentChart(view).values[1], -2);
  assert.equal(currentChart(view).options.held[1], false);
  assert.equal(plotReadout(view, 1, 1), '-2.000 A · live');
});

test('false flags hold independent last-good streams without caching invalid or unseen values', () => {
  const view = dashboard(), data = snapshot();
  data.command_control = {server_polling:true};
  view.run(data);
  data.derived.shunts[1].cumulative_fresh = false;
  data.derived.shunts[1].cumulative_amps = 999;
  data.derived.shunts[1].instant_amps = 2.5;
  data.derived.shunts[0].instant_amps = NaN;
  view.run(data);
  assert.equal(currentChart(view).values[1], -1.23);
  assert.match(plotReadout(view, 1, 1), /held/);
  assert.match(view.elements.get('currentAge').textContent, /^Held · /);
  assert.doesNotMatch(view.elements.get('currentAge').textContent, /live/);
  assert.doesNotMatch(plotReadout(view, 1, 1), /live/);
  assert.equal(plotReadout(view, 1, 2), '2.500 A · live');
  assert.match(plotReadout(view, 0, 2), /0.000 A · held/);
  assert.equal(plotReadout(view, 7, 1), 'Unavailable');
  assert.equal(currentChart(view).values[7], null);
  data.derived.shunts[1].instant_fresh = false;
  view.run(data);
  assert.match(plotReadout(view, 1, 2), /2.500 A · held/);
});

test('held zero is retained and stale snapshots cannot seed an unseen stream', () => {
  const view = dashboard(), data = snapshot();
  data.command_control = {server_polling:true};
  view.run(data);
  data.derived.shunts[0].cumulative_fresh = false; view.run(data);
  assert.equal(currentChart(view).values[0], 0);
  assert.equal(currentChart(view).options.held[0], true);
  assert.match(plotReadout(view, 0, 1), /0.000 A · held/);
  const empty = dashboard();
  data.updated_at.ISHN = new Date(Date.now()-3100).toISOString();
  empty.run(data);
  assert.equal(currentChart(empty).values[1], null);
});

test('held current clears on disconnect, reconnect, BOOT generation and logout', () => {
  for (const boundary of ['disconnect', 'disconnecting', 'port', 'connected_at', 'generation', 'logout']) {
    const view = dashboard(), data = snapshot();
    data.command_control = {server_polling:true, generation:1};
    data.connection.port = '/fake/a';
    data.connection.last_connected_at = new Date(Date.now()-10000).toISOString();
    view.run(data);
    data.derived.shunts[1].cumulative_fresh = false;
    if (boundary === 'disconnect') data.connection.connected = false;
    if (boundary === 'disconnecting') data.connection.disconnecting = true;
    if (boundary === 'port') data.connection.port = '/fake/b';
    if (boundary === 'connected_at') data.connection.last_connected_at = new Date().toISOString();
    if (boundary === 'generation') data.command_control.generation = 2;
    if (boundary === 'logout') vm.runInContext('clearAccount()', view.context);
    view.run(data);
    assert.equal(currentChart(view).values[1], null, boundary);
    assert.equal(plotReadout(view, 1, 1), 'Unavailable', boundary);
  }
});

test('new connection cannot accept previous-connection current even when its flags are true', () => {
  const view = dashboard(), data = snapshot();
  data.command_control = {server_polling:true};
  view.run(data);
  data.connection.last_connected_at = new Date(Date.now()+100).toISOString();
  view.run(data);
  assert.equal(currentChart(view).values[1], null);
  assert.equal(view.elements.get('currentAge').textContent, 'Unavailable');
});

test('unverified Central is read-only while Disconnect remains available', () => {
  const view=dashboard(), data=snapshot();
  data.connection.verified=false;
  data.command_control={server_polling:true, verified:false, capabilities:[]};
  vm.runInContext('state.auth={authenticated:true,role:"operator"}', view.context);
  view.run(data);
  assert.equal(view.elements.get('setRtc').disabled,true);
  assert.equal(view.elements.get('readRtc').disabled,true);
  assert.equal(view.elements.get('disconnect').disabled,false);
  assert.match(view.elements.get('connectionBadge').textContent,/Not Connected/);
  assert.match(view.elements.get('writeStatus').textContent,/Read-only access/);
});

test('verified Central preserves B-node actions while absent RTC capability blocks RTC writes', () => {
  const view=dashboard(), data=snapshot();
  const clear={dataset:{action:'clear_order'}};
  view.context.document.querySelectorAll=selector=>selector.includes('data-action')?[clear]:[];
  data.connection.verified=true;
  data.command_control={server_polling:true,verified:true,capabilities:['id_nonce']};
  vm.runInContext('state.auth={authenticated:true,role:"operator"}',view.context);
  view.run(data);
  assert.equal(clear.disabled,false);
  assert.equal(view.elements.get('setRtc').disabled,true);
  assert.equal(view.elements.get('readRtc').disabled,false);
});

test('Info fallback uses verified identity and stays truthful when offline or unverified', () => {
  const view=dashboard(), data=snapshot();
  data.connection.verified=true;
  data.connection.firmware='central_v2_20261011';
  data.connection.controller_uid='001122aabbcc';
  data.command_control={server_polling:true,verified:true,capabilities:[]};
  view.run(data);
  assert.match(view.elements.get('connectionBadge').textContent,/^Connected/);
  assert.equal(view.elements.get('firmwareVersion').textContent,'central_v2_20261011');
  assert.doesNotMatch(view.elements.get('captureCapability').textContent,/RTC|protocol|transaction/i);
  data.telemetry.INFO='Controller boot information';view.run(data);
  assert.match(view.elements.get('connectionBadge').textContent,/^Connected/);
  data.connection.verified=false;view.run(data);
  assert.match(view.elements.get('connectionBadge').textContent,/Not Connected/);
  data.connection.connected=false;view.run(data);
  assert.match(view.elements.get('connectionBadge').textContent,/Not Connected/);
});

function v1Snapshot() {
  const data=snapshot();
  data.profile={name:'LE_BMS_A_V1_Central',features:{capture:false,rtc:false,temperature_source:'external',current_source:'legacy_raw_host',source_status:true,reconcile_keys:['CAPA','PSOC','RCAP','SOUR']}};
  data.command_control={server_polling:true,verified:true,capabilities:['id_nonce','txn_capa','txn_psoc']};
  data.connection.verified=true;
  data.telemetry.SOUR={profile:'v1',voltage:'bq76972',current:'legacy_raw',temperature:'external',rtc:'unsupported',soc:'runtime_estimate',commissioned:true,shunt:1,cfresh:true,vfresh:true,settings_fault:false,can2:false};
  data.updated_at.SOUR=new Date().toISOString();
  data.derived.shunts=[{address:0,raw_amps:0,raw_fresh:false},{address:1,raw_amps:-1.23,raw_fresh:true}];
  return data;
}

test('V1 raw current is labelled honestly, holds through gaps and never borrows instant current', () => {
  const view=dashboard(), data=v1Snapshot();
  const advance=clock(view,new Date(data.updated_at.SOUR).getTime());
  vm.runInContext('state.auth={authenticated:true,role:"operator"}',view.context);
  view.run(data);
  assert.equal(currentChart(view).values[1],-1.23);
  assert.equal(view.elements.get('currentStreamLabel').hidden,true);
  assert.equal(view.elements.get('externalTemperature').hidden,true);
  assert.equal(view.elements.get('TCLT').textContent,'Unavailable');
  assert.equal(view.elements.get('TLCK').textContent,'Unavailable');
  assert.equal(view.elements.get('readRtc').disabled,true);
  data.telemetry.SOUR.cfresh=false;
  data.telemetry.IINS=[0,999];
  view.run(data);
  assert.match(plotReadout(view,1,1),/held/);
  assert.equal(currentChart(view).values[1],-1.23);
  advance(7000);view.run(data,'refreshAgeChips()');
  assert.match(view.elements.get('sourceStatus').textContent,/unavailable/);
  assert.match(plotReadout(view,1,1),/held/);
});

test('V1 missing selected shunt or freshness never appears as healthy zero current', () => {
  for (const change of [{shunt:null},{cfresh:false}]) {
    const view=dashboard(), data=v1Snapshot();
    Object.assign(data.telemetry.SOUR,change);
    view.run(data);
    assert.equal(currentChart(view).values[1],null);
    assert.equal(plotReadout(view,1,1),'Unavailable');
  }
});

test('selected fresh current remains visible with inhibited limits and expires on the dashboard', () => {
  const view = dashboard(), data = v1Snapshot();
  const now = Date.parse(data.updated_at.SOUR), advance = clock(view, now);
  data.telemetry.SOUR.commissioned = false;
  data.telemetry.CCLA = data.telemetry.DCLA = 0;
  data.telemetry.SVAL = false;
  data.telemetry.IPCK = -1.23; data.telemetry.ICLK = false;
  data.updated_at.PSOC = data.updated_at.IPCK = data.updated_at.ICLK = new Date(now).toISOString();
  data.derived.integration = {
    connected_verified:true, observed_at:new Date(now).toISOString(),
    current:{quality:"fresh", value_a:-1.23, valid_until:new Date(now + 1000).toISOString()},
    soc:{quality:"untrusted", trusted:false, value_percent:50, valid_until:new Date(now + 6000).toISOString()}
  };
  view.run(data);
  assert.equal(currentChart(view).values[1], -1.23);
  assert.equal(plotReadout(view, 1, 0), "Shunt 2");
  assert.equal(view.elements.get("shuntAddress").textContent, "Shunt 2 (address 1)");
  assert.equal(view.elements.get("currentSource").textContent, "Legacy shunt");
  assert.equal(view.elements.get("IPCK").textContent, "-1.23 A");
  assert.match(view.elements.get("sourceStatus").textContent, /Charge and discharge inhibited/);
  assert.equal(view.elements.get("svalChip").textContent, "Untrusted");
  advance(3100);
  view.run(data, 'refreshAgeChips()');
  assert.equal(view.elements.get("IPCK").textContent, "Unavailable");
});

test('V1 anchored estimates render both limits and expire without enabling operation', () => {
  const view = dashboard(), data = v1Snapshot();
  const now = Date.parse(data.updated_at.SOUR), advance = clock(view, now);
  vm.runInContext('state.auth={authenticated:true,role:"operator"}', view.context);
  data.telemetry.SOUR.commissioned = false;
  data.command_control.capabilities.push('legacy_counting');
  data.derived.integration = {connected_verified:true, observed_at:new Date(now).toISOString(),
    soc:{quality:'runtime_estimate', trusted:true, valid_until:new Date(now + 5000).toISOString()}};
  for (const [percent, text] of [[0, '0.00 %'], [100, '100 %']]) {
    data.telemetry.PSOC = data.derived.integration.soc.value_percent = percent;
    data.updated_at.PSOC = data.updated_at.SVAL = data.updated_at.SOUR;
    data.telemetry.SVAL = true;
    view.run(data);
    assert.equal(view.elements.get('PSOC_RING').textContent, text);
    assert.equal(view.elements.get('socValue').textContent, 'Currently: '+percent.toFixed(2)+'%');
    assert.ok('data-match' in view.elements.get('socValue').attributes);
    assert.equal(view.elements.get('socRing').style['--soc-fill'], percent + '%');
    assert.equal(view.elements.get('svalChip').textContent, 'Runtime estimate');
    assert.match(view.elements.get('sourceStatus').textContent, /inhibited/);
    assert.equal(view.elements.get('socForm').hidden, false);
  }
  advance(5000);
  view.run(data, 'refreshAgeChips()');
  assert.equal(view.elements.get('svalChip').textContent, 'Unavailable');
  assert.equal(view.elements.get('PSOC_RING').textContent, '--');
});

test('measurement-only profile omits the charge anchor action', () => {
  const view = dashboard(), data = v1Snapshot();
  vm.runInContext('state.auth={authenticated:true,role:"operator"}', view.context);
  data.command_control.capabilities = ['id_nonce', 'txn_capa'];
  view.run(data);
  assert.equal(view.elements.get('socForm').hidden, true);
  data.command_control.capabilities.push('txn_psoc');
  view.run(data);
  assert.equal(view.elements.get('socForm').hidden, false);
});

test('geometry is firmware-backed, preview is parallel only, and direction never negates twice', () => {
  const view=dashboard(), data=v1Snapshot();
  data.profile.features.pack_config=data.profile.features.direction=true;
  data.command_control.capabilities.push('txn_pcfg','txn_sdir');
  data.telemetry.PCFG={cell:314,series:16,parallel:6,pack:1884,known:true};
  data.telemetry.SDIR=1;
  data.updated_at.PCFG=data.updated_at.SDIR=new Date().toISOString();
  view.run(data);
  assert.equal(view.elements.get('packConfiguration').hidden,false);
  assert.equal(view.elements.get('cellCapacityInput').value,'314');
  assert.equal(view.elements.get('parallelInput').value,'6');
  assert.equal(view.elements.get('shuntDirection').value,'1');
  assert.equal(view.elements.get('capacityValue').textContent,'Currently: 1884 Ah');
  assert.equal(view.elements.get('geometryError').textContent,'');
  assert.equal(currentChart(view).values[1],-1.23);
  view.elements.get('parallelInput').value='7';
  vm.runInContext('state.configEdited.add("parallelInput"); renderPackPreview()',view.context);
  assert.match(view.elements.get('geometryError').textContent,/up to 2000 Ah/);
  data.command_control.measurement_revision=1;
  data.derived.shunts[1].raw_fresh=false;view.run(data);
  assert.equal(currentChart(view).values[1],null);
});

test('Node-RED example forwards only schema-1 unexpired values and strips original secrets', () => {
  const source=fs.readFileSync(path.join(__dirname,'../examples/node_red_map.js'),'utf8');
  const now=Date.now();
  const data={schema_version:1,observed_at:new Date(now-10).toISOString(),connected_verified:true,current_source:'legacy_raw_host',commissioned:true,
    current:{value_a:0,quality:'fresh',valid_until:new Date(now+1000).toISOString()},voltage:{value_v:52.8,quality:'fresh',valid_until:new Date(now+1000).toISOString()},soc:{value_percent:50,quality:'runtime_estimate',valid_until:new Date(now+3000).toISOString()}};
  const run=(integration,statusCode=200)=>vm.runInNewContext(`(function(){${source}})()`,{msg:{statusCode,payload:{derived:{integration}},headers:{Authorization:'private-marker'},cookies:{session:'private-marker'}},env:{get:()=> 'https://ha.example'},node:{error:message=>assert.fail(message)}})[0];
  const fresh=run(data);
  assert.equal(fresh[0].payload.state,0);
  assert.equal(fresh[2].payload.state,50);
  assert.equal(fresh[3].payload.state,'runtime_estimate');
  assert.doesNotMatch(JSON.stringify(fresh),/private-marker|Authorization|cookies/);
  for (const bad of [{...data,schema_version:2},{...data,connected_verified:false},{...data,observed_at:new Date(now-4000).toISOString()}]) {
    assert.ok(run(bad).every(message=>message.payload.state==='unavailable'));
  }
  assert.equal(run({...data,current:{...data.current,valid_until:new Date(now-1).toISOString()}})[0].payload.state,'unavailable');
  assert.ok(run(data,401).every(message=>message.payload.state==='unavailable'));
  const flow=JSON.parse(fs.readFileSync(path.join(__dirname,'../examples/node_red_readonly.json'),'utf8'));
  assert.ok(flow.every(node=>!node.credentials));
  assert.equal(flow.find(node=>node.id==='bms-read').authType,'bearer');
});

test('Victron default is labelled separately from unavailable real temperature channels', () => {
  const view=dashboard(), data=v1Snapshot();
  data.profile.features.victron_temperature_default_c=10;
  view.run(data);
  assert.equal(view.elements.get('externalTemperature').hidden,false);
  assert.equal(view.elements.get('victronTemperatureDefault').textContent,'10 °C · Configured');
  assert.equal(view.elements.get('TCHT').textContent,'Unavailable');
});

test('Node-RED response watchdog starts at deploy and polls do not mask missing responses', () => {
  const flow=JSON.parse(fs.readFileSync(path.join(__dirname,'../examples/node_red_readonly.json'),'utf8'));
  const start=flow.find(node=>node.id==='bms-watchdog-start');
  assert.equal(start.once,true);
  assert.deepEqual(start.wires,[['bms-watchdog']]);
  assert.deepEqual(flow.find(node=>node.id==='bms-poll').wires,[['bms-timeout']]);
  assert.equal(flow.find(node=>node.id==='bms-timeout').rules[0].to,'3000');
  assert.ok(flow.find(node=>node.id==='bms-read').wires[0].includes('bms-watchdog'));
});

test('unverified receipts cannot seed held readings after verification', () => {
  const view=dashboard(), data=snapshot();
  data.command_control={server_polling:true,verified:false};view.run(data);
  assert.equal(currentChart(view).values[1],null);
  data.command_control.verified=true;data.derived.shunts[1].cumulative_fresh=false;view.run(data);
  assert.equal(currentChart(view).values[1],null);
});

test('settings fault persists visibly and never labels current fresh or SoC trusted', () => {
  const view=dashboard(), data=v1Snapshot();
  data.telemetry.SOUR.settings_fault=true;
  data.telemetry.SVAL=true;
  view.run(data);
  assert.match(view.elements.get('sourceStatus').textContent,/Settings fault/);
  assert.doesNotMatch(view.elements.get('sourceStatus').textContent,/Commissioned/);
  assert.match(view.elements.get('svalChip').textContent,/Untrusted/);
  assert.equal(currentChart(view).values[1],null);
  view.run(data,'refreshAgeChips()');
  assert.match(view.elements.get('svalChip').textContent,/Untrusted/);
});

test('operating permission, CAN batches and controls expire independently of the operator session', () => {
  const view = dashboard(), data = v1Snapshot();
  const now = Date.parse(data.updated_at.SOUR), advance = clock(view, now);
  data.profile.features.operation = data.profile.features.can2_diagnostics = true;
  data.telemetry.CCLA = data.telemetry.DCLA = 0;
  data.updated_at.CCLA = data.updated_at.DCLA = new Date(now).toISOString();
  data.command_control.capabilities.push('txn_oper', 'can2_diag');
  const until = new Date(now + 6000).toISOString();
  data.derived.operation = { permission: 0, valid_until: until, enable_until: until,
    can2: { init: 1, batch: 1, zero: 1, errors: 0 }, can2_valid_until: until };
  view.run(data, 'state.auth={authenticated:true,role:"viewer"}; render(snapshot)');
  assert.equal(view.elements.get('CCLA').textContent, '0.00 A');
  assert.equal(view.elements.get('operationSettings').hidden, false);
  assert.equal(view.elements.get('operationPermission').textContent, 'DISABLED');
  assert.equal(view.elements.get('operationToggle').disabled, true);
  assert.equal(view.elements.get('canTransmit').textContent, 'Batch transmitted');
  assert.match(view.elements.get('canRegisters').textContent, /errors=0/);
  view.run(data, 'state.auth.role="operator"; applyPermissions()');
  assert.equal(view.elements.get('operationToggle').disabled, false);
  data.command_control.writes_paused = true;
  view.run(data);
  assert.equal(view.elements.get('operationToggle').disabled, true);
  assert.equal(view.elements.get('operationToggle').textContent, 'Enable Operation');
  data.derived.operation.permission = 1;
  data.derived.operation.enable_until = null;
  data.derived.operation.can2.batch = 0;
  view.run(data);
  assert.equal(view.elements.get('operationPermission').textContent, 'ENABLED');
  assert.equal(view.elements.get('canTransmit').textContent, 'Batch unsuccessful');
  advance(6001);
  view.run(data, 'refreshAgeChips()');
  assert.equal(view.elements.get('operationPermission').textContent, 'Unavailable');
  assert.equal(view.elements.get('canTransmit').textContent, 'Unavailable');
  assert.equal(view.elements.get('canRegisters').textContent, 'Unavailable');
  assert.equal(view.elements.get('CCLA').textContent, 'Unavailable');
  assert.equal(view.elements.get('operationToggle').disabled, false);
  data.connection.disconnecting = true;
  view.run(data);
  assert.equal(view.elements.get('operationToggle').disabled, true);
  view.run(snapshot());
  assert.equal(view.elements.get('operationSettings').hidden, true);
  assert.equal(view.elements.get('canDiagnostics').hidden, true);
});

function settingsSnapshot(profile = 'v1') {
  const data = v1Snapshot();
  data.profile.features.protection = profile;
  data.command_control.controller_context = 'test-context';
  data.updated_at.PRMS = new Date().toISOString();
  data.command_control.capabilities.push('txn_prms', 'prms_' + profile);
  data.telemetry.PRMS = {profile, rev: 0, fault: 0, clcv: 3000, slcv: 3150, shcv: 3400, chcv: 3550,
    cnam: 200, csam: 150, dnam: 250, dsam: 200, ccam: 0, dcam: 0, cmax: 200, dmax: 250};
  if (profile === 'v2') Object.assign(data.telemetry.PRMS,
    {cmax: 300, dmax: 300, dctl: -20, dstl: -15, dsth: 50, dcth: 55, cctl: 0, cstl: 5, csth: 40, ccth: 45});
  data.derived.protection_save_until = new Date(Date.now() + 5000).toISOString();
  return data;
}

test('settings review reads first, preserves edits on refresh and saves exactly the reviewed revision', async () => {
  const view = dashboard(), data = settingsSnapshot(), calls = [];
  view.run(data, 'state.auth={authenticated:true,role:"operator"}; render(snapshot)');
  assert.equal(view.elements.get('limitSLCV').value, '3.150');
  assert.equal(view.elements.get('reviewProtection').disabled, true);
  view.context.request = async (route, opts) => {
    if (route === '/api/state') return data;
    const cmd = JSON.parse(opts.body).command;
    calls.push(cmd);
    if (cmd.startsWith('SET+PRMS=')) { data.telemetry.PRMS.rev++; data.telemetry.PRMS.cnam = 195; }
    return {operation: {status:'confirmed', command:cmd, created_at:1700000000, verified_settings:{...data.telemetry.PRMS}}};
  };
  view.run(data, 'api=request; $("limitCNAM").value="195"; state.protection.edited.add("cnam"); render(snapshot)');
  assert.equal(view.elements.get('limitCNAM').value, '195');
  assert.equal(view.elements.get('saveProtection').disabled, true);
  await vm.runInContext('protectionAction("review")',view.context);
  assert.deepEqual(calls,['GET+PRMS']);
  assert.match(view.elements.get('protectionChanges').children[0].textContent, /200 → 195 A/);
  assert.equal(view.elements.get('saveProtection').disabled, false);
  data.telemetry.PRMS.rev = 4; data.telemetry.PRMS.cnam = 198;
  view.run(data);
  assert.equal(view.elements.get('limitCNAM').value, '195');
  assert.equal(view.elements.get('saveProtection').disabled, true);
  await vm.runInContext('protectionAction("save")',view.context);
  await vm.runInContext('protectionAction("review")',view.context);
  assert.match(view.elements.get('protectionChanges').children[0].textContent, /198 → 195 A/);
  await vm.runInContext('protectionAction("save")',view.context);
  assert.deepEqual(calls,['GET+PRMS','GET+PRMS','SET+PRMS=v1:4:3150:3400:195:150:250:200']);
  assert.equal(view.elements.get('reviewProtection').disabled,true);
  assert.match(view.elements.get('protectionResult').textContent,/Set protection limits confirmed · revision 5 at /);
});

test('V2 temperature ranges, viewer permissions, inhibited-save gate and unchanged proposals', async () => {
  const view = dashboard(), data = settingsSnapshot('v2'), thermal = {};
  view.context.document.querySelectorAll = sel => sel === '.temperature-settings' ? [thermal] : [];
  view.run(data, 'state.auth={authenticated:true,role:"viewer"}; render(snapshot)');
  assert.equal(thermal.hidden,false);
  assert.equal(view.elements.get('limitDSTL').value,'-15');
  assert.equal(view.elements.get('limitDSTL').disabled,true);
  assert.equal(view.elements.get('readProtection').disabled,true);
  view.run(data, 'state.auth.role="operator"; state.protection.edited.add("dstl"); $("limitDSTL").value="-20"; render(snapshot)');
  assert.equal(view.elements.get('reviewProtection').disabled,true);
  assert.match(view.elements.get('protectionStatus').textContent,/Temperature thresholds/);
  data.derived.protection_save_until = null;
  view.run(data,'$("limitDSTL").value="-19"; render(snapshot)');
  assert.equal(view.elements.get('reviewProtection').disabled,false);
  view.context.readResponse = async route => route === '/api/state' ? data : {operation:{status:'confirmed',command:'GET+PRMS'}};
  await vm.runInContext('api=readResponse; protectionAction("review")',view.context);
  assert.equal(view.elements.get('saveProtection').disabled,true);
  data.derived.protection_save_until = new Date(Date.now()+5000).toISOString();
  data.command_control.writes_paused = true;
  view.run(data);
  assert.equal(view.elements.get('saveProtection').disabled,true);
  data.connection.last_connected_at = new Date().toISOString();
  view.run(data);
  assert.equal(view.elements.get('protectionReview').hidden,true);
  assert.equal(view.elements.get('limitDSTL').value,'-15');
  view.run(settingsSnapshot('v1'));
  assert.equal(thermal.hidden,true);
});

test('legacy controller exposes measured settings read-only and does not substitute compiled defaults', () => {
  const view = dashboard(), data = v1Snapshot();
  data.profile.features.legacy_parameter_reads = ['CLCV','SHCV','DNAM','CCAM'];
  view.run(data,'state.auth={authenticated:true,role:"operator"}; render(snapshot)');
  assert.equal(view.elements.get('limitDNAM').value,'');
  assert.equal(view.elements.get('limitDNAM').disabled,true);
  assert.equal(view.elements.get('reviewProtection').hidden,true);
  data.telemetry.DNAM = 175;
  data.telemetry.SHCV = 3425;
  view.run(data);
  assert.equal(view.elements.get('limitDNAM').value,'175');
  assert.equal(view.elements.get('limitSHCV').value,'3.425');
});

test('storage fault allows reviewed repair with unchanged values and verifies the result', async () => {
  const view = dashboard(), data = settingsSnapshot(), commands = [];
  data.telemetry.PRMS.fault = 1;
  view.run(data, 'state.auth={authenticated:true,role:"operator"}; render(snapshot)');
  assert.equal(view.elements.get('reviewProtection').disabled, false);
  assert.equal(view.elements.get('saveProtection').disabled, true);
  view.context.repair = async (route, opts) => {
    if (route === '/api/state') return data;
    const command = JSON.parse(opts.body).command;
    commands.push(command);
    if (command.startsWith('SET+')) Object.assign(data.telemetry.PRMS, {rev: 1, fault: 0});
    return {operation:{status:'confirmed',command,verified_settings:{...data.telemetry.PRMS}}};
  };
  await vm.runInContext('api=repair; protectionAction("review")', view.context);
  assert.match(view.elements.get('protectionChanges').children[0].textContent,/clear the protection storage fault/);
  assert.equal(view.elements.get('saveProtection').disabled, false);
  await vm.runInContext('protectionAction("save")', view.context);
  assert.deepEqual(commands,['GET+PRMS','SET+PRMS=v1:0:3150:3400:200:150:250:200']);
  assert.equal(view.elements.get('reviewProtection').disabled, true);
});

test('dashboard display tolerates a 2.x second report interval while flags immediately remove live status', () => {
  const view = dashboard(), data = v1Snapshot();
  const at = Date.parse(data.updated_at.SOUR), advance = clock(view, at);
  Object.assign(data.telemetry, {IPCK:-1.23, WPCK:-65, VPCK:53.33, ICLK:false});
  for (const key of ['IPCK','WPCK','VPCK','ISHN','CFRESH','VFRESH','VCEL','ICLK']) data.updated_at[key] = new Date(at).toISOString();
  data.derived.cells = Array.from({length:16}, () => ({stale:false, millivolts:3333}));
  data.derived.integration = {connected_verified:true, observed_at:new Date(at).toISOString(), current:{quality:'unavailable',value_a:null}};
  view.run(data);
  advance(2085); view.run(data,'refreshAgeChips()');
  assert.equal(view.elements.get('IPCK').textContent,'-1.23 A');
  assert.equal(view.elements.get('WPCK').textContent,'-65.00 W');
  assert.equal(view.elements.get('currentAge').className,'age-chip fresh');
  assert.match(plotReadout(view,1,1), /live/);
  data.telemetry.ICLK = true; view.run(data);
  assert.match(plotReadout(view,1,1), /held/);
  assert.equal(view.elements.get('IPCK').textContent,'Unavailable');
  data.telemetry.ICLK = false;
  data.telemetry.CFRESH = [false,false]; view.run(data);
  assert.equal(view.elements.get('WPCK').textContent,'Unavailable');
  assert.match(plotReadout(view,1,1), /held/);
  data.telemetry.CFRESH[1] = true;
  data.derived.cells[7].stale = true; view.run(data);
  assert.equal(view.elements.get('IPCK').textContent,'-1.23 A');
  assert.equal(view.elements.get('WPCK').textContent,'Unavailable');
  data.derived.cells[7].stale = false;
  advance(916); view.run(data,'refreshAgeChips()');
  assert.match(plotReadout(view,1,1), /held/);
  for (const id of ['IPCK','WPCK']) assert.equal(view.elements.get(id).textContent,'Unavailable');
  data.telemetry.SOUR.settings_fault = true; view.run(data);
  assert.match(plotReadout(view,1,1), /held/);
  data.command_control.measurement_revision = 2; view.run(data);
  assert.equal(plotReadout(view,1,1),'Unavailable');
});

test('vertical plot gives zero and tiny currents visible markers, holds invalid readings and marks unseen channels', () => {
  const view = dashboard(), data = snapshot();
  data.derived.shunts[1].cumulative_amps = 0.35;
  data.derived.shunts.push({cumulative_amps:250,cumulative_fresh:true});
  view.run(data);
  const svg = view.elements.get('currentChart');
  const markerCount = cls => svg.children.filter(el => el.tag==='line' && el.attributes.class===cls).length;
  assert.equal(markerCount('live-tip'),3);
  assert.equal(svg.children.filter(el => el.textContent==='n/a').length,5);
  assert.ok(svg.children.some(el => el.textContent==='0.35'));
  assert.match(svg.attributes['aria-label'], /Shunt 1, 0.000 A · live/);
  data.derived.shunts[1].cumulative_fresh=false; view.run(data);
  assert.equal(markerCount('held-tip'),1);
  assert.ok(svg.children.some(el => el.textContent==='held'));
  view.run(data,'clearAccount()');
  assert.equal(svg.children.length,0);
  assert.equal(svg.dataset.signature,undefined);
  assert.equal(svg.attributes['aria-label'],undefined);
});

test('voltage-only preview matches integer tapers, threshold steps, cutoffs and safe-band plateaus', () => {
  const view = dashboard(), data = settingsSnapshot();
  view.run(data);
  const expected = [[2999,200,0],[3000,200,0],[3001,200,1],[3149,200,198],[3150,200,250],
    [3300,200,250],[3400,200,250],[3401,149,250],[3549,1,250],[3550,0,250],[3551,0,250]];
  for (const [mv,c,d] of expected) {
    const value = vm.runInContext(`voltageLimitsAt(${mv},state.latest.telemetry.PRMS)`,view.context);
    assert.equal(value.charge,c); assert.equal(value.discharge,d);
  }
  const svg = view.elements.get('limitChart');
  assert.equal(svg.children.filter(el=>el.tag==='path').length,2);
  assert.equal(view.elements.get('normalZone').textContent,'3.150–3.400 V');
  const patterns = svg.children.find(el => el.tag === 'defs').children;
  const fills = svg.children.filter(el => el.tag === 'rect').map(el => el.attributes.fill || el.attributes.class);
  assert.deepEqual(fills, ['url(#dischargeHatch) var(--limit-zone-fallback)', 'normal-zone', 'url(#chargeDots) var(--limit-zone-fallback)']);
  assert.deepEqual(patterns.map(el => [el.attributes.id, el.children[0].tag]), [['dischargeHatch','path'], ['chargeDots','circle']]);
  const path = () => svg.children.find(el=>el.tag==="path" && el.attributes.class==="limit-line charge-line").attributes.d;
  const oldPath = path();
  view.run(data,'$("limitSHCV").value="3.425"; state.protection.edited.add("shcv"); renderProtection(snapshot)');
  assert.notEqual(path(),oldPath);
  assert.equal(view.elements.get('chargeZone').textContent,'3.425–3.550 V');
  assert.equal(data.telemetry.PRMS.shcv,3400);
  view.run(data,'$("limitSHCV").value=""; renderProtection(snapshot)');
  assert.equal(svg.attributes.hidden,'');
  assert.equal(svg.children.length,0);
  assert.equal(svg.attributes['aria-label'],undefined);
  assert.equal(view.elements.get('curveZones').hidden,true);
  view.run(data,'clearAccount()');
  assert.equal(svg.dataset.signature,undefined);
});

test('chart viewports follow available width without scaling label size on resize', () => {
  const view = dashboard(), data = settingsSnapshot();
  view.run(data);
  const current = view.elements.get('currentChart'), limit = view.elements.get('limitChart');
  for (const width of [640, 300, 238]) {
    current.clientWidth = limit.clientWidth = width;
    view.run(data, 'state.activePage="dashboard"; redrawPageCharts(); state.activePage="settings"; redrawPageCharts();');
    const discharge = limit.children.find(el => el.tag === 'text' && el.textContent === 'Discharge');
    assert.ok(Number(discharge.attributes.x) + 64 <= width);
    assert.equal(current.attributes.viewBox, `0 0 ${width} 260`);
    assert.equal(limit.attributes.viewBox, `0 0 ${width} 220`);
    for (const svg of [current,limit]) {
      const labels = svg.children.filter(el => el.tag === 'text');
      assert.ok(labels.length > 4);
      assert.ok(labels.every(el => el.attributes['font-size'] === '12'));
    }
  }
});

test('port labels use hardware identifiers and preserve selection eligibility', async () => {
  const view = dashboard();
  const ports = [
    {device:'COM1', vid:0x303a, pid:0x1001, serial_number:'test-001'},
    {device:'COM2', vid:0x303a, pid:0x1001},
    {device:'COM4', vid:null, pid:null, hwid:'n/a'},
  ];
  view.context.fetch = async () => ({ok:true, json:async () => ({ports})});
  await vm.runInContext('refreshPorts()', view.context);
  const options = view.elements.get('portSelect').children.slice(1);
  assert.deepEqual(options.map(o => o.textContent), ['COM1 · test-001','COM2 · 303A:1001','COM4']);
  assert.deepEqual(options.map(o => o.disabled), [false,true,true]);
});

test('pack geometry and shunt direction visibility follow independent capabilities', () => {
  const view = dashboard(), data = v1Snapshot();
  data.telemetry.SDIR = 0;
  data.telemetry.PCFG = {cell:100, series:16, parallel:2, pack:200, known:true};
  data.updated_at.SDIR = data.updated_at.PCFG = new Date().toISOString();
  view.run(data, 'state.auth={authenticated:true, role:"operator"}');
  for (const [geometry, direction] of [[false,true],[true,false],[true,true],[false,false]]) {
    Object.assign(data.profile.features, {pack_config:geometry, direction});
    view.run(data);
    assert.equal(view.elements.get('packConfiguration').hidden, !geometry);
    assert.equal(view.elements.get('capacityForm').hidden, geometry);
    assert.equal(view.elements.get('directionSettings').hidden, !direction);
    assert.equal(view.elements.get('applyDirection').disabled, !direction);
    assert.equal(view.elements.get('applyGeometry').disabled, !geometry);
  }
  Object.assign(data.profile.features, {pack_config:true, direction:true});
  view.run(data, 'state.auth.role="viewer"; render(snapshot)');
  assert.equal(view.elements.get('applyDirection').disabled, true);
  assert.equal(view.elements.get('applyGeometry').disabled, true);
});

test('controller changes clear Settings feedback and discard late command results', async () => {
  const view = dashboard(), data = v1Snapshot();
  view.run(data, 'state.auth={authenticated:true,role:"operator"}; render(snapshot)');
  let finish;
  view.context.fetch = () => new Promise(resolve => { finish = resolve; });
  const pending = vm.runInContext('sendCurrentCommand("GET+CAPA")', view.context);
  view.elements.get('settingsResult').textContent = 'Got SoC';
  data.command_control.generation = 2;
  view.run(data);
  assert.equal(view.elements.get('settingsResult').textContent, '');
  finish({ok:true, json:async () => ({operation:{id:'test', status:'confirmed', command:'GET+CAPA'}})});
  await pending;
  assert.equal(view.elements.get('settingsResult').textContent, '');
  view.elements.get('settingsResult').textContent = 'Got capacity';
  data.connection.connected = false;
  view.run(data);
  assert.equal(view.elements.get('settingsResult').textContent, '');
});

test('applicable fields and native required constraints follow the verified profile', () => {
  const view = dashboard(), thermal = {};
  const html = fs.readFileSync(path.join(__dirname, '../server/static/index.html'), 'utf8');
  assert.match(html, /id="controllerTitle">Battery Management System</);
  const required = [...html.matchAll(/<input type="number" id="limit([A-Z]{4})"[^>]+required/g)].map(match => match[1]);
  assert.equal(required.length,14);
  view.context.document.querySelectorAll = selector => selector === '.temperature-settings' ? [thermal] : [];
  for (const schema of ['v1','v2','v1']) {
    const model = settingsSnapshot(schema);
    model.profile.name = 'LE_BMS_A_' + schema.toUpperCase() + '_Central';
    view.run(model, 'state.auth={authenticated:true,role:"operator"}; render(snapshot)');
    assert.equal(view.elements.get('deviceModel').textContent, model.profile.name);
    assert.equal(view.elements.has('controllerTitle'), false);
    assert.equal(thermal.disabled, schema === 'v1');
    for (const id of required) {
      const input = view.elements.get('limit'+id);
      assert.equal(input.disabled, id.endsWith('SOC') || (schema === 'v1' && id.includes('T')));
      assert.ok(input.disabled || input.value !== '', id + ' blocks a valid native submit');
    }
  }
  view.run(settingsSnapshot(), 'clearProtection()');
  for (const id of required) assert.equal(view.elements.get('limit'+id).disabled,true);
});

test('Read preserves the desired value and Review works while enabled without sending Set', async () => {
  const view = dashboard(), data = settingsSnapshot(), calls = [];
  data.derived.protection_save_until = null;
  data.derived.operation = {permission:1, valid_until:new Date(Date.now()+5000).toISOString()};
  view.run(data, 'state.auth={authenticated:true,role:"operator"}; render(snapshot)');
  view.context.request = async (route, options) => {
    if (route === '/api/state') return data;
    const command = JSON.parse(options.body).command;
    calls.push(command);
    return {operation:{command,status:'confirmed',created_at:1700000000}};
  };
  view.run(data,'api=request; $("limitCNAM").value="190"; state.protection.edited.add("cnam"); render(snapshot)');
  for (const action of ['read','review']) {
    await vm.runInContext('protectionAction("'+action+'")', view.context);
    assert.equal(view.elements.get('limitCNAM').value, '190');
    assert.match(view.elements.get('deviceCNAM').textContent,/Unsent · Currently: 200 A/);
    assert.ok('data-unsent' in view.elements.get('limitCNAM').attributes);
  }
  assert.ok(!view.elements.get('protectionReview').hidden);
  assert.equal(view.elements.get('protectionBlock').textContent,'Disable operation before setting limits.');
  assert.deepEqual(calls,['GET+PRMS','GET+PRMS']);
  await vm.runInContext('protectionAction("save")',view.context);
  assert.equal(calls.length,2);
  view.run(data,'$("limitCNAM").value=""; render(snapshot)');
  assert.match(view.elements.get('deviceCNAM').textContent,/Invalid edit/);
  assert.equal(view.elements.get('protectionReview').hidden,true);
});

test('stale or superseded review never authorizes a protection write', async () => {
  for (const change of ['revision','edit','stale','missing','controller','viewer']) {
    const view = dashboard(), data = settingsSnapshot();
    view.run(data,'state.auth={authenticated:true,role:"operator"}; render(snapshot); $("limitCNAM").value="190"; state.protection.edited.add("cnam"); render(snapshot)');
    let release;
    view.context.request = async route => {
      if (route === '/api/state') return data;
      await new Promise(resolve => { release=resolve; });
      return {operation:{command:'GET+PRMS',status:'confirmed',created_at:1700000000}};
    };
    const review=vm.runInContext('api=request; protectionAction("review")',view.context);
    if (change==='revision') data.telemetry.PRMS.rev++;
    if (change==='edit') view.run(data,'state.protection.editVersion++; $("limitCNAM").value="189"');
    if (change==='stale') data.updated_at.PRMS=new Date(Date.now()-61000).toISOString();
    if (change==='missing') delete data.updated_at.PRMS;
    if (change==='controller') data.command_control.controller_context='another-controller';
    if (change==='viewer') view.run(data,'state.auth.role="viewer"');
    view.run(data);
    release();
    await review;
    assert.equal(view.elements.get('saveProtection').disabled,true,change);
    assert.equal(view.elements.get('protectionReview').hidden,true,change);
  }
});

test('Set keeps verified operation history distinct from subsequent device observations', async () => {
  for (const result of ['match','newer','refresh failure','unknown','unverified']) {
    const view=dashboard(), data=settingsSnapshot(), calls=[];
    let submitted=false;
    view.run(data,'state.auth={authenticated:true,role:"operator"}; render(snapshot); $("limitCNAM").value="190"; state.protection.edited.add("cnam"); render(snapshot)');
    view.context.request = async (route,opts,report) => {
      if (route==='/api/state') {
        if (submitted && result==='refresh failure') throw new Error('Network unavailable');
        return data;
      }
      const body=JSON.parse(opts.body); calls.push(body);
      const op={command:body.command, created_at:1700000000, status:'confirmed'};
      if (body.command.startsWith('SET+')) {
        submitted=true;
        assert.equal(body.controller_context,'test-context');
        const saved={...data.telemetry.PRMS, rev:1, cnam:190};
        data.telemetry.PRMS={...saved};
        if (result==='newer') Object.assign(data.telemetry.PRMS,{rev:2,cnam:185});
        if (result==='refresh failure') data.telemetry.PRMS={...saved,rev:0,cnam:200};
        view.run(data); // a WebSocket observation may precede the command response
        if (result==='unknown') {
          report({...op,status:'uncertain'});
          throw new Error('Mandatory readback mismatch');
        }
        if (result!=='unverified') op.verified_settings=saved;
      }
      return {operation:op};
    };
    await vm.runInContext('api=request; protectionAction("review")',view.context);
    await vm.runInContext('protectionAction("save")',view.context);
    assert.equal(calls.length,2);
    const summary=view.elements.get('protectionResult').textContent;
    if (['match','newer','refresh failure'].includes(result)) assert.match(summary,/confirmed · revision 1 at /);
    else assert.doesNotMatch(summary,/confirmed · revision/);
    assert.equal(view.elements.get('protectionReview').hidden,true);
    const field=view.elements.get('deviceCNAM').textContent;
    if (result==='match') assert.equal(field,'Currently: 190 A');
    if (result==='newer') assert.match(field,/Review current value · Currently: 185 A/);
    if (result==='refresh failure') assert.match(view.elements.get('protectionReceipt').textContent,/Awaiting/);
    if (result==='unknown' || result==='unverified') assert.match(field,/Unverified edit/);
  }
});

test('fixed shunt scale, proportional tiny bars and pulses on new live stream receipts only', () => {
  const view=dashboard(), data=snapshot();
  const at=Date.parse(data.updated_at.ISHN), advance=clock(view,at);
  data.derived.shunts[1].cumulative_amps=.35;
  view.run(data);
  const svg=view.elements.get('currentChart');
  const bars=()=>svg.children.filter(el=>el.tag==='rect');
  const ticks=svg.children.filter(el=>el.tag==='text' && el.attributes['text-anchor']==='end').map(el=>el.textContent);
  assert.deepEqual(ticks,['-300','-150','0','150','300']);
  assert.equal(Number(bars()[0].attributes.height),0);
  assert.ok(Math.abs(Number(bars()[1].attributes.height)-.35/300*84)<1e-9);
  assert.ok(bars().every(el=>el.animations.length===0));
  advance(500);
  data.updated_at.ISHN=new Date(at+500).toISOString(); view.run(data);
  assert.ok(bars().every(el=>el.animations.length===1));
  const drawn=bars()[1];
  view.run(data);
  assert.equal(bars()[1],drawn);
  assert.equal(drawn.animations.length,1);
  data.derived.shunts[1].cumulative_fresh=false; view.run(data);
  assert.equal(bars()[1].animations.length,0);
  data.derived.shunts[1].cumulative_fresh=true; view.run(data);
  assert.equal(bars()[1].animations.length,0);
  view.context.matchMedia=()=>({matches:true});
  advance(500); data.updated_at.ISHN=new Date(at+1000).toISOString(); view.run(data);
  assert.ok(bars().every(el=>el.animations.length===0));
  data.derived.shunts[1].cumulative_amps=350;
  view.run(data);
  assert.equal(Number(bars()[1].attributes.height),84);
  assert.match(svg.attributes['aria-label'],/350.000 A · live/);
});

test('protection chart keeps a 300 A axis after normal limits change', () => {
  const view=dashboard(), data=settingsSnapshot();
  for (const amps of [100,200]) {
    Object.assign(data.telemetry.PRMS,{cnam:amps,csam:50,dnam:amps,dsam:50});
    view.run(data);
    const labels=view.elements.get('limitChart').children.filter(el=>el.tag==='text' &&
      el.attributes['text-anchor']==='end' && /^\d+$/.test(el.textContent)).map(el=>el.textContent);
    assert.deepEqual(labels,['0','100','200','300']);
  }
});

test('closing the review or pressing Escape preserves the draft and invalidates Set', async () => {
  const view=dashboard(); bindings(view);
  view.context.fetch=async()=>({ok:true,json:async()=>({authenticated:false})});
  await vm.runInContext('boot()',view.context);
  const data=settingsSnapshot(), calls=[];
  view.run(data,'state.auth={authenticated:true,role:"operator"}; render(snapshot); $("limitCNAM").value="190"; state.protection.edited.add("cnam"); render(snapshot)');
  view.context.request=async(route,opts)=>{
    if(route==='/api/state') return data;
    const command=JSON.parse(opts.body).command;calls.push(command);
    return {operation:{command,status:'confirmed'}};
  };
  for(const escape of [false,true]) {
    await vm.runInContext('api=request; protectionAction("review")',view.context);
    const dialog=view.elements.get('protectionReview');
    assert.ok(dialog.open);
    if(escape) {
      let prevented=false;
      dialog.handlers.cancel({preventDefault(){prevented=true;}});
      assert.ok(prevented);
    } else view.elements.get('closeProtection').handlers.click();
    assert.equal(dialog.open,false);
    assert.ok(view.elements.get('reviewProtection').focused);
    assert.equal(view.elements.get('limitCNAM').value,'190');
    await vm.runInContext('protectionAction("save")',view.context);
    assert.ok(view.elements.get('saveProtection').disabled);
  }
  assert.deepEqual(calls,['GET+PRMS','GET+PRMS']);
});

test('server-clock receipts survive browser skew and expire without new observations', () => {
  const view = dashboard(), data = settingsSnapshot();
  const at = Date.now();
  data.profile.features.operation = true;
  for (const key of ['PSOC','SVAL','SOUR','CCLA','DCLA','PRMS','ISHN','CFRESH','ICLK','IPCK']) data.updated_at[key] = new Date(at).toISOString();
  Object.assign(data.telemetry, {CCLA:200,DCLA:250,ICLK:false,IPCK:-1.23});
  data.telemetry.SOUR.commissioned = true;
  data.derived.integration = {observed_at:new Date(at).toISOString(),connected_verified:true,
    soc:{value_percent:80, trusted:true, quality:'runtime_estimate', valid_until:new Date(at+6000).toISOString()}};
  data.derived.operation = {permission:1,valid_until:new Date(at+6000).toISOString()};
  const advance = clock(view, at - 70000);
  view.run(data, 'receiveSnapshot(snapshot)');
  assert.equal(view.elements.get('CCLA').textContent, '200 A');
  assert.equal(view.elements.get('PSOC_RING').textContent, '80.00 %');
  assert.equal(view.elements.get('sourceStatus').hidden, true);
  assert.equal(view.elements.get('operationPermission').textContent, 'ENABLED');
  assert.equal(view.elements.get('IPCK').textContent, '-1.23 A');
  view.context.Date.now = () => at + 7200000;
  advance(3100); view.run(data,'refreshAgeChips()');
  assert.equal(view.elements.get('IPCK').textContent,'Unavailable');
  assert.equal(view.elements.get('CCLA').textContent,'200 A');
  advance(3000); view.run(data,'render(snapshot); refreshAgeChips()');
  assert.equal(view.elements.get('CCLA').textContent,'Unavailable');
  assert.equal(view.elements.get('sourceStatus').textContent,'Controller status unavailable');
  assert.equal(view.elements.get('PSOC_RING').textContent,'--');
  assert.equal(view.elements.get('operationPermission').textContent,'Unavailable');
  // A delayed copy must not renew the deadlines.
  view.run(structuredClone(data),'receiveSnapshot(snapshot)');
  assert.equal(view.elements.get('CCLA').textContent,'Unavailable');
  data.derived.integration.observed_at = new Date(at+6100).toISOString();
  data.updated_at.CCLA = new Date(at+6200).toISOString();
  advance(300); view.run(data);
  assert.equal(view.elements.get('CCLA').textContent,'Unavailable');
  data.derived.integration.observed_at = 'invalid';
  view.run(data);
  assert.equal(view.elements.get('operationPermission').textContent,'Unavailable');
  assert.equal(view.elements.get('PSOC_RING').textContent,'--');
});

test('protection matches are tied to verified current readbacks and resolved edits', () => {
  const view=dashboard(), data=settingsSnapshot();
  const at=Date.parse(data.updated_at.PRMS), advance=clock(view, at);
  view.run(data);
  const note=view.elements.get('deviceCNAM'), badge=view.elements.get('protectionReceipt');
  assert.ok('data-match' in note.attributes);
  assert.equal(note.textContent,'Currently: 200 A');
  assert.equal(badge.textContent,'Last Synced: '+vm.runInContext('shortTimestamp('+at+')',view.context));
  view.run(data,'$("limitCNAM").value="190"; state.protection.edited.add("cnam"); renderProtection(snapshot)');
  assert.ok(!('data-match' in note.attributes));
  view.run(data,'$("limitCNAM").value="200"; state.protection.unresolved.add("cnam"); renderProtection(snapshot)');
  assert.match(note.textContent,/Unverified edit/);
  assert.ok(!('data-match' in note.attributes));
  view.run(data,'state.protection.unresolved.clear();');
  data.telemetry.PRMS.fault=1;view.run(data);
  assert.ok(!('data-match' in note.attributes));
  data.telemetry.PRMS.fault=0;advance(60000);view.run(data,'refreshAgeChips()');
  assert.match(note.textContent,/Stale/);
  assert.ok(!('data-match' in note.attributes));
  data.connection.verified=false; view.run(data);
  assert.ok(!('data-match' in note.attributes));
  assert.match(note.textContent,/Unavailable/);
});

test('BMS geometry labels preserve drafts on Read and withhold matches on stale or unknown data', async () => {
  const view=dashboard(), data=settingsSnapshot(), at=Date.now(), advance=clock(view,at);
  data.profile.features.pack_config=true;
  data.telemetry.PCFG={cell:314,series:16,parallel:6,pack:1884,known:true};
  data.updated_at.PCFG=new Date(at).toISOString();
  view.run(data,'state.auth={authenticated:true,role:"operator"}; render(snapshot)');
  const box=key=>view.elements.get('geometry-'+key);
  for(const key of ['cell','series','parallel']) assert.ok('data-match' in box(key).attributes);
  view.run(data,'$("parallelInput").value="5"; state.configEdited.add("parallelInput"); renderPackPreview()');
  assert.equal(box('parallel').textContent,'Unsent · Currently: 6');
  assert.ok(!('data-match' in box('parallel').attributes));
  advance(60000); view.run(data, 'refreshAgeChips()');
  assert.match(box('cell').textContent,/Stale/);
  assert.ok(!('data-match' in box('cell').attributes));
  const calls=[];
  view.context.request=async (path,opts)=>{
    if(path==='/api/state') return data;
    const command=JSON.parse(opts.body).command; calls.push(command);
    data.updated_at.PCFG=new Date(at+60000).toISOString();
    return {operation:{command,status:'confirmed'}};
  };
  await vm.runInContext('api=request; sendCurrentCommand("GET+PCFG")',view.context);
  assert.deepEqual(calls,['GET+PCFG']);
  assert.ok('data-match' in box('cell').attributes);
  assert.equal(view.elements.get('parallelInput').value,'5');
  assert.equal(box('parallel').textContent,'Unsent · Currently: 6');
  data.command_control.writes_paused=true;view.run(data);
  assert.ok(!('data-match' in box('series').attributes));
  data.telemetry.PCFG.known=false;view.run(data);
  for(const key of ['cell','series','parallel']) {
    assert.match(box(key).textContent,/Unavailable/);
    assert.ok(!('data-match' in box(key).attributes));
  }
});

test('fixed voltage preview includes both directional plateaus outside the cutoffs and fills its SVG height', () => {
  const view=dashboard(), data=settingsSnapshot();
  view.run(data);
  const chart=view.elements.get('limitChart');
  chart.clientWidth=238;chart.clientHeight=410;
  view.run(data,'renderProtection(snapshot)');
  assert.equal(chart.attributes.viewBox,'0 0 238 410');
  const ticks=chart.children.filter(c=>c.tag==='text' && /^\d\.\d$/.test(c.textContent));
  assert.deepEqual(ticks.map(t=>t.textContent),['2.9','3.0','3.1','3.2','3.3','3.4','3.5','3.6','3.7']);
  const path=key=>chart.children.find(c=>c.tag==='path' && c.attributes.class==='limit-line '+key+'-line').attributes.d;
  const p=data.telemetry.PRMS;
  const y=amps=>370-amps/300*(370-44);
  assert.ok(path('charge').startsWith('M38,'+y(p.cnam)));
  assert.ok(path('discharge').startsWith('M38,370'));
  assert.ok(path('charge').endsWith('V370.00H226'));
  assert.ok(path('discharge').endsWith('V'+y(p.dnam).toFixed(2)+'H226'));
});

test('only a verified active serial connection gets the green port label', () => {
  const view=dashboard(), data=settingsSnapshot();
  data.connection.port='COM8';
  view.run(data);
  const badge=view.elements.get('connectionBadge');
  assert.equal(badge.textContent,'Connected: COM8');assert.equal(badge.className,'badge connected');
  for(const status of [{verified:false},{verified:true,disconnecting:true},{disconnecting:false,connected:false}]) {
    Object.assign(data.connection,status);view.run(data);
    assert.equal(badge.textContent,'Not Connected');assert.equal(badge.className,'badge offline');
  }
});

test('geometry write needs a confirmed matching readback before it can show a match', async () => {
  for (const outcome of ['match','mismatch','wrong-read','uncertain']) {
    const view=dashboard(), data=settingsSnapshot();
    data.profile.features.pack_config=true;
    data.telemetry.PCFG={cell:200,series:16,parallel:4,pack:800,known:true};
    data.updated_at.PCFG=new Date().toISOString();
    view.run(data,'state.auth={authenticated:true,role:"operator"}; render(snapshot); $("cellCapacityInput").value="220"; state.configEdited.add("cellCapacityInput")');
    const calls=[];
    view.context.request=async (route,options,report) => {
      if(route==='/api/state') return data;
      const command=JSON.parse(options.body).command; calls.push(command);
      if(command.startsWith('SET')) {
        assert.ok(!('data-match' in view.elements.get('geometry-series').attributes));
        if(outcome==='uncertain') {
          report({command,status:'uncertain'});throw Error('uncertain');
        }
      } else {
        data.telemetry.PCFG.cell=outcome==='mismatch'?210:220;
        data.telemetry.PCFG.pack=data.telemetry.PCFG.cell*4;
        data.updated_at.PCFG=new Date().toISOString();
        const cell=outcome==='wrong-read'?210:data.telemetry.PCFG.cell;
        return {operation:{status:'confirmed',command,reply:`OK+PCFG=cell=${cell},series=16,parallel=4,pack=${cell*4},known=1`}};
      }
      return {operation:{status:'confirmed',command}};
    };
    await vm.runInContext('api=request; sendPackCommand("SET+PCFG=220:16:4","GET+PCFG")',view.context);
    assert.equal(view.elements.get('cellCapacityInput').value,'220');
    const note=view.elements.get('geometry-cell');
    if(outcome==='match') {
      assert.equal(note.textContent,'Currently: 220 Ah');assert.ok('data-match' in note.attributes);
    } else {
      assert.match(note.textContent,/Unverified edit/);assert.ok(!('data-match' in note.attributes));
      assert.doesNotMatch(view.elements.get('settingsResult').textContent,/Saved cell configuration/);
    }
    assert.equal(calls.length,outcome==='uncertain'?1:2);
  }
});

test('stale readbacks stay amber beside red drafts; uncertain writes stay explicit across polls', () => {
  const view=dashboard(), data=settingsSnapshot();
  const stamp=new Date().toISOString();
  data.updated_at.PRMS=data.updated_at.PCFG=stamp;
  data.telemetry.PCFG={known:true,cell:314,series:16,parallel:6,pack:1884};
  data.profile.features.pack_config=true;
  const advance=clock(view,Date.parse(stamp));
  view.run(data);
  view.run(data,'$("limitCNAM").value="180"; state.protection.edited.add("cnam"); $("parallelInput").value="5"; state.configEdited.add("parallelInput")');
  advance(60000); view.run(data,'refreshAgeChips()');
  const fields=[['deviceCNAM','limitCNAM'],['geometry-parallel','parallelInput']];
  for(const [box,input] of fields){
    const read=view.elements.get(box);
    assert.match(read.textContent,/Unsent.*Stale/);
    assert.ok('data-stale' in read.attributes);
    assert.ok(!('data-unsent' in read.attributes) && !('data-match' in read.attributes));
    assert.ok('data-unsent' in view.elements.get(input).attributes);
  }
  view.run(data,'state.packChecks.PCFG="Unverified edit"; state.protection.unresolved.add("cnam"); refreshAgeChips()');
  for(const [box] of fields){
    const read=view.elements.get(box);
    assert.match(read.textContent,/Unverified edit.*Stale/);
    assert.ok('data-unsent' in read.attributes && !('data-stale' in read.attributes));
  }
  data.telemetry.PCFG={known:true,cell:300,series:16,parallel:5,pack:1500};
  data.updated_at.PCFG=new Date(Date.parse(stamp)+60000).toISOString();
  view.run(data,'receiveSnapshot(snapshot)');
  assert.equal(view.elements.get('cellCapacityInput').value,'300');
  assert.equal(view.elements.get('parallelInput').value,'5');
  assert.match(view.elements.get('geometry-parallel').textContent,/Unverified edit · Currently: 5/);
  assert.ok(!('data-match' in view.elements.get('geometry-parallel').attributes));
});

test('hard cutoff lines follow BMS voltages independently of draft taper thresholds', () => {
  const view=dashboard(), data=settingsSnapshot();
  data.telemetry.PRMS.clcv=3020; data.telemetry.PRMS.chcv=3580;
  view.run(data);
  const chart=view.elements.get('limitChart');
  chart.clientWidth=238; chart.clientHeight=410;
  const check=()=>{
    const lines=chart.children.filter(el=>el.tag==='line' && el.attributes.class==='hard-cutoff-line');
    assert.equal(lines.length,2);
    for(const [i,mv] of [3020,3580].entries()){
      const pos=38+(mv-2900)/800*(238-12-38), coords=lines[i].attributes;
      assert.equal(Number(coords.x1),pos); assert.equal(Number(coords.x2),pos);
      assert.equal(Number(coords.y1),44); assert.equal(Number(coords.y2),370);
    }
    assert.equal(view.elements.get('cutoffValues').textContent,'Low 3.020 V · High 3.580 V');
  };
  view.run(data,'renderProtection(snapshot)'); check();
  view.run(data,'$("limitSLCV").value="3.100"; state.protection.edited.add("slcv"); renderProtection(snapshot)'); check();
  view.run(data,'$("limitSLCV").value=""; renderProtection(snapshot)');
  assert.equal(chart.children.length,0);
  assert.equal(view.elements.get('curveZones').hidden,true);
});

test('master button sends only the displayed eligible operation on an explicit click', async () => {
  const view=dashboard(), data=v1Snapshot(), at=Date.now(), advance=clock(view,at);
  data.profile.features.operation=true;
  data.command_control.capabilities.push('txn_oper');
  data.derived.operation={permission:0, valid_until:new Date(at+6000).toISOString(),
    enable_until:new Date(at+4000).toISOString()};
  const calls=[];
  view.context.submit=(command,read)=>calls.push([command,read]);
  view.run(data,'sendPackCommand=submit; state.auth={authenticated:true,role:"operator"}; render(snapshot)');
  const button=view.elements.get('operationToggle');
  const click=()=>vm.runInContext('submitMasterEnable()',view.context);
  assert.equal(button.textContent,'Enable Operation'); assert.deepEqual(calls,[]);
  advance(4000); await click(); assert.deepEqual(calls,[]);
  advance(2000); await click(); // A previously displayed Enable cannot turn into a Disable on this click.
  assert.deepEqual(calls,[]); assert.equal(button.textContent,'Disable Operation');
  assert.equal(view.elements.get('operationPermission').textContent,'Unavailable');
  await click(); assert.deepEqual(calls.pop(),['SET+OPER=0','GET+OPER']);
  for(const permission of [0,1]) {
    data.derived.operation={permission, valid_until:new Date(at+12000).toISOString(),enable_until:new Date(at+12000).toISOString()};
    view.run(data); assert.equal(button.textContent,permission?'Disable Operation':'Enable Operation');
    await click(); assert.deepEqual(calls.pop(),['SET+OPER='+(1-permission),'GET+OPER']);
  }
  view.run(data,'state.packRequests=1; state.operationPending="Disabling…"; applyPermissions()');
  assert.equal(button.disabled,true); assert.equal(button.textContent,'Disabling…');
  await click(); assert.deepEqual(calls,[]);
  view.run(data,'state.packRequests=0; state.operationPending=null; state.auth.role="viewer"; applyPermissions()');
  await click(); assert.deepEqual(calls,[]);
});

test('cell voltage plot draws nine fixed volt ticks, marks clipped readings and preserves their millivolt precision', () => {
  const view=dashboard(), data=snapshot();
  data.connection.verified = true; data.updated_at.VCEL = new Date().toISOString();
  data.derived.cells=[2801,3303,3759,3900].map((millivolts,i)=>({index:i+1, millivolts, stale:i===3}));
  view.run(data);
  const canvas=view.elements.get('voltageChart'), overflow=view.elements.get('cellVoltageOverflow');
  assert.equal(overflow.textContent,'Outside scale · C1: 2.801 V · C3: 3.759 V');
  assert.match(canvas.attributes['aria-label'],/C2: 3.303 V.*C4: Unavailable/);
  const labels=[],tips=[];
  const ctx=new Proxy({fillText:(text)=>labels.push(text), moveTo:(x,y)=>tips.push(y)},{
    get:(obj,key)=>obj[key]??(()=>{})
  });
  canvas.getContext=()=>ctx;
  canvas.getBoundingClientRect=()=>({width:640,height:260});
  view.context.getComputedStyle=()=>({getPropertyValue:()=> '#ffffff'});
  view.run(data,'paintCellBars($("voltageChart"), [2801,3303,3759,null], cellVoltageChart)');
  assert.deepEqual(labels.filter(t=>/^\d\.\d$/.test(t)),['2.9','3.0','3.1','3.2','3.3','3.4','3.5','3.6','3.7']);
  assert.ok(tips.includes(22) && tips.includes(214));
  for(const c of data.derived.cells) c.stale=true;
  view.run(data); assert.equal(overflow.hidden,true); assert.equal(overflow.textContent,'');
});

function graphEditor() {
  const view=dashboard(), data=settingsSnapshot();
  view.run(data,'state.auth={authenticated:true,role:"operator"}; render(snapshot); bindLimitGraph(); api=()=>{throw Error("unexpected graph command")}');
  const svg=view.elements.get('limitChart');
  svg.clientWidth=438; svg.clientHeight=384;
  svg.viewBox={baseVal:{width:438,height:384}};
  let captured=null;
  svg.setPointerCapture=id=>{captured=id;};
  svg.hasPointerCapture=id=>captured===id;
  svg.releasePointerCapture=()=>{captured=null;};
  // Screen coordinates are offset and scaled by the page.
  svg.getScreenCTM=()=>({inverse:()=>({x:31,y:47,scale:2})});
  view.context.DOMPoint=class {
    constructor(x,y){this.x=x;this.y=y;}
    matrixTransform(m){return {x:(this.x-m.x)/m.scale,y:(this.y-m.y)/m.scale};}
  };
  const handle=key=>svg.children.find(el=>el.attributes['data-limit-handle']===key);
  const event=(key,x=0,y=0)=>({target:{closest:()=>handle(key)?{dataset:{limitHandle:key},focus(){}}:null},
    clientX:x*2+31,clientY:y*2+47,pointerId:8,button:0,isPrimary:true,preventDefault(){}});
  view.run(data,'renderProtection(snapshot)');
  return {view,data,svg,handle,event,captured:()=>captured};
}

test('graph pointer edits draft amperes and millivolts, preserves offsets and stops on cancellation or baseline change', async ()=>{
  const {view,data,svg,handle,event,captured}=graphEditor();
  const actual=structuredClone(data.telemetry.PRMS);
  const pos=v=>38+(v-2900)/800*(438-50);
  const y=a=>344-a;
  svg.handlers.pointerdown(event('csam',pos(3400)+2,y(150)+1));
  assert.equal(captured(),8);
  svg.handlers.pointermove(event('csam',pos(3425)+2,y(135)+1));
  assert.equal(view.elements.get('limitSHCV').value,'3.425');
  assert.equal(view.elements.get('limitCSAM').value,'135');
  assert.match(view.elements.get('deviceCSAM').textContent,/Unsent · Currently: 150 A/);
  assert.equal(handle('csam').attributes['aria-valuetext'],'Charge taper · 135 A at 3.425 V');
  svg.handlers.pointercancel(event('csam'));
  svg.handlers.pointermove(event('csam',0,0));
  assert.equal(captured(),null);
  assert.equal(view.elements.get('limitCSAM').value,'135');
  assert.deepEqual(data.telemetry.PRMS,actual);
  view.context.request=async path=>path==='/api/state'?data:{operation:{command:'GET+PRMS',status:'confirmed'}};
  await vm.runInContext('api=request; protectionAction("read")',view.context);
  assert.equal(view.elements.get('limitCSAM').value,'135');
  svg.handlers.pointerdown(event('csam',pos(3425),y(135)));
  data.telemetry.PRMS.rev++;
  view.run(data,'render(snapshot)');
  svg.handlers.pointermove(event('csam',0,0));
  assert.equal(captured(),null); assert.equal(view.elements.get('limitCSAM').value,'135');
});

test('graph drag keeps its scale when unsent readbacks resize the preview', ()=>{
  const {view,svg,event}=graphEditor();
  const pos=v=>38+(v-2900)/800*(438-50);
  const y=a=>344-a;
  svg.handlers.pointerdown(event('csam',pos(3400),y(150)));
  svg.handlers.pointermove(event('csam',pos(3405),y(145)));
  // The browser may reflow the figure after adding the Unsent prefix.
  svg.viewBox.baseVal.width=450;
  svg.viewBox.baseVal.height=410;
  svg.getScreenCTM=()=>({inverse:()=>({x:31,y:50,scale:2})});
  svg.handlers.pointerup(event('csam',pos(3410),y(140)));
  assert.equal(view.elements.get('limitCSAM').value,'140');
  assert.equal(view.elements.get('limitSHCV').value,'3.410');
  // The next gesture starts with the resized geometry, not the previous basis.
  const resizedEvent=(mv,amps)=>({...event('csam'),
    clientX:(38+(mv-2900)/800*400)*2+31,
    clientY:(370-amps/300*326)*2+50});
  svg.handlers.pointerdown(resizedEvent(3410,140));
  svg.handlers.pointerup(resizedEvent(3420,130));
  assert.equal(view.elements.get('limitCSAM').value,'130');
  assert.equal(view.elements.get('limitSHCV').value,'3.420');
});

test('limit handles follow typed edits, keyboard steps and wire bounds; read-only and invalid graphs have no handles', ()=>{
  const {view,data,svg,handle,event}=graphEditor();
  for(const key of ['cnam','dnam','csam','dsam']) assert.equal(handle(key).attributes.role,'slider');
  const keypress=(name,key,shiftKey=false)=>svg.handlers.keydown({...event(name),key,shiftKey});
  view.run(data,'$("limitCNAM").value="180"; editProtectionFields(["cnam"])');
  assert.equal(handle('cnam').attributes['aria-valuenow'],'180');
  keypress('cnam','ArrowDown',true); assert.equal(view.elements.get('limitCNAM').value,'170');
  keypress('dsam','ArrowRight'); assert.equal(view.elements.get('limitSLCV').value,'3.151');
  keypress('dsam','ArrowDown',true); assert.equal(view.elements.get('limitDSAM').value,'190');
  const shcv=view.elements.get('limitSHCV');
  svg.handlers.pointerdown(event('csam',200,200));svg.handlers.pointermove(event('csam',-20000,-20000));
  assert.equal(shcv.value,'3.152'); assert.equal(view.elements.get('limitCSAM').value,'169');
  svg.handlers.lostpointercapture(event('csam'));
  svg.handlers.pointermove(event('csam',20000,20000)); assert.equal(shcv.value,'3.152');
  view.run(data,'$("limitCSAM").value=""; editProtectionFields(["csam"])');
  assert.equal(handle('csam'),undefined);
  view.run(data,'state.protection.edited.clear(); state.auth.role="viewer"; render(snapshot)');
  assert.equal(handle('cnam'),undefined);
  const disabledValue=view.elements.get('limitCNAM').value;
  keypress('cnam','ArrowDown');assert.equal(view.elements.get('limitCNAM').value,disabledValue);
});

test('hard cutoffs use actual fixed readbacks, per-field freshness and no editable or drag payload', () => {
  const html = fs.readFileSync(path.join(__dirname, '../server/static/index.html'), 'utf8');
  for (const role of ['viewer', 'operator', 'admin']) {
    const view = dashboard(), data = settingsSnapshot();
    data.telemetry.PRMS.clcv = 3025; data.telemetry.PRMS.chcv = 3575;
    view.run(data, `state.auth={authenticated:true,role:"${role}"}; render(snapshot)`);
    for (const [id, volts] of [['CLCV','3.025'], ['CHCV','3.575']]) {
      assert.match(html, new RegExp('<input[^>]+id="limit'+id+'"[^>]+ readonly'));
      assert.equal(view.elements.get('limit'+id).value, volts);
      const note = view.elements.get('device'+id);
      assert.equal(note.textContent, 'Currently: '+volts+' V');
      assert.ok('data-match' in note.attributes);
      assert.equal(vm.runInContext(`protectionKeys("v1").includes("${id.toLowerCase()}")`,view.context), false);
      assert.equal(vm.runInContext(`"${id.toLowerCase()}" in limitHandles`,view.context), false);
    }
    data.updated_at.PRMS = new Date(Date.now()-65000).toISOString();
    data.connection.last_connected_at = new Date(Date.now()-90000).toISOString();
    view.run(data);
    assert.ok('data-stale' in view.elements.get('deviceCLCV').attributes);
    assert.equal('data-match' in view.elements.get('deviceCLCV').attributes,false);
    data.connection.verified=false; view.run(data);
    assert.equal(view.elements.get('limitCHCV').value,'');
  }
});

test('master hint and status reflect confirmed permission, pending and stale stay neutral', () => {
  const view = dashboard(), data = settingsSnapshot();
  data.derived.operation = {permission:1, valid_until:new Date(Date.now()+6000).toISOString()};
  for (const [permission, text, color, hint, hintColor] of [
    [1,'ENABLED','good','To alter settings first disable here','bad'],
    [0,'DISABLED','bad','Edit settings below','good'],
    [null,'Unavailable','muted','','muted'],
  ]) {
    data.derived.operation.permission=permission;
    view.run(data);
    const status=view.elements.get('operationPermission'), help=view.elements.get('operationHint');
    assert.equal(status.textContent,text); assert.equal(status.style.color,'var(--'+color+')');
    assert.equal(help.textContent,hint); assert.equal(help.style.color,'var(--'+hintColor+')');
  }
  data.derived.operation.permission=0;
  view.run(data,'state.operationPending="Enabling…"; renderMasterEnable(snapshot)');
  assert.equal(view.elements.get('operationPermission').textContent,'Enabling…');
  assert.equal(view.elements.get('operationHint').textContent,'');
});

test('pack geometry uses only the live verified capacity capability and limits new proposals to 24P', () => {
  const view=dashboard(), data=v1Snapshot();
  data.command_control.verified=true;
  data.command_control.capabilities.push('pack_capacity_10000','txn_pcfg');
  data.profile.features.pack_config=true;
  view.run(data,'state.auth={authenticated:true,role:"operator"}; render(snapshot)');
  function draft(cell, parallel) {
    view.elements.get('cellCapacityInput').value=String(cell); view.elements.get('parallelInput').value=String(parallel);
    view.run(data,'renderPackPreview(snapshot)');
    return !view.elements.get('applyGeometry').disabled;
  }
  assert.ok(draft(314,24)); assert.equal(view.elements.get('geometryError').textContent,'');
  assert.equal(view.elements.get('capacityValue').textContent,'Currently: Unavailable');
  assert.ok(draft(2000,5)); assert.equal(draft(1,25),false); assert.equal(draft(2000,6),false);
  data.connection.disconnecting=true; view.run(data); assert.equal(draft(314,24),false);
  data.connection.disconnecting=false; data.command_control.capabilities=['txn_pcfg'];
  view.run(data); assert.equal(draft(314,24),false); assert.ok(draft(314,6));
});

test('serial log caps snapshots and clear history; Debug reuses DOM rows across identical receipts and rollover', () => {
  const view=dashboard(), data=snapshot();
  const row = seq => ({seq,at:'2026-12-10T00:00:00Z',line:'same',level:'ok',direction:'rx'});
  data.raw_log=Array.from({length:120},(_,i)=>row(i+1));
  view.run(data);
  assert.equal(vm.runInContext('state.latest.raw_log.length',view.context),100);
  assert.equal(view.elements.has('rawLog'),false);
  view.run(data,'state.activePage="debug"; render(snapshot)');
  const box=view.elements.get('rawLog'), initial=box.children.slice();
  assert.equal(initial.length,100);
  view.run(data);
  assert.ok(initial.every((node,i)=>node === box.children[i]));
  data.raw_log.push(row(121)); view.run(data);
  assert.equal(box.children.length,100);
  assert.ok(initial.slice(1).every((node,i)=>node === box.children[i]));
  view.run(data,'clearLogView()');
  assert.equal(box.children.length,0); assert.equal(vm.runInContext('state.logBaseline.length',view.context),100);
  data.raw_log.push(row(122),row(123)); view.run(data); assert.equal(box.children.length,2);
  view.run(data,'state.activePage="settings"');
  data.raw_log.push(row(124)); view.run(data); assert.equal(box.children.length,2);
  view.run(data,'state.activePage="debug"; renderLog(state.latest.raw_log)');
  assert.equal(box.children.length,3);
});

test('Pack status follows verified live direction and expires even when no snapshot arrives', () => {
  const data = v1Snapshot(), view = dashboard();
  const at = Date.parse(data.updated_at.SOUR), advance = clock(view, at);
  const stamp = new Date(at).toISOString();
  data.derived.integration = {observed_at:stamp, connected_verified:true};
  data.telemetry.ICLK = false;
  for (const key of ['STAT','IPCK','ICLK','ISHN','CFRESH']) data.updated_at[key] = stamp;
  const check = expected => {
    const badge = view.elements.get('STAT');
    assert.equal(badge.textContent, expected);
    assert.equal(badge.dataset.state, expected.toLowerCase());
  };
  for (const [status, current] of [['Idle',0], ['Discharging',-0.35], ['Charging',0.35]]) {
    Object.assign(data.telemetry, {STAT:status, IPCK:current});
    data.derived.shunts[1].raw_amps = current;
    view.run(data); check(status);
  }
  for (const [object, field, invalid] of [
    [data.telemetry,'STAT','invalid'], [data.telemetry,'STAT','Discharging'],
    [data.telemetry,'ICLK',true], [data.telemetry.SOUR,'cfresh',false],
    [data.telemetry.SOUR,'settings_fault',true], [data.connection,'verified',false],
    [data.connection,'connected',false], [data.connection,'disconnecting',true],
    [data.updated_at,'STAT',new Date(at-3001).toISOString()],
    [data.updated_at,'STAT',new Date(at+1).toISOString()],
    [data.updated_at,'STAT',undefined],
    [data.connection,'last_connected_at',new Date(at+1).toISOString()],
  ]) {
    const original = object[field];
    object[field] = invalid; view.run(data); check('Unavailable');
    object[field] = original; view.run(data); check('Charging');
  }
  advance(2500); view.run(data,'refreshAgeChips()'); check('Charging');
  advance(501); view.run(data,'refreshAgeChips()'); check('Unavailable');
});

test('capacity and direction boxes use verified receipts, preserve drafts and mark stale reads', () => {
  const data=v1Snapshot(), view=dashboard(), now=Date.now(), stamp=new Date(now).toISOString();
  const advance=clock(view,now);
  Object.assign(data.profile.features,{pack_config:true,direction:true});
  Object.assign(data.telemetry,{CAPA:900,PCFG:{known:true,cell:314,series:16,parallel:6,pack:1884},SDIR:0});
  Object.assign(data.updated_at,{PCFG:stamp,SDIR:stamp,CAPA:new Date(now-1000).toISOString()});
  view.run(data);
  const cap=view.elements.get('capacityValue'), dir=view.elements.get('shuntDirectionStatus');
  assert.equal(cap.textContent,'Currently: 1884 Ah'); assert.equal(dir.textContent,'Currently: Normal');
  assert.ok('data-match' in cap.attributes && 'data-match' in dir.attributes);
  view.run(data,'$("parallelInput").value="5"; $("shuntDirection").value="1"; state.configEdited.add("parallelInput"); state.configEdited.add("shuntDirection"); renderPackPreview()');
  assert.equal(cap.textContent,'Currently: 1884 Ah · Unsent'); assert.equal(dir.textContent,'Currently: Normal · Unsent');
  assert.ok(!('data-match' in cap.attributes) && !('data-match' in dir.attributes));
  advance(60001); view.run(data,'refreshAgeChips()');
  for (const box of [cap,dir]) {
    assert.match(box.textContent,/Stale/); assert.ok('data-stale' in box.attributes);
  }
  const later=new Date(now+60001).toISOString();
  data.updated_at.CAPA=data.updated_at.SDIR=later; data.telemetry.CAPA=850; data.telemetry.SDIR=1;
  view.run(data);
  assert.equal(cap.textContent,'Currently: 850 Ah · Unsent'); assert.equal(dir.textContent,'Currently: Reversed');
  assert.ok('data-match' in dir.attributes);
  assert.equal(view.elements.get('parallelInput').value,'5');
  data.command_control.verified=false; view.run(data);
  assert.match(cap.textContent,/Currently: Unavailable/); assert.match(dir.textContent,/Currently: Unavailable/);
  assert.ok(!('data-match' in cap.attributes) && !('data-match' in dir.attributes));
});

test('capacity and direction writes need correlated success, matching read reply and current device state', async () => {
  for (const [key, old, proposed, boxId] of [['SDIR',0,1,'shuntDirectionStatus'],['CAPA',800,900,'capacityValue']]) {
    for (const outcome of ['ok','wrong-read','uncertain']) {
      const data=v1Snapshot(), view=dashboard();
      data.profile.features.direction=true;
      data.telemetry[key]=old; data.updated_at[key]=new Date().toISOString();
      view.run(data,'state.auth={authenticated:true,role:"operator"}; render(snapshot)');
      const box=view.elements.get(boxId);
      view.context.request=async (path,opts,report)=>{
        if(path==='/api/state') return data;
        const cmd=JSON.parse(opts.body).command;
        if(cmd.startsWith('SET')) {
          assert.match(box.textContent,/Checking readback/); assert.ok(!('data-match' in box.attributes));
          if(outcome==='uncertain') {report({command:cmd,status:'uncertain'});throw Error('uncertain');}
          return {operation:{command:cmd,status:'confirmed'}};
        }
        data.telemetry[key]=proposed; data.updated_at[key]=new Date().toISOString();
        return {operation:{command:cmd,status:'confirmed',reply:'OK+'+key+'='+(outcome==='ok'?proposed:old)}};
      };
      await vm.runInContext(`api=request; sendPackCommand("SET+${key}=${proposed}", "GET+${key}")`,view.context);
      if(outcome==='ok') assert.ok('data-match' in box.attributes);
      else {
        data.telemetry[key]=proposed;view.run(data);
        assert.match(box.textContent,/Unverified edit/); assert.ok(!('data-match' in box.attributes));
      }
    }
  }
});

test('tab entry direction follows the selected tab through jumps and rapid reversals', () => {
  const view = dashboard(), doc = view.context.document;
  const html = fs.readFileSync(path.join(__dirname, '../server/static/index.html'), 'utf8');
  const names = [...html.matchAll(/data-page-target="([^"]+)"/g)].map(match => match[1]);
  assert.deepEqual(names, ['dashboard','temperature','settings','debug']);
  const buttons = names.map(name => {
    const button = doc.createElement('button');
    button.dataset.pageTarget = name;
    return button;
  });
  const pages = names.map(name => {
    const page = doc.getElementById('page-' + name);
    page.id = 'page-' + name;
    return page;
  });
  const entries = [];
  for (const el of [...buttons, ...pages]) {
    el.classList = {toggle: (cls, active) => { el.active = active; }};
  }
  for (const page of pages) {
    page.animate = (frames, options) => {
      const entry = {page, frames, options, canceled:false, cancel() { this.canceled = true; }};
      entries.push(entry);
      return entry;
    };
  }
  doc.querySelectorAll = sel => sel === '[data-page-target]' ? buttons : sel === '.page' ? pages : [];
  view.context.window = {addEventListener() {}};
  view.run(snapshot(), 'setupPageNavigation(); receiveSnapshot(snapshot)');
  buttons[0].handlers.click();
  assert.equal(entries.length, 0);
  for (const [index, dx] of [[1,16],[3,16],[2,-16],[3,16],[0,-16]]) {
    const previous = entries.at(-1);
    buttons[index].handlers.click();
    const entry = entries.at(-1);
    if (previous) assert.equal(previous.canceled, true);
    assert.equal(entry.page, pages[index]);
    assert.equal(entry.frames[0].transform, 'translateX('+dx+'px)');
    assert.equal(entry.options.duration, 160);
    assert.deepEqual(pages.map(p => p.active), pages.map(p => p === pages[index]));
    assert.equal(buttons[index].attributes['aria-current'], 'page');
    const count = entries.length;
    buttons[index].handlers.click();
    view.run(snapshot(), 'receiveSnapshot(snapshot)');
    assert.equal(entries.length, count);
    assert.equal(entry.canceled, false);
  }
});

function socSnapshot(legacy = true) {
  const data = v1Snapshot(), stamp = data.updated_at.SOUR;
  data.telemetry.PSOC = 80.1;
  data.telemetry.SVAL = true;
  data.updated_at.PSOC = data.updated_at.SVAL = stamp;
  if (!legacy) {
    data.profile.features.current_source = 'cumulative_nodes';
    data.profile.features.source_status = false;
    delete data.updated_at.SOUR;
    delete data.telemetry.SOUR;
  }
  data.derived.integration = {connected_verified:true, observed_at:stamp,
    soc:{value_percent:80.1, trusted:true, quality:legacy ? 'runtime_estimate' : 'trusted_cumulative',
      valid_until:new Date(Date.parse(stamp)+6000).toISOString()}};
  return data;
}

test('Settings SoC shows only the controller value, expires without traffic, and isolates connection and trust', () => {
  for (const legacy of [true,false]) {
    const data=socSnapshot(legacy), view=dashboard(), at=Date.parse(data.updated_at.PSOC);
    const advance=clock(view,at);
    view.run(data);
    const box=view.elements.get('socValue');
    view.run(data,'$("socInput").value="12"; refreshAgeChips()');
    assert.equal(box.textContent,'Currently: 80.10%');
    assert.ok('data-match' in box.attributes);
    for (const [obj,key,value] of [
      [data.telemetry,'SVAL',false], [data.derived.integration.soc,'trusted',false],
      [data.derived.integration,'settings_fault',true], [data.command_control,'writes_paused',true],
      [data.connection,'verified',false], [data.connection,'disconnecting',true],
      [data.updated_at,'SVAL',new Date(at+1).toISOString()],
      [data.connection,'last_connected_at',new Date(at+1).toISOString()],
      ...(legacy ? [[data.telemetry.SOUR,'settings_fault',true]] : [])
    ]) {
      const original=obj[key]; obj[key]=value; view.run(data); assert.ok(!('data-match' in box.attributes),key);
      obj[key]=original; view.run(data); assert.ok('data-match' in box.attributes,key);
    }
    for (const key of legacy ? ['SOUR','SVAL','PSOC'] : ['SVAL','PSOC']) {
      const original=data.updated_at[key];
      data.updated_at[key]=new Date(at-6000).toISOString(); view.run(data);
      assert.ok('data-stale' in box.attributes,key); assert.ok(!('data-match' in box.attributes));
      data.updated_at[key]=original;
    }
    advance(6000); view.run(data,'refreshAgeChips()');
    assert.equal(box.textContent,'Currently: 80.10% · Stale'); assert.ok('data-stale' in box.attributes);
    data.connection.connected=false; view.run(data); assert.equal(box.textContent,'Currently: Unavailable');
  }
});

test('an SoC anchor keeps its broker outcome separate from the next live measurement', async () => {
  for (const outcome of ['confirmed','uncertain','rejected']) {
    const view=dashboard(), data=socSnapshot(), at=Date.parse(data.updated_at.PSOC);
    clock(view,at); view.run(data);
    const box=view.elements.get('socValue');
    view.context.request=async(path,opts,report)=>{
      const command=JSON.parse(opts.body).command;
      assert.equal(command,'SET+PSOC=5000');
      assert.equal(box.textContent,'Currently: 80.10% · Setting SoC…'); assert.ok(!('data-match' in box.attributes));
      const operation={command,status:outcome,completed_at:at/1000}; report(operation);
      if(outcome!=='confirmed') throw Error(outcome);
      return {operation};
    };
    await vm.runInContext('api=request; sendCurrentCommand("SET+PSOC=5000")',view.context);
    if(outcome==='confirmed') assert.match(box.textContent,/Awaiting readback/);
    else if(outcome==='uncertain') assert.match(box.textContent,/Unverified edit/);
    assert.equal('data-match' in box.attributes,outcome==='rejected');
    data.telemetry.PSOC=data.derived.integration.soc.value_percent=50.01;
    data.updated_at.PSOC=data.derived.integration.observed_at=new Date(at+5).toISOString(); view.run(data);
    assert.match(box.textContent,/Currently: 50.01%/);
    assert.equal('data-match' in box.attributes,outcome!=='uncertain');
  }
});

test('Dashboard SoC pulse follows verified pack direction and trust while fill follows only SoC', () => {
  const view=dashboard(), data=socSnapshot(), at=Date.parse(data.updated_at.PSOC), advance=clock(view,at);
  view.context.matchMedia=()=>({matches:true});
  const stamp=data.updated_at.PSOC;
  data.telemetry.ICLK=false;
  for (const key of ['STAT','IPCK','ICLK','ISHN','CFRESH']) data.updated_at[key]=stamp;
  for (const [direction,current] of [['Charging',0.3],['Discharging',-0.3],['Idle',0]]) {
    Object.assign(data.telemetry,{STAT:direction,IPCK:current});
    data.derived.shunts[1].raw_amps=current;
    view.run(data);
    const bar=view.elements.get('socRing');
    assert.equal(bar.dataset.flow,direction.toLowerCase()); assert.ok('data-trusted' in bar.attributes);
    assert.equal(bar.style['--soc-fill'],'80.1%');
  }
  data.derived.shunts[1].raw_amps=data.telemetry.IPCK=0.3; data.telemetry.STAT='Charging';
  data.derived.integration.soc.trusted=false; view.run(data);
  const bar=view.elements.get('socRing');
  assert.equal(bar.dataset.flow,'charging'); assert.ok(!('data-trusted' in bar.attributes));
  data.derived.integration.soc.trusted=true;
  advance(3100); view.run(data,'refreshAgeChips()'); assert.equal(bar.dataset.flow,'unavailable');
  assert.equal(bar.style['--soc-fill'],'80.1%');
  advance(3000); view.run(data,'refreshAgeChips()'); assert.ok(!('data-trusted' in bar.attributes));
  data.connection.connected=false; view.run(data);
  assert.equal(bar.dataset.flow,'unavailable'); assert.ok(!('data-trusted' in bar.attributes));
});

test('Pack temperature uses the verified external profile default', () => {
  const view=dashboard(), data=v1Snapshot();
  data.profile.features.victron_temperature_default_c=10;
  data.telemetry.TEMP=Array(384).fill(42);
  view.run(data);
  const tile=view.elements.get('packTemperature');
  assert.equal(tile.textContent,'10 °C');
  data.connection.verified=false; view.run(data);
  assert.equal(tile.textContent,'Unavailable');
  data.connection.verified=true; delete data.profile.features.victron_temperature_default_c; view.run(data);
  assert.equal(tile.textContent,'Unavailable');
});

test('Pack average uses certified measured channels and expires retained TEMP arrays', () => {
  for (const stride of [24,16]) {
    const view=dashboard(), data=snapshot(), now=Date.now(), advance=clock(view,now);
    const stamp=offset=>new Date(now+offset).toISOString();
    data.connection.verified=true;
    data.profile={name:'V2',features:{temperature_source:'b_nodes',protection:'v2'}};
    data.telemetry.TCLN=0; data.telemetry.TLCK=false;
    data.telemetry.TEMP=Array(16*stride).fill(100);
    for (let i=0;i<data.telemetry.TEMP.length;i++) if(i%stride<16) data.telemetry.TEMP[i]=null;
    data.telemetry.TEMP[0]=-4; data.telemetry.TEMP[1]=0; data.telemetry.TEMP[15*stride+15]=10;
    Object.assign(data.updated_at,{ICLK:stamp(-3),TCLN:stamp(-2),TLCK:stamp(-1),TEMP:stamp(0)});
    view.run(data);
    const tile=view.elements.get('packTemperature');
    assert.equal(tile.textContent,'2.0 °C');
    advance(2000);
    Object.assign(data.updated_at,{ICLK:stamp(1997),TCLN:stamp(1998),TLCK:stamp(1999)});
    view.run(data); assert.equal(tile.textContent,'2.0 °C');
    advance(2000); Object.assign(data.updated_at,{ICLK:stamp(3997),TLCK:stamp(3999),TEMP:stamp(4000)});
    view.run(data); assert.equal(tile.textContent,'Unavailable'); // New TEMP but firmware withheld its summary.
    data.updated_at.TCLN=stamp(3998); view.run(data); assert.equal(tile.textContent,'2.0 °C');
    advance(3100); view.run(data,'refreshAgeChips()'); assert.equal(tile.textContent,'Unavailable');
    advance(12000);
    Object.assign(data.updated_at,{ICLK:stamp(19097),TCLN:stamp(19098),TLCK:stamp(19099)});
    view.run(data); assert.equal(tile.textContent,'Unavailable');
    data.updated_at.TEMP=stamp(19100); view.run(data); assert.equal(tile.textContent,'2.0 °C');
    data.connection.connected=false; view.run(data); assert.equal(tile.textContent,'Unavailable');
    data.connection.connected=true; data.profile.features.protection=null; view.run(data);
    assert.equal(tile.textContent,'Unavailable'); // Older unconditional placeholder summaries cannot certify an array.
  }
});

test('Debug reader keeps wrapped rows through full rollover, resize and tab changes, then resumes live', async () => {
  const view = dashboard(), data = snapshot();
  bindings(view);
  view.context.fetch = async () => { throw new Error('offline'); };
  await vm.runInContext('boot()', view.context);
  const box = view.elements.get('rawLog');
  // Model a scroll viewport with wrapped rows and browser scrollTop clamping.
  let rowHeight = 20, top = 0;
  box.clientHeight = 100;
  Object.defineProperties(box, {
    scrollHeight: {get: () => box.children.length * rowHeight},
    scrollTop: {get: () => top, set(y) { top = Math.max(0, Math.min(y, box.scrollHeight - box.clientHeight)); }},
  });
  const append = box.appendChild.bind(box);
  box.appendChild = row => {
    Object.defineProperties(row, {
      offsetTop: {get: () => box.children.indexOf(row) * rowHeight},
      offsetHeight: {get: () => rowHeight},
    });
    append(row);
  };
  const feed = last => {
    data.raw_log = Array.from({length:100}, (_, i) => ({
      seq:last-99+i, at:'2026-12-10T00:00:00Z', direction:'rx', line:'record '+(last-99+i),
    }));
    view.run(data);
  };
  view.run(data, 'state.activePage="debug"');
  feed(100);
  assert.equal(box.scrollTop,1900);
  // A batch arrives before the browser dispatches its scroll event.
  box.scrollTop = 207;
  const frozen = box.children.slice();
  feed(150); box.handlers.scroll();
  feed(230);
  assert.ok(frozen.every((row,i) => row === box.children[i]));
  assert.equal(box.scrollTop,207);

  view.run(data,'state.activePage="settings"');
  feed(450);
  rowHeight = 30;
  view.run(data,'state.activePage="debug"; renderLog(state.latest.raw_log,true)');
  assert.equal(box.scrollTop,307);
  rowHeight = 25; box.resize();
  assert.equal(box.scrollTop,257);
  assert.ok(frozen.every((row,i) => row === box.children[i]));

  view.elements.get('jumpToLatest').handlers.click();
  assert.equal(box.children.length,100);
  assert.match(box.children[0].innerHTML,/record 351</);
  assert.match(box.children[99].innerHTML,/record 450</);
  assert.equal(box.scrollTop,2400);
  box.scrollTop = 125; box.handlers.scroll(); feed(600);
  assert.match(box.children[99].innerHTML,/record 450</);
  box.scrollTop = box.scrollHeight; box.handlers.scroll();
  assert.match(box.children[99].innerHTML,/record 600</);
  feed(601); assert.match(box.children[99].innerHTML,/record 601</);
  assert.equal(box.scrollTop,2400);

  box.scrollTop = 20; box.handlers.scroll(); feed(700);
  view.elements.get('clearLog').handlers.click();
  assert.equal(box.children.length,0);
  feed(701);
  assert.equal(box.children.length,1); assert.match(box.children[0].innerHTML,/record 701</);
});

test('complete pack voltage and live lock evidence expire independently of shunt display history', () => {
  const view = dashboard(), data = v1Snapshot();
  const now = Date.parse(data.updated_at.SOUR), advance = clock(view, now);
  Object.assign(data.telemetry, {VPCK:51.2, IPCK:-1.23, WPCK:62, VLCK:false, ICLK:false});
  data.derived.integration = {connected_verified:true, observed_at:data.updated_at.SOUR};
  data.derived.cells = Array.from({length:16}, () => ({millivolts:3200, stale:false}));
  for (const key of ['VCEL','VFRESH','VPCK','ISHN','CFRESH','IPCK','ICLK','VLCK'])
    data.updated_at[key] = data.updated_at.SOUR;
  const text = id => view.elements.get(id).textContent;
  view.run(data);
  assert.equal(text('VPCK'),'51.20 V');
  assert.equal(text('WPCK'),'-62.00 W');
  assert.equal(text('VLCK'),'OK');
  assert.equal(text('ICLK'),'OK');
  data.telemetry.VPCK = 48;
  view.run(data);
  assert.equal(text('VPCK'),'Unavailable'); assert.equal(text('WPCK'),'Unavailable');
  data.telemetry.VPCK = 51.2; data.derived.cells[3].stale = true;
  data.telemetry.SOUR.cfresh = false;
  view.run(data);
  assert.equal(text('VLCK'),'Unavailable'); assert.equal(text('ICLK'),'Unavailable');
  data.telemetry.VLCK = data.telemetry.ICLK = true;
  view.run(data);
  assert.equal(text('VLCK'),'SET'); assert.equal(text('ICLK'),'SET');
  advance(20000); view.run(data, 'refreshAgeChips()');
  for (const key of ['VPCK','WPCK','VLCK','ICLK']) assert.equal(text(key),'Unavailable');
});

test('V2 dashboard and settings share cumulative trust and expiry while operation is inhibited', () => {
  const view = dashboard(), data = settingsSnapshot();
  const stamp = data.updated_at.SOUR, now = Date.parse(stamp), advance = clock(view, now);
  data.profile.features.current_source = 'cumulative_nodes';
  data.telemetry.SOUR.soc = 'cumulative'; data.telemetry.SOUR.commissioned = false;
  data.telemetry.PSOC = 50; data.telemetry.SVAL = true;
  data.updated_at.PSOC = data.updated_at.SVAL = stamp;
  data.derived.integration = {connected_verified:true, observed_at:stamp,
    soc:{value_percent:50, trusted:true, quality:'trusted_cumulative', valid_until:new Date(now+6000).toISOString()}};
  view.run(data);
  assert.equal(view.elements.get('svalChip').textContent,'Trusted');
  assert.ok('data-match' in view.elements.get('socValue').attributes);
  advance(6001); view.run(data, 'refreshAgeChips()');
  assert.equal(view.elements.get('PSOC_RING').textContent,'--');
  assert.ok(!('data-match' in view.elements.get('socValue').attributes));
});

test('queued capture and clock writes retain the displayed target across browser updates', async () => {
  const view = dashboard(), data = settingsSnapshot();
  data.command_control.controller_context = 'reviewed-controller';
  view.run(data);
  const bodies = [];
  view.context.mockApi = async (path, options) => bodies.push(JSON.parse(options.body));
  vm.runInContext('api=mockApi; state.bnode.enabled=true',view.context);
  const pending = vm.runInContext(`Promise.all([
    enqueueBNodeRequest('/api/b-node',{action:'clear_order'}),
    enqueueBNodeRequest('/api/command',{command:'SET+RTCT=1791230000'})
  ])`,view.context);
  data.command_control.controller_context = 'replacement-controller';
  await pending;
  assert.deepEqual(bodies.map(x => x.controller_context), ['reviewed-controller','reviewed-controller']);
  assert.equal(vm.runInContext("commandBody('set+psoc=1234').controller_context",view.context),'replacement-controller');
});

test('master status and each directional limit follow their own controller readbacks', () => {
  const view = dashboard(), data = v1Snapshot();
  const now = Date.parse(data.updated_at.SOUR), advance = clock(view, now);
  data.profile.features.operation = true;
  data.derived.operation = {permission:1, valid_until:new Date(now + 6000).toISOString()};
  Object.assign(data.telemetry, {CCLA:0, DCLA:250, VLCK:true});
  for (const key of ['CCLA','DCLA','VLCK']) data.updated_at[key] = data.updated_at.SOUR;
  const text = id => view.elements.get(id).textContent;
  view.run(data);
  assert.equal(text('operationPermission'), 'ENABLED');
  assert.equal(view.elements.get('sourceStatus').hidden, true);
  assert.equal(text('VLCK'), 'SET');
  assert.equal(text('CCLA'), '0.00 A'); assert.equal(text('DCLA'), '250 A');
  data.telemetry.SOUR.commissioned = false;
  data.derived.operation.permission = null; // Conflicting source/permission reports.
  view.run(data);
  assert.equal(text('sourceStatus'), 'Master status unavailable');
  data.derived.operation.permission = 0;
  Object.assign(data.telemetry.SOUR, {oready:true, oreason:'ready'});
  data.telemetry.DCLA = 0;
  view.run(data);
  assert.equal(text('sourceStatus'), 'Master enable is off');
  assert.equal(text('operationPermission'), 'DISABLED');
  assert.equal(text('CCLA'), '0.00 A'); assert.equal(text('DCLA'), '0.00 A');
  data.updated_at.DCLA = new Date(now - 5000).toISOString();
  advance(1200); view.run(data, 'refreshAgeChips()');
  assert.equal(text('DCLA'), 'Unavailable'); assert.equal(text('CCLA'), '0.00 A');
});

test('cell extrema and chart stop showing expired measurements without another snapshot', () => {
  const view = dashboard(), data = v1Snapshot();
  const now = Date.parse(data.updated_at.SOUR), advance = clock(view, now);
  const text = id => view.elements.get(id).textContent;
  data.updated_at.VCEL = new Date(now).toISOString();
  data.updated_at.VFRESH = new Date(now - 1500).toISOString();
  data.telemetry.VFRESH = Array(16).fill(true);
  data.derived.cells = Array.from({length:16}, (_, i) => ({index:i+1, millivolts:3351+i, stale:false}));
  data.derived.cells[15].millivolts = 3470;
  view.run(data);
  assert.equal(text('VCLV'), '3.351 V'); assert.equal(text('VCHV'), '3.470 V');
  advance(1501); view.run(data, 'refreshAgeChips()');
  assert.equal(text('VCLV'), 'Unavailable'); assert.equal(text('VCHN'), '--');
  assert.match(view.elements.get('voltageChart').attributes['aria-label'], /C16: Unavailable/);
  data.updated_at.VFRESH = new Date(now + 1501).toISOString();
  view.run(data); assert.equal(text('VCHN'), 'C16');
  advance(1500); view.run(data, 'redrawPageCharts()');
  assert.equal(text('VCHV'), 'Unavailable');
  data.updated_at.VCEL = data.updated_at.VFRESH = new Date(now + 3001).toISOString();
  data.connection.last_connected_at = new Date(now + 3002).toISOString();
  view.run(data); assert.equal(text('VCLV'), 'Unavailable');
});

test('Master Enable uses fresh readiness ahead of the historical hold', () => {
  const view=dashboard(), data=v1Snapshot(), now=Date.parse(data.updated_at.SOUR), advance=clock(view,now);
  data.profile.features.operation=true;
  data.command_control.capabilities.push('txn_oper','operate_readiness','operate_hold_reason');
  data.derived.operation={permission:0,valid_until:new Date(now+6000).toISOString()};
  Object.assign(data.telemetry.SOUR,{commissioned:false,oready:true,oreason:'ready',ohold:'can2_arbitration'});
  const hold=()=>view.elements.get('operationHold'), banner=()=>view.elements.get('sourceStatus').textContent;
  view.run(data);
  assert.equal(hold().textContent,'CAN2 arbitration'); assert.equal(hold().hidden,false);
  assert.equal(banner(),'Master enable is off · CAN2 arbitration');
  data.telemetry.SOUR.oreason='current'; data.telemetry.SOUR.oready=false; view.run(data);
  assert.equal(hold().textContent,'Enable blocked · Current data');
  data.command_control.capabilities.pop(); view.run(data);
  assert.equal(hold().textContent,'Enable blocked · Current data'); assert.equal(banner(), 'Master enable is off');
  data.command_control.capabilities.push('operate_hold_reason');
  data.derived.operation.permission=1; data.telemetry.SOUR.commissioned=true;
  data.telemetry.SOUR.ohold='none'; view.run(data);
  assert.ok(hold().hidden); assert.equal(banner(),'');
  data.derived.operation.permission=0; data.telemetry.SOUR.commissioned=false;
  data.telemetry.SOUR.ohold='manual'; data.telemetry.SOUR.oreason='geometry'; data.telemetry.PSOC=0; view.run(data);
  assert.equal(hold().textContent,'Enable blocked · Pack configuration');
  data.telemetry.SOUR.oreason='ready'; data.telemetry.SOUR.oready=true; view.run(data);
  assert.equal(hold().textContent,'Manual disable');
  advance(6001); view.run(data,'refreshAgeChips()');
  assert.ok(hold().hidden); assert.equal(hold().textContent,'');
  assert.equal(banner(),'Controller status unavailable');
});

test('CAN recovery cancels review, retains draft and allows only an explicit Disable', async () => {
  const view = dashboard(), data = settingsSnapshot(), calls = [];
  const el = id => view.context.document.getElementById(id);
  const at = Date.now(), advance = clock(view, at);
  Object.assign(data.profile.features, {operation:true, can2_auto_recover:true, pack_config:true, direction:true});
  data.command_control.capabilities.push('can2_auto_recover','txn_oper','operate_hold_reason','txn_sdir','txn_pcfg');
  data.derived.operation = {permission:0, recovery_pending:false, valid_until:new Date(at+6000).toISOString(),
    enable_until:new Date(at+6000).toISOString()};
  data.telemetry.SOUR.commissioned = false;
  view.context.document.querySelectorAll = selector => selector.startsWith('#socForm input') ? [el('socInput')] :
    selector.startsWith('#capacityForm input') ? [el('capacityInput')] : [];
  view.context.request = async (route, opts) => {
    if (route === '/api/state') return data;
    const cmd = JSON.parse(opts.body).command;
    calls.push(cmd);
    return {operation:{command:cmd,status:'confirmed',created_at:at/1000}};
  };
  view.context.writePack = command => calls.push(command);
  view.run(data, 'api=request; sendPackCommand=writePack; state.auth={authenticated:true,role:"operator"}; render(snapshot)');
  view.run(data, '$("limitCNAM").value="195"; editProtectionFields(["cnam"])');
  await vm.runInContext('protectionAction("review")', view.context);
  assert.ok(el('protectionReview').open);
  data.derived.operation.recovery_pending = true;
  data.derived.operation.enable_until = null;
  data.telemetry.SOUR.ohold = 'can2_arbitration';
  view.run(data);
  assert.equal(el('operationPermission').textContent, 'RECOVERING');
  assert.equal(el('operationToggle').textContent, 'Disable Operation');
  assert.match(el('sourceStatus').textContent, /stable CAN/);
  assert.match(el('operationHint').textContent, /cancels recovery/);
  assert.equal(el('protectionReview').open, false);
  assert.equal(el('limitCNAM').value,'195');
  for (const id of ['limitCNAM','reviewProtection','saveProtection','applyGeometry','applyDirection','socInput','capacityInput'])
    assert.equal(el(id).disabled,true,id);
  assert.equal(el('readProtection').disabled,false);
  await vm.runInContext('protectionAction("save")', view.context);
  assert.deepEqual(calls,['GET+PRMS']);
  data.command_control.writes_paused = true;
  view.run(data);
  await vm.runInContext('submitMasterEnable()',view.context);
  assert.deepEqual(calls,['GET+PRMS','SET+OPER=0']);
  advance(6100);
  view.run(data, 'refreshAgeChips()');
  assert.equal(el('operationPermission').textContent, 'Unavailable');
  assert.equal(el('operationToggle').dataset.commandValue, '0');
  assert.equal(el('reviewProtection').disabled,true);
  // Only fresh reports can show manual inhibition or resumed operation.
  data.command_control.writes_paused = false;
  data.derived.operation.valid_until = new Date(at+12000).toISOString();
  data.derived.operation.recovery_pending = false;
  data.telemetry.SOUR.ohold='manual';
  view.run(data);
  assert.equal(el('operationPermission').textContent,'DISABLED');
  assert.equal(el('reviewProtection').disabled,false);
  assert.equal(el('saveProtection').disabled,true);
  data.derived.operation.permission = 1;
  data.telemetry.SOUR.ohold='none';
  view.run(data);
  assert.equal(el('operationPermission').textContent,'ENABLED');
  assert.deepEqual(calls,['GET+PRMS','SET+OPER=0']);
});

test('an operator can cancel recovery once while another settings request is outstanding', async () => {
  const view = dashboard(), data = settingsSnapshot(), calls = [];
  const el = id => view.context.document.getElementById(id);
  Object.assign(data.profile.features, {operation:true, can2_auto_recover:true, direction:true});
  data.command_control.capabilities.push('txn_oper','txn_sdir','can2_auto_recover');
  data.derived.operation = {permission:0, recovery_pending:false, valid_until:new Date(Date.now()+6000).toISOString()};
  let finishDirection, finishDisable;
  const operation = command => ({operation:{command,status:'confirmed',created_at:Date.now()/1000}});
  view.context.request = async (route, opts) => {
    if (route === '/api/state') return data;
    const body = JSON.parse(opts.body), cmd = body.command;
    calls.push(body);
    if (cmd === 'SET+SDIR=1') return new Promise(resolve => { finishDirection = () => resolve(operation(cmd)); });
    if (cmd === 'SET+OPER=0') return new Promise(resolve => { finishDisable = () => resolve(operation(cmd)); });
    return operation(cmd);
  };
  view.run(data,'api=request; state.auth={authenticated:true,role:"operator"}; render(snapshot)');
  const direction = vm.runInContext('sendPackCommand("SET+SDIR=1","GET+SDIR")', view.context);
  data.derived.operation.recovery_pending = true;
  data.command_control.writes_paused = true;
  view.run(data);
  assert.equal(el('operationToggle').disabled,false);
  const disable = vm.runInContext('submitMasterEnable()', view.context);
  assert.deepEqual(calls, [
    {command:'SET+SDIR=1', controller_context:'test-context'},
    {command:'SET+OPER=0', controller_context:'test-context'}
  ]);
  finishDirection();
  await direction;
  assert.equal(el('operationToggle').disabled,true);
  assert.equal(el('operationToggle').textContent,'Disabling…');
  await vm.runInContext('submitMasterEnable()', view.context);
  assert.equal(calls.filter(body => body.command === 'SET+OPER=0').length,1);
  data.derived.operation.recovery_pending = false;
  finishDisable();
  await disable;
  assert.equal(el('operationPermission').textContent,'DISABLED');
  assert.equal(el('operationToggle').disabled,true); // Existing write pause still blocks Enable.
  assert.equal(calls.some(body => body.command === 'SET+OPER=1'),false);
});

test('hard cutoff editing needs both the live capability and the superuser role', () => {
  const view = dashboard(), data = settingsSnapshot();
  for (const [role, cap] of [['admin',true],['operator',true],['viewer',true],['superuser',false],['superuser',true]]) {
    data.command_control.capabilities = ['txn_prms', 'prms_v1', ...(cap ? ['txn_hprm'] : [])];
    view.run(data,`state.auth={authenticated:true,username:"superuser",role:"${role}"}; render(snapshot)`);
    assert.equal(view.elements.get('limitCLCV').readOnly, !(cap && role==='superuser'));
    assert.equal(view.elements.get('limitCHCV').readOnly, !(cap && role==='superuser'));
    assert.equal(view.elements.get('limitCNAM').disabled, role==='viewer');
    assert.equal(view.elements.get('limitCLCV').value, '3.000');
  }
  view.run(data,'$("limitCLCV").value="2.500"; editProtectionFields(["clcv"])');
  assert.equal(view.elements.get('limitChart').dataset.minMv,'2500');
  assert.match(view.elements.get('cutoffValues').textContent,/Applied: Low 3.000 V.*Draft: Low 2.500 V/);
  assert.match(view.elements.get('deviceCLCV').textContent,/Unsent.*Currently: 3.000 V/);
  data.command_control.capabilities = ['txn_prms','prms_v1'];
  view.run(data);
  assert.equal(view.elements.get('limitCLCV').readOnly,true);
  assert.equal(view.elements.get('limitCLCV').value,'3.000');
  assert.equal(view.elements.get('reviewProtection').disabled,true);
});

test('superuser reviews and verifies both hard cutoffs without changing ordinary payloads', async () => {
  const view = dashboard(), data = settingsSnapshot(), commands = [];
  const run = code => vm.runInContext(code,view.context);
  data.command_control.capabilities.push('txn_hprm');
  data.profile.features.operation = true;
  data.derived.operation = {permission:0, valid_until:data.derived.protection_save_until};
  view.context.request = async (route,opts) => {
    if (route === '/api/state') return data;
    const body = JSON.parse(opts.body);
    commands.push(body);
    if (body.command.startsWith('SET')) {
      Object.assign(data.telemetry.PRMS,{rev:1,clcv:2500,chcv:3650});
    }
    return {operation:{status:'confirmed',command:body.command,created_at:Date.now()/1000,verified_settings:{...data.telemetry.PRMS}}};
  };
  view.run(data,'state.auth={authenticated:true,role:"superuser"}; api=request; render(snapshot)');
  for (const [low,high] of [['2.499','3.650'],['2.500','3.651'],['3.150','3.650']]) {
    view.run(data,`$("limitCLCV").value="${low}"; $("limitCHCV").value="${high}"; editProtectionFields(["clcv","chcv"])`);
    assert.equal(view.elements.get('reviewProtection').disabled,true);
  }
  view.run(data,'$("limitCLCV").value="2.500"; $("limitCHCV").value="3.650"; editProtectionFields(["clcv","chcv"])');
  await run('protectionAction("review")');
  assert.deepEqual(commands.map(b=>b.command),['GET+PRMS']);
  assert.match(view.elements.get('protectionChanges').children[0].textContent,/Low hard cutoff.*3.000 → 2.500 V/);
  assert.equal(view.elements.get('saveProtection').disabled,false);
  await run('protectionAction("save")');
  assert.deepEqual(commands[1], {command:'SET+HPRM=v1:0:2500:3150:3400:3650:200:150:250:200',controller_context:'test-context'});
  assert.equal(view.elements.get('deviceCLCV').textContent,'Currently: 2.500 V');
  assert.equal(view.elements.get('deviceCHCV').textContent,'Currently: 3.650 V');
  view.run(data,'$("limitSLCV").value="2.600"; editProtectionFields(["slcv"])');
  assert.equal(run('protectionDraft(state.latest.telemetry.PRMS).command'),'SET+PRMS=');
  data.telemetry.PRMS.fault=1;
  view.run(data);
  assert.equal(run('protectionDraft(state.latest.telemetry.PRMS).command'),'SET+HPRM=');
  view.run(data,'state.auth.role="admin"; render(snapshot)');
  assert.match(view.elements.get('protectionStatus').textContent,/Superuser review required/);
  assert.equal(view.elements.get('reviewProtection').disabled,true);
});

test('negotiated SoC preview keeps voltage fallback settings, integer taper and reviewed wire order', () => {
  for (const schema of ['v1','v2']) {
    const view = dashboard(), data = settingsSnapshot(schema);
    Object.assign(data.telemetry.PRMS,{ramp:1, dsoc:1000, csoc:9000, cmax:300, dmax:400, cnam:300, dnam:400});
    data.profile.features.soc_ramp = true;
    data.telemetry.SVAL = false;
    data.updated_at.SVAL = data.updated_at.PRMS;
    view.run(data,'state.auth={authenticated:true,role:"operator"}; render(snapshot)');
    const el = id => view.elements.get(id);
    assert.match(el('rampFallback').textContent,/fallback active/);
    assert.equal(el('groupCSOC').hidden,false);
    assert.equal(el('limitCSAM').disabled,false);
    assert.match(el('captionCSAM').textContent,/fallback/i);
    assert.equal(el('captionLowVoltage').textContent,'Low recovery / fallback (V)');
    assert.equal(el('limitChart').dataset.maxAmps,'400');
    assert.ok(el('currentChart').children.some(n => n.textContent === '-400'));
    for (const [bp,charge,discharge] of [[0,300,0],[501,300,200],[1000,300,400],[9000,300,400],[9501,149,400],[10000,0,400]]) {
      const result = vm.runInContext('socLimitsAt('+bp+', graphDraft())',view.context);
      assert.equal(result.charge,charge); assert.equal(result.discharge,discharge);
    }
    view.run(data,'adjustLimitHandle("cnam",graphDraft(),295,9100)');
    assert.equal(el('limitCSOC').value,'91.00');
    assert.equal(el('limitCNAM').value,'295');
    const payload = vm.runInContext('protectionDraft(snapshot.telemetry.PRMS).payload', view.context);
    assert.equal(payload, schema+':0:3150:3400:295:150:400:200'+(schema==='v2'?':-15:50:5:40':'')+':1:1000:9100');
    view.run(data,'$("limitCNAM").value="149"; editProtectionFields(["cnam"])');
    assert.equal(el('reviewProtection').disabled,true);
    assert.match(el('protectionStatus').textContent,/below/);
    assert.equal(el('limitCSAM').value,'150');
    view.run(data,'$("limitCNAM").value="295"; $("limitRAMP").value="0"; editProtectionFields(["cnam","ramp"])');
    assert.equal(el('groupCSOC').hidden,true);
    assert.equal(el('captionLowVoltage').textContent,'Low taper threshold (V)');
    assert.match(el('previewTitle').textContent,/Voltage/);
    assert.equal(el('limitCSOC').value,'91.00');
    view.run(data,'$("limitCSOC").value="1"; editProtectionFields(["csoc"])');
    assert.equal(el('groupCSOC').hidden,false);
    assert.equal(el('reviewProtection').disabled,true);
  }
});

test('fractional geometry uses negotiated tenths and preserves device values during edits', () => {
  const view=dashboard(), data=v1Snapshot();
  Object.assign(data.profile.features,{precise_capacity:true,pack_config:true});
  data.command_control.capabilities.push('txn_pc10');
  Object.assign(data.telemetry,{PCFG:{cell:314.1,series:16,parallel:6,pack:1884.6,known:true}, CAPA:1884.6});
  data.updated_at.PCFG=data.updated_at.CAPA=new Date().toISOString();
  view.run(data,'state.auth={authenticated:true,role:"operator"}; render(snapshot)');
  assert.equal(view.elements.get('readGeometry').dataset.command,'GET+PC10');
  assert.equal(view.elements.get('cellCapacityInput').value,'314.1');
  assert.match(view.elements.get('capacityValue').textContent,/1884\.6 Ah/);
  view.run(data,'$("cellCapacityInput").value="314.15"; state.configEdited.add("cellCapacityInput"); renderPackPreview(snapshot)');
  assert.equal(vm.runInContext('geometryValid()',view.context),false);
  assert.match(view.elements.get('geometry-cell').textContent,/Unsent.*314\.1 Ah/);
});
