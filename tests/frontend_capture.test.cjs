const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function dashboard() {
  let now = Date.now(), nextId = 1;
  const timers = new Map(), elements = new Map(), requests = [];
  const buttons = ['start_capture', 'stop_capture', 'clear_order', 'get_order', 'get_debug'].map(action => ({ dataset: { action } }));
  const element = () => ({ textContent: '', appendChild() {}, className: '' });
  class Clock extends Date { constructor(...args) { super(...(args.length ? args : [now])); } static now() { return now; } }
  const context = vm.createContext({
    Date: Clock, localStorage: { getItem: () => null },
    setTimeout(fn, delay) { const id = nextId++; timers.set(id, {fn, at: now + delay}); return id; },
    clearTimeout(id) { timers.delete(id); },
    document: { querySelectorAll: () => buttons, createElement: element,
      getElementById(id) { if (!elements.has(id)) elements.set(id, element()); return elements.get(id); } },
    mockApi: async (route, options) => { requests.push({route, ...JSON.parse(options.body)}); return {sent: true}; },
  });
  const source = fs.readFileSync(path.join(__dirname, '../server/static/app.js'), 'utf8');
  vm.runInContext(source.slice(0, source.lastIndexOf('boot().catch')), context);
  vm.runInContext('api = (route, options) => mockApi(route, options)', context);
  const run = code => vm.runInContext(code, context);
  const display = snapshot => {
    context.snapshot = snapshot;
    run('state.latest = snapshot; syncBNodePolling(snapshot); renderBNode(snapshot.derived.b_node, snapshot)');
  };
  const fireTimer = async () => {
    const [id, timer] = [...timers].sort((a,b) => a[1].at - b[1].at)[0];
    timers.delete(id); now = Math.max(now, timer.at); await timer.fn();
  };
  const snapshot = () => ({ connection: {connected: true}, telemetry: {},
    updated_at: {BCAP: new Date(now).toISOString()},
    derived: {b_node: {capture: {active: false, captured_count: 0, live_count: 16}, debug: {}, order: []}} });
  return {context, run, display, fireTimer, snapshot, requests, timers, elements, buttons, advance: ms => { now += ms; }};
}

test('connected polling is sequential, throttled, coalesced and stops on disconnect', async () => {
  const view = dashboard(), data = view.snapshot();
  view.display(data);
  assert.equal(view.timers.size, 1);
  await view.fireTimer();
  assert.deepEqual(view.requests.map(r => r.command), ['GET+BCAP', 'GET+BDBG', 'GET+BORD']);
  view.display(data); view.display(data);
  assert.equal(view.timers.size, 1);
  view.run('requestBNodeRefresh(); requestBNodeRefresh()');
  assert.equal(view.timers.size, 1);
  await view.fireTimer();
  assert.equal(view.requests.length, 6);
  data.connection.connected = false;
  view.display(data);
  assert.equal(view.timers.size, 0);
  await view.run('refreshBNodeStatus()');
  assert.equal(view.requests.length, 6);
});

test('capture state updates do not substitute for broker action outcomes', async () => {
  const view = dashboard(), data = view.snapshot();
  view.display(data);
  assert.equal(view.buttons[0].disabled, false);
  await view.run('sendBNodeAction("start_capture")');
  assert.equal(view.elements.get('captureStatus').textContent, 'Stopped');
  assert.match(view.elements.get('captureMessage').textContent, /Waiting for broker outcome/);
  view.advance(10);
  const at = new Date(Date.now() + 1000).toISOString();
  Object.assign(data.derived.b_node.capture, {active: true, event: 'start', event_at: at});
  data.updated_at.BCAP = at;
  view.display(data);
  assert.equal(view.elements.get('captureStatus').textContent, 'Capturing');
  assert.match(view.elements.get('captureMessage').textContent, /Waiting for broker outcome/);
  assert.equal(view.buttons[0].disabled, true);
});

test('capture errors appear near controls and trigger refresh without inventing inactive state', async () => {
  const view = dashboard(), data = view.snapshot();
  view.display(data);
  await view.fireTimer();
  data.derived.b_node.capture = {active: true, captured_count: 4, live_count: 16,
    error: 'Ambiguous node loss; capture aborted', error_at: new Date().toISOString()};
  view.display(data);
  assert.match(view.elements.get('captureError').textContent, /Ambiguous node loss/);
  assert.equal(view.elements.get('capturedCount').textContent, 4);
  assert.equal(view.elements.get('captureStatus').textContent, 'Awaiting status');
  await view.fireTimer();
  assert.equal(view.requests.length, 6);
  data.derived.b_node.capture.active = false;
  data.derived.b_node.capture.status_at = new Date(Date.now() + 1000).toISOString();
  view.display(data);
  assert.equal(view.elements.get('captureStatus').textContent, 'Stopped');
});

test('disconnect cancels queued status writes; reconnect refreshes independently', async () => {
  const view = dashboard(), data = view.snapshot();
  let release;
  view.context.mockApi = (route, options) => {
    view.requests.push({route, ...JSON.parse(options.body)});
    return new Promise(resolve => { release = resolve; });
  };
  view.display(data);
  const pending = view.fireTimer();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(view.requests.length, 1);
  data.connection.connected = false; view.display(data);
  release({sent: true}); await pending;
  assert.equal(view.requests.length, 1);
  assert.equal(view.timers.size, 0);
  view.context.mockApi = async (route, options) => { view.requests.push({route, ...JSON.parse(options.body)}); return {sent: true}; };
  data.connection.connected = true;
  data.connection.last_connected_at = new Date(Date.now() + 1000).toISOString();
  view.display(data);
  assert.equal(view.elements.get('captureStatus').textContent, 'Awaiting status');
  assert.equal(view.buttons[0].disabled, true);
  await view.fireTimer();
  assert.equal(view.requests.length, 4);
});

test('Start requires recent complete live status; partial and stale status cannot enable it', () => {
  const view = dashboard(), data = view.snapshot();
  data.derived.b_node.capture.live_count = 15;
  view.display(data);
  assert.equal(view.buttons[0].disabled, true);
  data.derived.b_node.capture.live_count = 16;
  view.display(data);
  assert.equal(view.buttons[0].disabled, false);
  view.advance(7000);
  view.display(data);
  assert.equal(view.buttons[0].disabled, true);
  delete data.derived.b_node.capture.active;
  view.display(data);
  assert.equal(view.elements.get('captureStatus').textContent, 'Awaiting status');
});

test('failed status reads stay visible and retry without flooding', async () => {
  const view = dashboard();
  view.context.mockApi = async () => { throw new Error('Serial port is not connected.'); };
  view.display(view.snapshot());
  await view.fireTimer();
  assert.match(view.elements.get('captureError').textContent, /Status refresh failed/);
  assert.equal(view.timers.size, 1);
  view.context.mockApi = async () => ({sent: true});
  await view.fireTimer();
  assert.equal(view.elements.get('captureError').textContent, '');
});
