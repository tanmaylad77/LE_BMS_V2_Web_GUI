const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
function dashboard() {
  const elements = new Map(), controls = [], privateText = [], calls = [], timers = [];
  const element = () => ({dataset:{}, setAttribute() {}, removeAttribute() {}, textContent: '', children: [], value: '', disabled: false, style: {},
    appendChild(child) {this.children.push(child);}, replaceChildren() {this.children = [];}});
  const context = vm.createContext({localStorage: {getItem: () => null},
    setTimeout(fn, delay) {timers.push(delay); queueMicrotask(fn); return 1;}, clearTimeout() {},
    document: {getElementById(id) {if (!elements.has(id)) elements.set(id, element()); return elements.get(id);}, createElement: element,
      querySelectorAll(selector) {
        if (selector.includes('canvas')) return [];
        if (selector.includes('strong')) return privateText;
        return controls;
      }},
    fetch: async (route, options) => {calls.push({route, options}); return context.reply(route, options);},
  });
  const source = fs.readFileSync(path.join(__dirname, '../server/static/app.js'), 'utf8');
  vm.runInContext(source.slice(0, source.lastIndexOf('boot().catch')), context);
  const run = code => vm.runInContext(code, context);
  run('state.auth = {authenticated: true, role: "operator", csrf: "nonce"}');
  return {run, context, elements, controls, privateText, calls, timers};
}
const response = (body, status=200) => ({ok: status < 400, status, json: async () => body});

test('actual API sends CSRF and waits for broker terminal result', async () => {
  const view = dashboard();
  let polls = 0;
  view.context.reply = route => response({operation: {id:'one', command:'GET+CAPA', status: route.includes('operations') && ++polls > 1 ? 'confirmed' : 'pending', detail:'Fresh observed state'}});
  const result = await view.run('api("/api/command", {method:"POST", body:JSON.stringify({command:"GET+CAPA"})})');
  assert.equal(result.operation.status, 'confirmed');
  assert.equal(view.calls.length, 3);
  assert.equal(view.calls[0].options.headers['X-CSRF-Token'], 'nonce');
  assert.equal(view.elements.get('actionResults').children[0].textContent, 'GET+CAPA · confirmed · Got capacity');
  assert.equal(result.operation.detail, 'Fresh observed state');
});

test('uncertain result never becomes browser success', async () => {
  const view = dashboard();
  view.context.reply = () => response({operation:{id:'one', command:'SET+PSOC=5000', status:'uncertain', detail:'Periodic telemetry cannot confirm this write'}});
  await assert.rejects(view.run('api("/api/command", {method:"POST", body:"{}"})'), /uncertain/);
  assert.match(view.elements.get('actionResults').children[0].textContent, /uncertain/);
});

test('server polling never starts browser serial queries, including Viewer', () => {
  const view = dashboard();
  view.run('state.auth.role="viewer"; syncBNodePolling({connection:{connected:true}, command_control:{server_polling:true}, derived:{b_node:{capture:{}}}})');
  assert.equal(view.timers.length, 0);
  assert.equal(view.calls.length, 0);
  assert.equal(view.run('state.bnode.enabled'), true);
  view.controls.push({disabled:false, dataset:{}});
  view.run('applyPermissions()');
  assert.equal(view.controls[0].disabled, true);
  assert.equal(view.elements.get('reconcile').hidden, true);
});

test('logout clears telemetry and cancels queued requests before execution', async () => {
  const view = dashboard();
  const privateValue = {textContent:'private battery data'};
  view.privateText.push(privateValue);
  view.run('state.bnode.enabled=true; state.latest={telemetry:{CAPA:280}}; state.logKeys=["private"]; state.rtc.pending={}; state.results=[{id:"old"}]');
  const queued = view.run('enqueueBNodeRequest("/api/command", {command:"SET+CAPA=280"})');
  view.run('clearAccount("Session expired")');
  assert.equal(await queued, null);
  assert.equal(view.calls.length, 0);
  assert.equal(view.run('state.latest'), null);
  assert.equal(privateValue.textContent, '');
  assert.equal(view.run('state.logKeys.length + state.logBaseline.length'), 0);
  assert.equal(view.elements.get('dashboardApp').hidden, true);
  assert.equal(view.elements.get('loginPanel').hidden, false);
});

test('authenticated API expiry clears the dashboard immediately', async () => {
  const view = dashboard();
  view.context.reply = () => response({detail:'Login required'}, 401);
  await assert.rejects(view.run('api("/api/state")'), /Login required/);
  assert.equal(view.run('state.auth'), null);
  assert.equal(view.elements.get('dashboardApp').hidden, true);
});

test('RTC matching snapshots do not override backend uncertainty', () => {
  const view = dashboard();
  view.run(`state.bnode.enabled=true; state.rtc.connectionKey='port'; state.rtc.message='uncertain: outcome unknown';
    state.rtc.pending={kind:'set', epoch:1791230000, at:0, previous:{}};
    renderRtc({connection:{connected:true, port:'port'}, command_control:{server_polling:true}, telemetry:{RTCT:1791230000}, updated_at:{RTCT:new Date().toISOString()}, derived:{}})`);
  assert.match(view.elements.get('rtcMessage').textContent, /uncertain/);
});

test('write controls recover after acknowledgement and role change', () => {
  const view = dashboard();
  const control = {disabled:false, dataset:{}};
  view.controls.push(control);
  // Restrict selector mock to the write forms; unrelated selector iterations must not overwrite it.
  view.context.document.querySelectorAll = selector => selector.includes('#capacityForm') ? [control] : [];
  view.run('state.bnode.enabled=true; state.latest={connection:{connected:true}, command_control:{writes_paused:true}}; applyPermissions()');
  assert.equal(control.disabled, true);
  view.run('state.latest.command_control.writes_paused=false; applyPermissions()');
  assert.equal(control.disabled, false);
  view.run('state.auth.role="viewer"; applyPermissions()');
  assert.equal(control.disabled, true);
  view.run('state.auth.role="operator"; applyPermissions()');
  assert.equal(control.disabled, false);
});

test('Settings reports confirmed commands briefly and keeps rejected or uncertain outcomes explicit', async () => {
  const view = dashboard();
  const detail = 'Controller result; see readback';
  for (const [command, summary] of [
    ['GET+CAPA','Got capacity'], ['SET+PSOC=0','Set SoC'],
    ['SET+PRMS=v1:3:3100:3400:190:100:250:200','Saved protection limits'],
    ['SET+PCFG=100:16:2','Saved cell configuration'], ['SET+SDIR=0','Set shunt direction'],
    ['SET+OPER=0','Disabled operation'], ['SET+OPER=1','Enabled operation'],
  ]) {
    view.context.reply = () => response({operation:{command, status:'confirmed', id:'command', detail}});
    await view.run('sendCurrentCommand(' + JSON.stringify(command) + ')');
    assert.equal(view.elements.get('settingsResult').textContent, "Last action: " + summary);
    assert.equal(view.elements.get('currentControlError').textContent, '');
    assert.equal(view.run('state.results[0].detail'), detail);
  }
  for (const status of ['uncertain','rejected','failed']) {
    view.context.reply = () => response({operation:{id:'command', command:'SET+OPER=1', status, detail}});
    await view.run('sendCurrentCommand("SET+OPER=1")');
    assert.match(view.elements.get('settingsResult').textContent, new RegExp(status));
    assert.match(view.elements.get('currentControlError').textContent, new RegExp(status));
    assert.equal(view.elements.get('actionResults').children[0].textContent,
      'SET+OPER=1 · ' + status + ' · Controller result. see readback');
  }
});

test('Settings directs paused operators to Debug recovery and clears the prompt on acknowledgement', () => {
  const view = dashboard();
  view.run('state.bnode.enabled=true; state.latest={connection:{connected:true}, command_control:{writes_paused:true}}; applyPermissions()');
  assert.match(view.elements.get('settingsWriteStatus').textContent, /Writes paused.*Debug/);
  for (const id of ['acknowledge','reconcile']) {
    assert.equal(view.elements.get(id).hidden, false);
    assert.equal(view.elements.get(id).disabled, false);
  }
  view.run('state.latest.command_control.writes_paused=false; applyPermissions()');
  assert.equal(view.elements.get('settingsWriteStatus').textContent, '');
  assert.equal(view.elements.get('reconcile').hidden, true);
});

test('last action uses broker submission time for pending and terminal outcomes', async () => {
  const view = dashboard(), created = 1700000000;
  let finish;
  const op = {id:'one',command:'GET+CAPA',status:'pending',created_at:created};
  view.context.reply = route => route === '/api/command' ? response({operation:op}) :
    new Promise(resolve => { finish=resolve; });
  const request = view.run('sendCurrentCommand("GET+CAPA")');
  await new Promise(resolve => setImmediate(resolve));
  const timestamp = view.run('shortTimestamp('+created+' * 1000)');
  assert.equal(view.elements.get('settingsResult').textContent,'Last action: GET+CAPA · pending at '+timestamp);
  finish(response({operation:{...op,status:'confirmed',completed_at:created+100000}}));
  await request;
  assert.equal(view.elements.get('settingsResult').textContent,'Last action: Got capacity at '+timestamp);
});
