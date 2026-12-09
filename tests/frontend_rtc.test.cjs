const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');

function dashboard() {
  let now = Date.now();
  const elements = new Map(), requests = [];
  class Clock extends Date { constructor(...args) { super(...(args.length ? args : [now])); } static now() { return now; } }
  const context = vm.createContext({Date: Clock, localStorage: {getItem: () => null},
    setTimeout: () => 1, clearTimeout: () => {},
    document: {getElementById(id) {if (!elements.has(id)) elements.set(id, {}); return elements.get(id);}},
    mockApi: async (route, options) => {requests.push(JSON.parse(options.body).command); return {sent: true};},
  });
  const source = fs.readFileSync(path.join(__dirname, '../server/static/app.js'), 'utf8');
  vm.runInContext(source.slice(0, source.lastIndexOf('boot().catch')), context);
  vm.runInContext('api = (route, options) => mockApi(route, options)', context);
  const run = code => vm.runInContext(code, context);
  const data = () => ({connection: {connected: true, port: 'virtual'},
    telemetry: {RTCT: Math.floor(now / 1000), RTCS: {present: true, valid: true, lost: false, reason: 'ok', saved: Math.floor(now / 1000) - 3600, age: 3600, maxage: 86400, restore: 'restored'}},
    updated_at: {RTCT: new Date(now).toISOString(), RTCS: new Date(now).toISOString()}, derived: {rtc: {}}});
  const display = snapshot => {context.snapshot = snapshot; run('state.latest = snapshot; syncBNodePolling(snapshot); renderRtc(snapshot)');};
  return {run, display, data, elements, requests, context, advance: ms => {now += ms;} };
}

test('UTC time and saved restore age are visible; connection never sets RTC', () => {
  const view = dashboard(); view.display(view.data());
  assert.match(view.elements.get('rtcTime').textContent, /UTC$/);
  assert.equal(view.elements.get('rtcSavedAge').textContent, '3600 s');
  assert.equal(view.elements.get('rtcMaxAge').textContent, '86400 s (24.0 hours)');
  assert.equal(view.elements.get('rtcRestore').textContent, 'restored');
  assert.deepEqual(view.requests, []);
});

test('explicit setter sends computer Unix seconds; snapshots do not confirm broker outcome', async () => {
  const view = dashboard(), data = view.data(); view.display(data);
  await view.run('requestRtc("set")');
  assert.deepEqual(view.requests, [`SET+RTCT=${data.telemetry.RTCT}`, 'GET+RTCS']);
  assert.match(view.elements.get('rtcMessage').textContent, /waiting for broker outcome/);
  view.advance(100);
  data.updated_at.RTCT = new Date(new Date(data.updated_at.RTCT).getTime() + 100).toISOString();
  view.display(data);
  assert.match(view.elements.get('rtcMessage').textContent, /waiting for broker outcome/);
  assert.ok(!view.requests.some(command => command.includes('PSOC')));
});

test('stale, malformed, disconnected and prior-connection RTC data are unavailable', () => {
  for (const variant of ['stale', 'malformed', 'disconnected', 'reconnect']) {
    const view = dashboard(), data = view.data(); view.display(data);
    if (variant === 'stale') view.advance(7000);
    if (variant === 'malformed') data.telemetry.RTCS.age = 'oops';
    if (variant === 'disconnected') data.connection.connected = false;
    if (variant === 'reconnect') data.connection.last_connected_at = new Date(Date.now() + 1000).toISOString();
    view.display(data);
    assert.equal(view.elements.get('rtcTime').textContent, 'Unavailable', variant);
    assert.equal(view.elements.get('rtcSavedAge').textContent, 'Unavailable', variant);
    if (variant === 'disconnected') assert.equal(view.elements.get('setRtc').disabled, true);
  }
});

test('missing and lost clocks expose reason without claiming valid time', () => {
  for (const lost of [false, true]) {
    const view = dashboard(), data = view.data();
    data.telemetry.RTCT = 0;
    Object.assign(data.telemetry.RTCS, {present: lost, valid: false, lost, reason: lost ? 'clock_lost' : 'missing', age: -1, saved: 0, restore: 'rtc_invalid'});
    view.display(data);
    assert.equal(view.elements.get('rtcTime').textContent, 'Unavailable');
    assert.match(view.elements.get('rtcError').textContent, /missing|clock_lost/);
    assert.equal(view.elements.get('rtcRestore').textContent, 'rtc invalid');
  }
});

test('controller setting errors are displayed and never inferred as success', async () => {
  const view = dashboard(), data = view.data(); view.display(data);
  await view.run('requestRtc("set")');
  data.derived.rtc = {error: 'RTC write failed', error_at: new Date().toISOString()};
  view.display(data);
  assert.match(view.elements.get('rtcError').textContent, /RTC write failed/);
  assert.match(view.elements.get('rtcMessage').textContent, /not confirmed/);
  assert.equal(view.elements.get('rtcTime').textContent, 'Unavailable');
  // Regular telemetry recovery does not erase the user-visible failure history.
  data.derived.rtc = {};
  view.display(data);
  assert.match(view.elements.get('rtcError').textContent, /RTC write failed/);
});

test('controller restore decisions stay visible even when a saved timestamp is invalid', () => {
  const view = dashboard(), data = view.data();
  Object.assign(data.telemetry.RTCS, {saved: 4294967295, age: -1, restore: 'invalid_timestamp'});
  view.display(data);
  assert.match(view.elements.get('rtcTime').textContent, /UTC$/);
  assert.equal(view.elements.get('rtcSaved').textContent, 'Unavailable');
  assert.equal(view.elements.get('rtcRestore').textContent, 'invalid timestamp');
});
