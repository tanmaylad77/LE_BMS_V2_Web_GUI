"""A silent but still-open USB handle, with synthetic replies and no hardware."""
import asyncio
import json
import queue

import pytest

from bms_gui_backend import serial_transport as transport
from bms_gui_backend.discovery import UsbIdentity
from server.main import create_app
from server.security import Settings
from test_verified_transactions import identity, BOOT


async def until(predicate):
    async def wait():
        while not predicate():
            await asyncio.sleep(.01)
    await asyncio.wait_for(wait(), 4)


def test_silent_verified_port_reopens_same_identity_and_never_replays_writes(tmp_path, monkeypatch):
    async def scenario():
        app = create_app(Settings(tmp_path/'state', command_seconds=.1))
        hub, store = app.state.hub, app.state.store
        opened, commands, resolved = [], [], []
        monkeypatch.setattr(transport, 'RX_SILENCE_SECONDS', .35)

        class Device:
            is_open = True

            def __init__(self):
                self.incoming = queue.Queue()

            def write(self, data):
                commands.append(data)
                if data.startswith(b'GET+IDEN='):
                    nonce = data.decode().strip().split('=')[1]
                    self.incoming.put((identity(nonce) + '\r\n').encode())
                return len(data)

            def flush(self):
                pass

            def read(self, size):
                try:
                    return self.incoming.get(timeout=.015)
                except queue.Empty:
                    return b''

            def close(self):
                self.is_open = False

        def native(path, baud):
            assert path == 'selected-usb'
            assert all(not d.is_open for d in opened)
            opened.append(Device())
            return opened[-1]

        def resolve():
            resolved.append(True)
            return 'selected-usb'

        monkeypatch.setattr(transport, '_open_native', native)
        async with app.router.lifespan_context(app):
            hub.selected_identity = UsbIdentity(0x303A, 0x1001, '00:11:22:AA:BB:CC')
            hub.transport.resolve_port = resolve
            await hub.transport.connect('selected-usb')
            await until(lambda: hub.state.connection.verified)
            old_context = hub.broker.controller_context()
            for _ in range(3):  # Short RX gaps keep the same native handle.
                opened[0].incoming.put(b'OK+CAPA=1500\r\n')
                await asyncio.sleep(.15)
            assert len(opened) == 1
            await until(lambda: not hub.state.connection.connected)
            assert not hub.state.connection.verified and not hub.broker.controller_context()
            await until(lambda: len(opened) == 2 and hub.state.connection.verified)
            assert len(resolved) == 4 and hub.broker.controller_context() != old_context
            assert hub.broker.blocked and store.metadata('write-quarantine') == '1'
            assert all(data.startswith(b'GET+') for data in commands)
            events = store.serial_events()
            assert any('No serial RX' in row['detail'] for row in events)
            verify = [json.loads(row['detail']) for row in events if row['event'] == 'verified']
            assert len(verify) == 2 and verify[-1]['previous_boot'] == verify[-1]['boot'] == BOOT
            await hub.request_disconnect()
            await hub.disconnect_task
            assert not hub.transport.connected and hub.transport._task is None
        assert not any(d.is_open for d in opened)
        await hub.handle_line('OK+BOOT=3,reset=9,last_stage=20,last_ms=11455')
        persisted = create_app(Settings(tmp_path/'state')).state.store.serial_events()
        report = json.loads(next(r['detail'] for r in persisted if r['event'] == 'boot_report'))
        assert (report['reset'], report['last_stage'], report['last_ms']) == (9, 20, 11455)
    asyncio.run(scenario())


def test_windows_output_drain_has_deadline(monkeypatch):
    class Busy(transport.serial.SerialBase):
        out_waiting = 1
    port = Busy(port=None, write_timeout=.01)
    monkeypatch.setattr(transport.sys, 'platform', 'win32')
    with pytest.raises(TimeoutError, match='did not drain'):
        transport._drain_output(port)
    port.out_waiting = 0
    transport._drain_output(port)
