from conftest import identify_test_controller
import asyncio
import base64
import hashlib
import time
from xml.etree import ElementTree
from unittest.mock import AsyncMock
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from server.main import create_app
from server.security import Settings, AuthStore, COOKIE
from bms_gui_backend.broker import Broker
from bms_gui_backend.state import BmsState

PASSWORD = 'test passphrase only'


def test_favicon_style_hash_is_scoped_to_the_served_svg(secured):
    _, client = secured
    page = client.get('/')
    icon = client.get('/static/loup-energy.svg')
    assert icon.status_code == 200 and icon.headers['content-type'].startswith('image/svg+xml')
    rule, = ElementTree.fromstring(icon.content).findall('{http://www.w3.org/2000/svg}style')
    assert 'prefers-color-scheme: dark' in rule.text
    digest = base64.b64encode(hashlib.sha256(rule.text.encode()).digest()).decode()
    default = page.headers['content-security-policy']
    assert "style-src 'self';" in default and 'unsafe-inline' not in default and 'sha256-' not in default
    assert icon.headers['content-security-policy'] == default.replace("style-src 'self';", f"style-src 'self' 'sha256-{digest}';")
    for path in ('/static/app.js', '/static/styles.css', '/api/auth'):
        assert client.get(path).headers['content-security-policy'] == default


def test_install_manifest_and_icons_are_available_before_login(secured):
    _, client = secured
    page = client.get('/')
    assert '<link rel="manifest" href="/static/manifest.json"' in page.text
    manifest = client.get('/static/manifest.json')
    assert manifest.headers['content-type'].startswith('application/json')
    app = manifest.json()
    assert app['name'] == app['short_name'] == 'Loup Energy'
    assert app['id'] == app['start_url'] == app['scope'] == '/'
    assert app['display'] == 'standalone'
    assert {(icon['sizes'], icon['purpose']) for icon in app['icons']} == {
        ('192x192', 'any'), ('512x512', 'any'), ('512x512', 'maskable')}
    for icon in app['icons']:
        response = client.get('/static/' + icon['src'])
        assert response.headers['content-type'] == icon['type'] == 'image/png'
        data = response.content
        assert data[:8] == bytes.fromhex('89504e470d0a1a0a') and data[12:16] == b'IHDR'
        width = int.from_bytes(data[16:20], 'big')
        height = int.from_bytes(data[20:24], 'big')
        assert f'{width}x{height}' == icon['sizes']
    assert client.get('/api/state').status_code == 401
    assert page.headers['cache-control'] == 'no-store'


def login(client, role='operator'):
    auth = client.get('/api/auth').json()
    client.headers.update({'Origin': 'http://127.0.0.1:8000', 'X-CSRF-Token': auth['csrf']})
    response = client.post('/api/login', json={'name': role, 'password': PASSWORD})
    assert response.status_code == 200, response.text
    client.headers['X-CSRF-Token'] = response.json()['csrf']
    return response.json()

def test_permissions_csrf_rotation_logout(secured):
    app, client = secured
    assert client.get('/').headers['cache-control'] == 'no-store'
    assert client.get('/api/state').status_code == 401
    anonymous = client.get('/api/auth').json()
    assert client.post('/api/login', json={'name': 'operator', 'password': PASSWORD}).status_code == 403
    login(client, 'viewer')
    assert client.get('/api/state').status_code == 200
    for path, body in [('/api/command', {'command': 'GET+CAPA'}), ('/api/connect', {'port': '/fake'}), ('/api/disconnect', {}), ('/api/b-node', {'action': 'clear_order'})]:
        assert client.post(path, json=body).status_code == 403
    current = client.headers['X-CSRF-Token']
    client.headers['X-CSRF-Token'] = anonymous['csrf']
    assert client.post('/api/logout', json={}).status_code == 403
    client.headers['X-CSRF-Token'] = current
    token = client.cookies.get(COOKIE)
    assert client.post('/api/logout', json={}).status_code == 200
    assert app.state.store.session(token) is None
    assert client.get('/api/state').status_code == 401

def test_host_origin_and_lan_fail_closed(secured, tmp_path):
    app, client = secured
    login(client)
    assert client.get('/api/state', headers={'Host': 'evil.test'}).status_code == 403
    assert client.post('/api/command', json={'command': 'GET+CAPA'}, headers={'Origin': 'https://evil.test'}).status_code == 403
    for origin in (None, 'https://evil.test'):
        headers = {'Origin': origin} if origin else {}
        client.headers.pop('Origin', None)
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect('/ws', headers=headers):
                pass
    with pytest.raises(ValueError):
        Settings(tmp_path / 'lan', 'http://bms.test', 'lan')
    lan = create_app(Settings(tmp_path / 'lan', 'https://bms.test', 'lan'))
    with TestClient(lan, base_url='https://bms.test', client=('127.0.0.1', 1234)) as c:
        assert c.get('/api/auth').status_code == 403
        response = c.get('/api/auth', headers={'X-Forwarded-Proto': 'https'})
        assert response.status_code == 200
        assert 'Secure' in response.headers['set-cookie']

def test_live_socket_revocation_and_expiry(secured):
    app, client = secured
    login(client)
    with client.websocket_connect('ws://127.0.0.1:8000/ws') as ws:
        assert 'telemetry' in ws.receive_json()
        app.state.store.manage_user('operator', role='viewer')
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_json()
        assert exc.value.code == 4401
    assert client.get('/api/state').status_code == 401
    login(client)
    token = client.cookies.get(COOKIE)
    session = app.state.store.session(token)
    with app.state.store.db() as db:
        db.execute('UPDATE sessions SET seen=? WHERE token=?', (time.time()-1900, session['token']))
    assert client.get('/api/state').status_code == 401

def test_throttle_and_non_loopback(secured):
    app, client = secured
    auth = client.get('/api/auth').json()
    client.headers.update({'Origin': 'http://127.0.0.1:8000', 'X-CSRF-Token': auth['csrf']})
    for _ in range(5):
        assert client.post('/api/login', json={'name': 'operator', 'password': 'wrong'}).status_code == 401
    assert client.post('/api/login', json={'name': 'operator', 'password': PASSWORD}).status_code == 429
    assert not app.state.settings.check_peer({'client': ('192.168.1.2', 123)}, {'host': '127.0.0.1:8000'})

class FakeHub:
    def __init__(self):
        self.state = BmsState()
        self.state.connection.connected = True
        self.transport = type('Transport', (), {})()
        self.transport.write = AsyncMock()
    async def broadcast(self):
        pass

def test_broker_serializes_and_separates_ack_readback(tmp_path):
    async def scenario():
        store = AuthStore(Settings(tmp_path / 'broker'))
        store.initialize()
        hub = FakeHub()
        broker = Broker(hub, store, lambda token: True, .05)
        broker.start()
        seen = []
        async def write(data):
            seen.append(data)
            if data.startswith(b'SET+'):
                broker.observe('OK+CAPA=279')
                broker.observe('OK+CAPA=280')
            else:
                await asyncio.sleep(.01)
                broker.observe('OK+CAPA=280')
        hub.transport.write.side_effect = write
        first = broker.submit('SET+CAPA=280', 'one', 'valid')
        second = broker.submit('GET+CAPA', 'two', 'valid')
        await broker.queue.join()
        assert seen == [b'SET+CAPA=280\r\n', b'GET+CAPA\r\n']
        assert broker.operations[first['id']]['status'] == 'uncertain'
        assert broker.operations[second['id']]['status'] == 'confirmed'
        assert 'RAM' in broker.operations[first['id']]['detail']
        assert 'persistence' in broker.operations[second['id']]['detail']
        await broker.stop()
    asyncio.run(scenario())

@pytest.mark.parametrize('event', ['timeout', 'boot', 'partial', 'periodic'])
def test_unknown_writes_quarantine_late_replies_and_restart(tmp_path, event):
    async def scenario():
        store = AuthStore(Settings(tmp_path / 'broker'))
        store.initialize()
        hub = FakeHub()
        broker = Broker(hub, store, lambda token: True, .02)
        broker.start()
        async def write(data):
            if event == 'boot':
                broker.invalidate('BOOT')
            elif event == 'partial':
                raise RuntimeError('partial write')
            elif event == 'periodic':
                broker.observe('OK+PSOC=5000')
        hub.transport.write.side_effect = write
        op = broker.submit('SET+PSOC=5000', 'operator', 'valid')
        await broker.queue.join()
        assert broker.operations[op['id']]['status'] == 'uncertain'
        broker.observe('OK+PSOC=5000')
        with pytest.raises(RuntimeError):
            broker.submit('SET+PSOC=5000', 'operator', 'valid')
        with pytest.raises(RuntimeError):
            broker.acknowledge('operator')
        await broker.stop()
        restarted = Broker(hub, store, lambda token: True, .02)
        restarted.start()
        assert restarted.blocked
        await restarted.stop()
    asyncio.run(scenario())

def test_queue_rechecks_authorization_and_async_error_not_ack(tmp_path):
    async def scenario():
        store = AuthStore(Settings(tmp_path / 'broker'))
        store.initialize()
        hub = FakeHub()
        valid = {'yes': True}
        broker = Broker(hub, store, lambda token: valid[token], .02)
        broker.start()
        async def write(data):
            broker.observe('ER+BCAP=Ambiguous node loss; capture aborted')
            broker.observe('OK+BCAP=0,0,16')
            valid['yes'] = False
        hub.transport.write.side_effect = write
        first = broker.submit('GET+BCAP', 'one', 'yes')
        second = broker.submit('SET+BCAP=1', 'two', 'yes')
        await broker.queue.join()
        assert broker.operations[first['id']]['status'] == 'confirmed'
        assert broker.operations[second['id']]['status'] == 'rejected'
        assert hub.transport.write.await_count == 1
        await broker.stop()
    asyncio.run(scenario())

def test_late_get_cannot_confirm_next_set_and_ack_then_boot_invalidates(tmp_path):
    async def scenario():
        store = AuthStore(Settings(tmp_path / 'late'))
        store.initialize()
        hub = FakeHub()
        broker = Broker(hub, store, lambda token: True, .02)
        broker.start()
        read = broker.submit('GET+CAPA', 'one', 'ok')
        write = broker.submit('SET+CAPA=280', 'two', 'ok')
        await broker.queue.join()
        broker.observe('OK+CAPA=280')
        assert broker.operations[read['id']]['status'] == 'uncertain'
        assert broker.operations[write['id']]['status'] == 'rejected'
        assert hub.transport.write.await_count == 1
        await broker.stop()
        # Use a clean store for the distinct literal ACK/BOOT race.
        fresh = AuthStore(Settings(tmp_path / 'boot'))
        fresh.initialize()
        broker = Broker(hub, fresh, lambda token: True, .02)
        broker.start()
        async def ack_then_boot(data):
            broker.observe('OK+BCAP=START')
            broker.invalidate('BOOT while transport still finishing')
        hub.transport.write.side_effect = ack_then_boot
        op = broker.submit('SET+BCAP=1', 'one', 'ok')
        await broker.queue.join()
        assert broker.operations[op['id']]['status'] == 'uncertain'
        assert broker.blocked
        await broker.stop()
    asyncio.run(scenario())

def test_thread_write_cancellation_retains_ownership_until_flush_finishes():
    import threading
    from bms_gui_backend.serial_transport import SerialTransport
    entered, release = threading.Event(), threading.Event()
    class Port:
        is_open = True
        writes = 0
        closed = False
        def write(self, data):
            self.writes += 1
            return len(data)
        def flush(self):
            entered.set()
            assert release.wait(2)
        def close(self):
            self.closed = True
            self.is_open = False
    async def scenario():
        transport = SerialTransport(AsyncMock(), AsyncMock())
        port = Port()
        transport._serial = port
        first = asyncio.create_task(transport.write(b'one'))
        await asyncio.to_thread(entered.wait, 1)
        first.cancel()
        second = asyncio.create_task(transport.write(b'two'))
        await asyncio.sleep(.02)
        first.cancel()
        closer = asyncio.create_task(transport._close_serial())
        await asyncio.sleep(.02)
        assert transport._write_lock.locked()
        assert port.writes == 1
        assert not port.closed
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await first
        await second
        await closer
        assert port.writes == 2
        assert port.closed
    try:
        asyncio.run(scenario())
    finally:
        release.set()

def test_complete_signed_cdbg_shape():
    from bms_gui_backend.broker import valid_observation
    arrays = ('frames', 'accepted', 'rejected', 'session', 'current', 'sessionchg', 'instant', 'instant_frames')
    parts = ['live:0|7']
    for name in arrays:
        parts.append(name + '=' + '|'.join(['-123' if name in {'current', 'instant'} else '0'] * 8))
    raw = 'OK+CDBG=' + ','.join(parts + ['unk=0', 'invalid=0', 'instant_invalid=0'])
    assert valid_observation(raw, 'CDBG')
    assert not valid_observation(raw.replace('frames=0|', 'frames=-1|', 1), 'CDBG')
    assert not valid_observation('OK+CDBG=frames=0|0,session=0|0', 'CDBG')


def test_connection_mutation_is_blocked_during_command_and_reconcile(operator_client, monkeypatch):
    app, client = operator_client
    hub = app.state.hub
    hub.state.connection.connected = True
    hub.state.connection.verified = True
    hub.protocol = {"boot":"a"*32, "caps":{"txn_capa", "txn_psoc", "txn_rtct"}, "last":0}
    monkeypatch.setattr(hub.transport, 'write', AsyncMock())
    op = client.post('/api/command', json={'command': 'SET+PSOC=5000', **identify_test_controller(hub)}).json()['operation']
    assert client.post('/api/connect', json={'port': '/fake'}).status_code == 409
    for _ in range(100):
        final = client.get('/api/operations/' + op['id']).json()['operation']
        if final['status'] != 'pending':
            break
        time.sleep(.002)
    assert final['status'] == 'uncertain'
    assert client.post('/api/command', json={'command': 'SET+BCLR=1'}).status_code == 409
    assert client.post('/api/acknowledge', json=identify_test_controller(app.state.hub)).status_code == 409
    replies = {'BCAP': '0,0,16', 'BORD': ','.join(['-']*16), 'CAPA': '280', 'PSOC': '5000', 'RCAP': '14000', 'RTCS': 'present=1,valid=1,lost=0,reason=ok,saved=1791230000,age=3600,maxage=86400,restore=restored'}
    async def reply(data):
        key = data.decode().strip()[4:]
        await hub.handle_line('OK+' + key + '=' + replies[key])
    hub.transport.write.side_effect = reply
    response = client.post('/api/reconcile', json={})
    assert response.status_code == 200
    for operation in response.json()['operations']:
        for _ in range(100):
            result = client.get('/api/operations/' + operation['id']).json()['operation']
            if result['status'] != 'pending':
                break
            time.sleep(.002)
        assert result['status'] == 'confirmed'
    assert client.post('/api/acknowledge', json=identify_test_controller(app.state.hub)).status_code == 200


def test_single_process_ownership(secured):
    app, client = secured
    duplicate = create_app(app.state.settings)
    with pytest.raises(RuntimeError, match='One service process'):
        with TestClient(duplicate, base_url='http://127.0.0.1:8000', client=('127.0.0.1', 1)):
            pass


def test_reconcile_disconnected_or_suspended_returns_conflict_without_operations(operator_client):
    app, client = operator_client
    hub = app.state.hub
    before = len(hub.broker.operations)
    assert client.post('/api/reconcile', json={}).status_code == 409
    assert len(hub.broker.operations) == before
    # Disconnect admission is synchronous; no serial port is opened.
    assert client.post('/api/disconnect', json={'connection_context':hub.broker.connection_context()}).status_code == 202
    assert client.post('/api/reconcile', json={}).status_code == 409
    assert len(hub.broker.operations) == before


def test_acknowledge_rejects_stale_complete_observations(operator_client):
    from bms_gui_backend.broker import RECONCILE_KEYS, RECONCILE_MAX_AGE
    app, client = operator_client
    broker = app.state.hub.broker
    app.state.hub.state.connection.connected = True
    app.state.hub.state.connection.verified = True
    broker.blocked = True
    broker.store.metadata('write-quarantine', '1')
    broker.observed.update({key: time.monotonic() for key in RECONCILE_KEYS})
    broker.observed['CAPA'] -= RECONCILE_MAX_AGE + 1
    assert client.post('/api/acknowledge', json=identify_test_controller(app.state.hub)).status_code == 409
    assert broker.blocked and broker.store.metadata('write-quarantine') == '1'
    broker.observed['CAPA'] = time.monotonic()
    assert client.post('/api/acknowledge', json=identify_test_controller(app.state.hub)).status_code == 200
    assert not broker.blocked


def test_stale_browser_cannot_disconnect_clear_pause_or_start_capture(operator_client):
    app, client = operator_client
    hub = app.state.hub
    hub.state.connection.connected = hub.state.connection.verified = True
    identify_test_controller(hub)
    previous = client.get('/api/state').json()['command_control']
    hub.broker.invalidate('new serial session')
    hub.broker.blocked = True
    for route, body in (
        ('/api/acknowledge', {'controller_context': previous['controller_context']}),
        ('/api/b-node', {'action':'start_capture', 'controller_context': previous['controller_context']}),
        ('/api/disconnect', {'connection_context': previous['connection_context']}),
        ('/api/connect', {'port':'unopened', 'connection_context': previous['connection_context']}),
    ):
        assert client.post(route, json=body).status_code == 409
    assert hub.broker.blocked and hub.broker.queue.empty() and hub.disconnect_task is None
