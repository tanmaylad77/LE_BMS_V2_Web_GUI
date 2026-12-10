"""Wrong-port recovery uses only a PTY and blocked in-memory serial port."""
from conftest import identify_test_controller
import asyncio
from contextlib import asynccontextmanager
import os
from pathlib import Path
import threading
import time
import httpx
import pytest
from server.main import create_app
from server.security import Settings

@asynccontextmanager
async def backend(tmp_path):
    app = create_app(Settings(tmp_path / 'state', command_seconds=.05))
    store = app.state.store
    store.initialize()
    store.manage_user('operator', role='operator', password='only simulated account')
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://127.0.0.1:8000') as client:
            auth = (await client.get('/api/auth')).json()
            client.headers.update({'Origin':'http://127.0.0.1:8000', 'X-CSRF-Token':auth['csrf']})
            login = await client.post('/api/login', json={'name':'operator','password':'only simulated account'})
            client.headers['X-CSRF-Token'] = login.json()['csrf']
            yield app, client

async def until(predicate, seconds=2):
    end = time.monotonic() + seconds
    while not predicate():
        if time.monotonic() > end:
            raise AssertionError('Timed out waiting for simulated state.')
        await asyncio.sleep(.005)

@pytest.mark.skipif(not hasattr(os, 'openpty'), reason='POSIX PTY required')
def test_silent_usb_candidate_cannot_poll_or_write_and_disconnects(tmp_path, monkeypatch):
    async def scenario():
        master, slave = os.openpty()
        os.set_blocking(master, False)
        async def drain_without_reply():
            while True:
                try:
                    os.read(master, 4096)
                except BlockingIOError:
                    pass
                await asyncio.sleep(.005)
        drainer = asyncio.create_task(drain_without_reply())
        try:
            async with backend(tmp_path) as (app, client):
                hub = app.state.hub
                attempts = []
                original = hub.transport.write
                async def counted(data):
                    attempts.append(data)
                    await original(data)
                hub.transport.write = counted
                from bms_gui_backend.serial_transport import SerialPortInfo
                monkeypatch.setattr('server.main.list_serial_ports', lambda: [SerialPortInfo(os.ttyname(slave), 'simulated Central candidate', '', 0x303A, 0x1001, 'SIM-CENTRAL')])
                hub.broker.blocked = True  # Prior uncertainty cannot disappear on Disconnect.
                assert (await client.post('/api/connect', json={'connection_context':hub.broker.connection_context(), 'port':os.ttyname(slave)})).status_code == 200
                await until(lambda: hub.state.connection.connected and attempts)
                assert not hub.state.connection.verified
                assert attempts[0].startswith(b'GET+IDEN=')
                assert (await client.post('/api/command', json={'command':'GET+CAPA'})).status_code == 409
                assert (await client.post('/api/command', json={'command':'SET+PSOC=5000'})).status_code == 409
                hub.poll_capture()
                assert not hub.broker.operations
                tx_before = len(attempts)
                response = await asyncio.wait_for(client.post('/api/disconnect', json={'connection_context':hub.broker.connection_context()}), 1)
                assert response.status_code == 202
                await until(lambda: not hub.state.connection.disconnecting and not hub.state.connection.connected)
                assert hub.broker.queue.empty() and hub.broker.blocked
                assert not hub.transport.connected and len(attempts) == tx_before
        finally:
            drainer.cancel()
            await asyncio.gather(drainer, return_exceptions=True)
            os.close(master)
            os.close(slave)
    asyncio.run(scenario())


def test_disconnect_waits_for_native_handoff_and_is_idempotent(tmp_path):
    entered, release = threading.Event(), threading.Event()
    class Port:
        is_open = True
        writes = 0
        closes = 0
        def write(self, data):
            self.writes += 1
            return len(data)
        def flush(self):
            entered.set()
            assert release.wait(5)
        def close(self):
            self.closes += 1
            self.is_open = False
    async def scenario():
        async with backend(tmp_path) as (app, client):
            hub, port = app.state.hub, Port()
            hub.transport._serial = port
            hub.state.connection.connected = True
            hub.state.connection.verified = True
            hub.protocol = {"boot":"a"*32, "caps":{"txn_capa", "txn_psoc", "txn_rtct"}, "last":0}
            first = (await client.post('/api/command', json={'command':'SET+PSOC=5000', **identify_test_controller(hub)})).json()['operation']
            await until(entered.is_set)
            queued = (await client.post('/api/command', json={'command':'GET+CAPA'})).json()['operation']
            response = await asyncio.wait_for(client.post('/api/disconnect', json={'connection_context':hub.broker.connection_context()}), .5)
            assert response.status_code == 202
            assert response.json()['connection']['disconnecting']
            assert response.json()['connection']['connected']  # Port really remains open.
            job, generation = hub.disconnect_task, hub.broker.generation
            for _ in range(2):
                assert (await client.post('/api/disconnect', json={'connection_context':hub.broker.connection_context()})).status_code == 202
                hub.poll_capture()
            assert hub.disconnect_task is job and hub.broker.generation == generation
            assert hub.broker.queue.empty()
            assert (await client.post('/api/command', json={'command':'GET+BCAP'})).status_code == 409
            assert (await client.post('/api/connect', json={'connection_context':hub.broker.connection_context(), 'port':'/fake'})).status_code == 409
            queued_result = (await client.get('/api/operations/'+queued['id'])).json()['operation']
            assert queued_result['status'] == 'rejected' and queued_result['sent_at'] is None
            assert port.writes == 1 and port.closes == 0
            assert hub.broker.connection_lock.locked() and hub.transport._write_lock.locked()
            release.set()
            await asyncio.wait_for(job, 2)
            final = (await client.get('/api/operations/'+first['id'])).json()['operation']
            assert final['status'] == 'uncertain'
            assert hub.broker.blocked and hub.store.metadata('write-quarantine') == '1'
            assert port.writes == 1 and port.closes == 1
            assert not hub.state.connection.connected and not hub.state.connection.disconnecting
            assert (await client.post('/api/disconnect', json={'connection_context':hub.broker.connection_context()})).status_code == 202
            assert port.closes == 1  # Already disconnected: no second close.
    try:
        asyncio.run(scenario())
    finally:
        release.set()


def test_disconnect_survives_request_cancellation(tmp_path):
    async def scenario():
        async with backend(tmp_path) as (app, client):
            hub = app.state.hub
            hub.state.connection.connected = True
            hub.state.connection.verified = True
            hub.protocol = {"boot":"a"*32, "caps":{"txn_capa", "txn_psoc", "txn_rtct"}, "last":0}
            entered, release = asyncio.Event(), asyncio.Event()
            async def blocked_broadcast():
                entered.set()
                await release.wait()
            hub.broadcast = blocked_broadcast
            request = asyncio.create_task(hub.request_disconnect())
            await entered.wait()
            job = hub.disconnect_task
            request.cancel()
            with pytest.raises(asyncio.CancelledError):
                await request
            assert not job.cancelled()
            release.set()
            await asyncio.wait_for(job, 1)
            assert not hub.state.connection.connected and not hub.state.connection.disconnecting
    asyncio.run(scenario())


def test_disconnect_during_delayed_native_open_closes_handle_without_connected_callback(tmp_path, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    class Port:
        is_open = False
        closes = 0
        def open(self):
            entered.set()
            assert release.wait(5)
            self.is_open = True
        def close(self):
            self.closes += 1
            self.is_open = False
    port = Port()
    def closed_serial(*args, **kwargs):
        assert kwargs['port'] is None
        return port
    monkeypatch.setattr('bms_gui_backend.serial_transport.serial.Serial', closed_serial)
    async def scenario():
        async with backend(tmp_path) as (app, client):
            hub = app.state.hub
            statuses = []
            original = hub.transport.on_status
            async def status(connected, error):
                statuses.append(connected)
                await original(connected, error)
            hub.transport.on_status = status
            from bms_gui_backend.serial_transport import SerialPortInfo
            monkeypatch.setattr('server.main.list_serial_ports', lambda: [SerialPortInfo('/simulated-delayed-open', 'simulated Central', '', 0x303A, 0x1001, 'SIM-CENTRAL')])
            assert (await client.post('/api/connect', json={'connection_context':hub.broker.connection_context(), 'port':'/simulated-delayed-open'})).status_code == 200
            await until(entered.is_set)
            response = await client.post('/api/disconnect', json={'connection_context':hub.broker.connection_context()})
            assert response.status_code == 202 and response.json()['connection']['disconnecting']
            job = hub.disconnect_task
            assert not job.done() and hub.transport._write_lock.locked()
            hub.transport._task.cancel()  # A second cancellation must not lose the handle.
            await asyncio.sleep(.01)
            assert not job.done() and port.closes == 0
            release.set()
            await asyncio.wait_for(job, 2)
            assert port.closes == 1 and not port.is_open
            assert True not in statuses
            assert hub.transport._serial is None and hub.transport._task is None
            assert not hub.state.connection.connected and not hub.state.connection.disconnecting
            assert not hub.broker.operations  # No initial queries were sent after stop.
    try:
        asyncio.run(scenario())
    finally:
        release.set()
