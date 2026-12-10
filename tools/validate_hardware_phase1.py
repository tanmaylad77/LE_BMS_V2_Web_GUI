"""Authorized, limited live check. Does not touch supply/AD or change saved config.
Run only AFTER fixture owner releases handles. All serial opens go through the
production HTTP backend. Private temporary accounts are removed on exit.
"""
from __future__ import annotations
import argparse
import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import httpx
from serial.tools import list_ports
import uvicorn
import websockets
from server.main import create_app
from server.security import Settings, COOKIE

ROOT = Path(__file__).resolve().parents[1]

def utc():
    return datetime.now(timezone.utc).isoformat()

def discover(identity):
    ports = [p for p in list_ports.comports() if p.vid == 0x303A and p.pid == 0x1001 and p.serial_number == identity]
    if len(ports) != 1:
        raise RuntimeError('Expected exactly one Central USB identity; no serial open performed.')
    port = ports[0]
    aliases = [port.device, port.device.replace('/dev/cu.', '/dev/tty.')]
    owner = subprocess.run(['lsof', '-Fn', *aliases], capture_output=True, text=True)
    if owner.stdout.strip():
        raise RuntimeError('Central has an existing handle owner; no serial open performed.')
    return {'device': port.device, 'vid': hex(port.vid), 'pid': hex(port.pid), 'serial_number': port.serial_number, 'location': port.location, 'description': port.description}

async def run(args):
    if not args.fixture_released:
        raise RuntimeError('Wait for fixture readiness/release; --fixture-released is required.')
    identity = discover(args.identity)
    stamp = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H%M%SZ')
    evidence = ROOT / 'docs/evidence' / stamp
    evidence.mkdir(parents=True, exist_ok=False)
    raw = open(evidence / 'serial.jsonl', 'w')
    results = []
    transmissions = []
    snapshots = {}
    def record(event, **detail):
        row = {'at': utc(), 'monotonic': time.monotonic(), 'event': event, **detail}
        raw.write(json.dumps(row, separators=(',', ':')) + '\n')
        raw.flush()
    def check(name, passed, **detail):
        row = {'at': utc(), 'case': name, 'passed': bool(passed), **detail}
        results.append(row)
        record('check', **row)
        print(json.dumps(row), flush=True)
    private = tempfile.TemporaryDirectory(prefix='le-bms-hardware-state-')
    origin = f'http://127.0.0.1:{args.http_port}'
    app = create_app(Settings(Path(private.name) / 'state', public_url=origin))
    hub, store = app.state.hub, app.state.store
    store.initialize()
    names = ('hw-viewer', 'hw-operator', 'hw-operator2')
    passwords = {name: secrets.token_urlsafe(24) for name in names}
    for name in names:
        store.manage_user(name, role='viewer' if name == 'hw-viewer' else 'operator', password=passwords[name])
    loginfile = Path(private.name) / 'browser-login.json'
    loginfile.write_text(json.dumps({'url': origin, 'username': 'hw-viewer', 'password': passwords['hw-viewer']}))
    loginfile.chmod(0o600)
    original_line, original_write = hub.transport.on_line, hub.transport.write
    async def line(value):
        record('rx', line=value, generation=hub.broker.generation)
        await original_line(value)
    async def write(data, *, before_handoff=None):
        text = data.decode().strip()
        if not text.startswith('GET+'):
            capture = hub.state.snapshot()['derived']['b_node']['capture']
            age = time.time() - datetime.fromisoformat(capture.get('status_at', '1970-01-01T00:00:00+00:00')).timestamp()
            if text != 'SET+BCAP=1' or capture.get('active') is not False or not 0 <= capture.get('live_count', 16) < 16 or not 0 <= age < 2:
                raise RuntimeError('Live harness blocked a non-read command without safe refusal conditions.')
        record('tx-attempt', command=text, generation=hub.broker.generation)
        transmissions.append(text)
        await original_write(data, before_handoff=before_handoff)
        record('tx-handoff', command=text, generation=hub.broker.generation)
    hub.transport.on_line, hub.transport.write = line, write
    server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=args.http_port, proxy_headers=False, log_level='warning', access_log=False))
    server_task = asyncio.create_task(server.serve())
    clients = []
    sockets = []
    async def client(name=None):
        c = httpx.AsyncClient(base_url=origin, timeout=15)
        clients.append(c)
        auth = (await c.get('/api/auth')).json()
        c.headers.update({'Origin': origin, 'X-CSRF-Token': auth['csrf']})
        if name:
            response = await c.post('/api/login', json={'name': name, 'password': passwords[name]})
            response.raise_for_status()
            c.headers['X-CSRF-Token'] = response.json()['csrf']
        return c
    async def snapshot(c, label=None):
        data = (await c.get('/api/state')).json()
        if label:
            snapshots[label] = data
        return data
    async def connection_target(c):
        return {'connection_context': (await snapshot(c))['command_control']['connection_context']}

    async def wait_idle():
        await asyncio.wait_for(hub.broker.queue.join(), 40)
    async def operation(c, command, reviewed=None):
        body = {'command': command}
        if command.startswith('SET+'):
            if not reviewed or not reviewed['command_control'].get('controller_context'):
                raise RuntimeError('Review a verified controller snapshot before submitting a write.')
            body['controller_context'] = reviewed['command_control']['controller_context']
        response = await c.post('/api/command', json=body)
        if response.status_code != 202:
            record('submission', command=command, http=response.status_code, detail=response.json())
            return {'status': 'http-rejected', 'http': response.status_code, 'command': command, 'detail': response.json()}
        op = response.json()['operation']
        for _ in range(300):
            current = await c.get('/api/operations/' + op['id'])
            current.raise_for_status()
            op = current.json()['operation']
            if op['status'] != 'pending':
                record('operation', operation=op)
                return op
            await asyncio.sleep(.05)
        raise RuntimeError('Operation did not terminate within harness deadline.')
    async def socket(c):
        ws = await websockets.connect(origin.replace('http:', 'ws:') + '/ws', origin=origin, additional_headers={'Cookie': COOKIE + '=' + c.cookies.get(COOKIE)}, proxy=None, max_queue=1)
        sockets.append(ws)
        return ws
    async def latest(ws, count=2):
        data = None
        for _ in range(count):
            data = json.loads(await asyncio.wait_for(ws.recv(), 8))
        if count > 1:
            # Subscriptions begin before serial connect. Drain initial empty
            # frames rather than treating a buffered pre-connect frame as live.
            for _ in range(100):
                if data['connection']['connected'] and data['telemetry'] and data['command_control']['generation'] == hub.broker.generation:
                    break
                data = json.loads(await asyncio.wait_for(ws.recv(), 8))
        return data
    async def closed(ws):
        try:
            while True:
                await asyncio.wait_for(ws.recv(), 3)
        except websockets.ConnectionClosed as exc:
            return exc.rcvd.code if exc.rcvd else None
    try:
        for _ in range(100):
            if server.started:
                break
            if server_task.done():
                await server_task
                raise RuntimeError('Preview server failed to start.')
            await asyncio.sleep(.05)
        record('fixture-released', identity=identity, public_url=origin, scope='Mac, read-only config; supply/stimulus untouched')
        print(f'LIVE_BACKEND {origin} PRIVATE_VIEWER_LOGIN {loginfile} EVIDENCE {evidence}', flush=True)
        anonymous, viewer, operator, second = await client(), await client(names[0]), await client(names[1]), await client(names[2])
        before = len(transmissions)
        denied = []
        for c, role in ((anonymous, 'anonymous'), (viewer, 'viewer')):
            for path, body in [('/api/connect', {'port': identity['device']}), ('/api/disconnect', {}), ('/api/command', {'command': 'GET+CDBG'}), ('/api/command', {'command': 'SET+PSOC=5000'}), ('/api/b-node', {'action': 'clear_order'}), ('/api/b-node', {'action': 'get_order'})]:
                r = await c.post(path, json=body)
                denied.append({'role': role, 'path': path, 'http': r.status_code})
        check('anonymous_viewer_mutations_no_tx', all(d['http'] in (401, 403) for d in denied) and len(transmissions) == before, responses=denied, tx_delta=len(transmissions)-before)
        check('anonymous_state_denied', (await anonymous.get('/api/state')).status_code == 401)
        viewer_ws, second_ws = await socket(viewer), await socket(second)
        await latest(viewer_ws, 1)
        await latest(second_ws, 1)
        check('two_clients_subscribe_without_serial_tx', len(transmissions) == before)
        response = await operator.post('/api/connect', json={**await connection_target(operator), 'port': identity['device']})
        response.raise_for_status()
        for _ in range(100):
            if (await snapshot(operator))['connection']['connected']:
                break
            await asyncio.sleep(.1)
        await wait_idle()
        await asyncio.sleep(3)
        baseline = await snapshot(operator, 'baseline')
        check('real_central_connected', baseline['connection']['connected'], generation=baseline['command_control']['generation'], connection=baseline['connection'])
        for command in ('GET+BCAP', 'GET+BORD', 'GET+BDBG', 'GET+CAPA', 'GET+PSOC', 'GET+RCAP', 'GET+RTCT', 'GET+RTCS', 'GET+CDBG'):
            op = await operation(operator, command)
            check('read_' + command[4:], op['status'] == 'confirmed', operation=op)
        baseline = await snapshot(operator, 'baseline_after_queries')
        first_stream, second_stream = await asyncio.gather(latest(viewer_ws), latest(second_ws))
        check('two_clients_real_shared_stream', first_stream['command_control']['generation'] == second_stream['command_control']['generation'] and bool(first_stream['telemetry']) and bool(second_stream['telemetry']), first_keys=sorted(first_stream['telemetry']), second_keys=sorted(second_stream['telemetry']), generations=[first_stream['command_control']['generation'], second_stream['command_control']['generation']])
        pair = await asyncio.gather(operation(operator, 'GET+CAPA'), operation(second, 'GET+CDBG'))
        check('two_operators_queued_reads', all(o['status'] == 'confirmed' for o in pair), operations=pair)
        for key in ('CFRESH', 'IFRESH', 'ISHN', 'IINS', 'VFRESH', 'VCEL', 'TEMP', 'CDBG', 'RTCS'):
            record('telemetry-observation', key=key, value=baseline['telemetry'].get(key), updated_at=baseline['updated_at'].get(key))
        capture = baseline['derived']['b_node']['capture']
        if not args.skip_capture_refusal and capture.get('active') is False and capture.get('live_count') == 0 and not baseline['command_control']['writes_paused']:
            await operation(operator, 'GET+BCAP')
            before_order = (await snapshot(operator))['telemetry'].get('BORD')
            op = await operation(operator, 'SET+BCAP=1', baseline)
            await operation(operator, 'GET+BORD')
            after_order = (await snapshot(operator))['telemetry'].get('BORD')
            check('safe_capture_start_refusal', op['status'] == 'rejected' and before_order == after_order, operation=op, saved_order_unchanged=before_order == after_order)
        else:
            record('skipped', case='safe_capture_start_refusal', reason='All live/active/unknown state or write quarantine; no SET attempted.')
        # Gate only queue dispatch to guarantee the test request is still queued
        # when local account revocation occurs. No hardware response is fabricated.
        await wait_idle()
        await hub.broker.connection_lock.acquire()
        try:
            r = await second.post('/api/command', json={'command': 'GET+CAPA'})
            r.raise_for_status()
            queued = r.json()['operation']
            tx_before = len(transmissions)
            store.manage_user(names[2], role='viewer')
        finally:
            hub.broker.connection_lock.release()
        await wait_idle()
        final = (await operator.get('/api/operations/' + queued['id'])).json()['operation']
        check('queued_session_revocation', final['status'] == 'rejected' and all(x != 'GET+CAPA' for x in transmissions[tx_before:]), operation=final, controlled_queue_gate=True)
        check('open_socket_revocation', await closed(second_ws) == 4401)
        response = await viewer.post('/api/logout', json={})
        check('logout_http_and_live_socket', response.status_code == 200 and await closed(viewer_ws) == 4401 and (await viewer.get('/api/state')).status_code == 401)
        await wait_idle()
        generation = (await snapshot(operator))['command_control']['generation']
        response = await operator.post('/api/disconnect', json=await connection_target(operator))
        response.raise_for_status()
        for _ in range(100):
            disconnected = await snapshot(operator)
            if not disconnected['connection'].get('disconnecting'):
                break
            await asyncio.sleep(.05)
        check('logical_disconnect_resets_snapshot', not disconnected['connection']['connected'] and disconnected['telemetry'] == {} and disconnected['updated_at'] == {} and disconnected['command_control']['generation'] > generation, snapshot=disconnected)
        response = await operator.post('/api/connect', json={**await connection_target(operator), 'port': '/dev/cu.le_bms_phase1_nonexistent'})
        response.raise_for_status()
        await asyncio.sleep(1.2)
        missing = await snapshot(operator)
        tx_before = len(transmissions)
        op = await operation(operator, 'GET+CAPA')
        check('missing_device_no_command_handoff', not missing['connection']['connected'] and bool(missing['connection']['error']) and op['status'] == 'rejected' and len(transmissions) == tx_before, operation=op, connection=missing['connection'])
        await operator.post('/api/disconnect', json=await connection_target(operator))
        for _ in range(100):
            if not (await snapshot(operator))['connection'].get('disconnecting'):
                break
            await asyncio.sleep(.05)
        rediscovered = discover(args.identity)
        response = await operator.post('/api/connect', json={**await connection_target(operator), 'port': rediscovered['device']})
        response.raise_for_status()
        for _ in range(100):
            if (await snapshot(operator))['connection']['connected']:
                break
            await asyncio.sleep(.1)
        await wait_idle()
        after = await snapshot(operator, 'after_reconnect')
        check('reconnect_generation_fresh_observations', after['connection']['connected'] and after['command_control']['generation'] > generation and all(at >= after['connection']['last_connected_at'] for at in after['updated_at'].values()), generation=after['command_control']['generation'])
        check('capacity_saved_order_preserved', after['telemetry'].get('CAPA') == baseline['telemetry'].get('CAPA') and after['telemetry'].get('BORD') == baseline['telemetry'].get('BORD'), capacity=after['telemetry'].get('CAPA'), order=after['telemetry'].get('BORD'))
        # Controlled response-attribution fault: real GET still sent and all raw RX
        # retained, but its broker matching is suppressed. No fixture output change.
        original_observe = hub.broker.observe
        def suppress(value):
            if hub.broker.current and hub.broker.current['command'] == 'GET+CDBG':
                return
            original_observe(value)
        hub.broker.observe = suppress
        try:
            op = await operation(operator, 'GET+CDBG')
        finally:
            hub.broker.observe = original_observe
        check('controlled_read_timeout_quarantine', op['status'] == 'uncertain' and hub.broker.blocked, operation=op, injected_attribution_suppression=True)
        after_timeout = await snapshot(operator, 'after_controlled_timeout')
        if args.hold_seconds:
            # Separate fresh Viewer session permits the coordinator browser check.
            print(f'BROWSER_HOLD {args.hold_seconds}s {origin} PRIVATE_VIEWER_LOGIN {loginfile}', flush=True)
            await asyncio.sleep(args.hold_seconds)
    except Exception as exc:
        check('harness_exception', False, kind=type(exc).__name__, detail=str(exc))
    finally:
        for ws in sockets:
            await ws.close()
        # Cleanup via backend when idle; service shutdown also owns disconnect.
        if clients and server.started:
            try:
                await wait_idle()
                await clients[2].post('/api/disconnect', json={})
            except Exception as exc:
                record('cleanup-disconnect', error=type(exc).__name__)
        server.should_exit = True
        try:
            await asyncio.wait_for(server_task, 20)
        finally:
            for c in clients:
                await c.aclose()
        for name in names:
            store.manage_user(name, enabled=False)
        record('cleanup', connected=hub.transport.connected, private_accounts_revoked=True, server_stopped=server_task.done())
        private.cleanup()
        record('temporary_state_removed', exists=Path(private.name).exists())
        raw.close()
        (evidence / 'results.json').write_text(json.dumps({'started_utc': stamp, 'host': 'Mac', 'identity': identity, 'fixture_released': True, 'results': results, 'serial_transmissions': transmissions, 'cleanup': {'connected':hub.transport.connected,'temporary_state_removed':not Path(private.name).exists(),'server_stopped':server_task.done()}, 'scope': 'Production backend, no config SETs; optional provably rejected BCAP Start; controlled queue gate/timeout fault separately labelled.'}, indent=2))
        (evidence / 'snapshots.json').write_text(json.dumps(snapshots, indent=2))
    print('EVIDENCE_COMPLETE ' + str(evidence), flush=True)
    return 0 if results and all(r['passed'] for r in results) else 1

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--fixture-released', action='store_true')
    parser.add_argument('--identity', required=True, help='Explicit USB serial from local commissioning records')
    parser.add_argument('--http-port', type=int, default=8767)
    parser.add_argument('--hold-seconds', type=int, default=90)
    parser.add_argument('--skip-capture-refusal', action='store_true')
    args = parser.parse_args()
    raise SystemExit(asyncio.run(run(args)))
