"""No physical serial devices: real local sockets/PTYs and an injected COM driver."""
import asyncio
import os
import socket
import sys
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from bms_gui_backend import rx_mirror as rx
from bms_gui_backend.discovery import UsbIdentity
from bms_gui_backend.serial_transport import MAX_LINE_BYTES
from test_verified_transactions import identity, verified_hub


def tcp_config():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return rx.MirrorConfig(tcp_port=sock.getsockname()[1])


async def until(predicate):
    for _ in range(300):
        if predicate():
            return
        await asyncio.sleep(.01)
    pytest.fail('Timed out waiting for mirror state')


def test_tcp_uses_verified_native_rx_and_splits_generations(tmp_path):
    async def run():
        hub = verified_hub(tmp_path)
        hub.cancel_handshake()
        config = tcp_config()
        await hub.mirror.start(config)
        connect = lambda: asyncio.open_connection('127.0.0.1', config.tcp_port)
        hub.selected_identity = UsbIdentity(0x303A,0x1001,'00:11:22:AA:BB:CC')
        hub.transport.port = 'simulated-port'
        async def handshake(tx):
            nonce = tx.decode().strip().partition('=')[2]
            await hub.transport._receive((identity(nonce)+'\r\nboot tail\r\n').encode(), None)
        hub.transport.write.side_effect = handshake
        try:
            early, early_writer = await connect()
            assert await asyncio.wait_for(early.read(),1) == b''
            early_writer.close()
            await hub.verify_controller()
            assert hub.state.connection.verified and hub.mirror.active
            consumer, writer = await connect()
            other, other_writer = await connect()
            await until(lambda: len(hub.mirror.readers) == 2)
            payload = b'  OK+STAT=1 \r\n\r\n\x00\xff\n' + b'x'*(MAX_LINE_BYTES + 7) + b'\n'
            for start in range(0,len(payload),733):
                await hub.transport._receive(payload[start:start+733], hub.transport.on_rx)
            for reader in (other,consumer):
                assert await asyncio.wait_for(reader.readexactly(len(payload)),1) == payload
            other_writer.write(b'SET+OPER=1\r\n')
            await other_writer.drain()
            assert await asyncio.wait_for(other.read(),1) == b''
            assert hub.transport.write.await_count == 1  # Only the upstream handshake.
            old_callback = hub.transport.on_rx
            await hub.transport._receive(b'OK+BOOT=1\r\nprivate pre-verification bytes\n',old_callback)
            assert await asyncio.wait_for(consumer.read(),1) in (b'',b'OK+BOOT=1\r\n')
            await hub.handshake_task
            new_reader, new_writer = await connect()
            await until(lambda: len(hub.mirror.readers) == 1)
            await hub.transport._receive(b'previous read still completing\n',old_callback)
            await hub.transport._receive(b'new generation\r\n',hub.transport.on_rx)
            assert await asyncio.wait_for(new_reader.readexactly(16),1) == b'new generation\r\n'
            await hub.handle_status(False, 'unplugged')
            assert await asyncio.wait_for(new_reader.read(),1) == b''
            for w in (writer,other_writer,new_writer):
                w.close()
        finally:
            await hub.mirror.stop()
    asyncio.run(run())


def test_slow_or_excess_tcp_readers_cannot_stall_other_clients(tmp_path):
    async def run():
        mirror = rx.RxMirror(tmp_path)
        await mirror.start(tcp_config())
        mirror.activate("sim")
        pairs = []
        try:
            for _ in range(rx.MAX_READERS + 1):
                pairs.append(await asyncio.open_connection('127.0.0.1', mirror.config.tcp_port))
            assert await asyncio.wait_for(pairs[-1][0].read(),1) == b''
            slow = pairs[0][1].get_extra_info('socket').getsockname()
            lagging = next(r for r in mirror.readers if r.transport.get_extra_info('peername') == slow)
            # Deterministically saturate the transport just below the per-reader limit.
            lagging.transport.get_write_buffer_size = lambda: rx.LIMIT - 1
            mirror.publish(b'live\r\n')
            assert await asyncio.wait_for(pairs[0][0].read(),1) == b''
            for reader,_ in pairs[1:-1]:
                assert await asyncio.wait_for(reader.readexactly(6),1) == b'live\r\n'
            assert mirror.overruns == 1
        finally:
            await mirror.stop()
            for _,writer in pairs:
                writer.close()
    asyncio.run(run())


@pytest.mark.skipif(os.name != 'posix', reason='POSIX termios')
def test_pty_reader_error_leaves_tcp_and_verified_session_running(tmp_path, monkeypatch):
    import termios
    import tty
    async def run():
        mirror = rx.RxMirror(tmp_path)
        await mirror.start(rx.MirrorConfig(tcp_port=tcp_config().tcp_port, pty=True))
        mirror.activate('sim')
        reader, writer = await asyncio.open_connection('127.0.0.1', mirror.config.tcp_port)
        await until(lambda: bool(mirror.readers))
        fd = os.open(mirror.link, os.O_RDONLY | os.O_NOCTTY)
        try:
            monkeypatch.setattr(tty, 'setraw', Mock(side_effect=termios.error('Peer gone')))
            mirror.publish(b'first\n')
            mirror.publish(b'second\n')
            assert await asyncio.wait_for(reader.readexactly(13), 1) == b'first\nsecond\n'
            assert mirror.active and not mirror.status()['serial_ready']
        finally:
            os.close(fd)
            writer.close()
            await mirror.stop()
    asyncio.run(run())


@pytest.mark.skipif(os.name != 'posix', reason='POSIX PTY')
def test_raw_named_pty_absence_rollover_and_reverse_input(tmp_path):
    async def run():
        mirror = rx.RxMirror(tmp_path)
        await mirror.start(rx.MirrorConfig(pty=True))
        mirror.activate('sim')
        mirror.publish(b'absent data\r\n')
        handle = os.open(mirror.link, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        try:
            payload = b'\x00\xff\r\n\r\n text \n'
            os.write(handle, b'consumer command\r\n')
            mirror.publish(payload)
            assert os.read(handle,1024) == payload
            for _ in range(2048):
                mirror.publish(b'x'*1024)
                if mirror.master is None:
                    break
            assert mirror.overruns == 1
            assert not mirror.link.exists()
            await asyncio.sleep(.3)
            mirror.publish(b'no peer on replacement')
            assert mirror.link.is_symlink()
            with os.fdopen(os.open(mirror.link, os.O_RDONLY | os.O_NOCTTY), 'rb', buffering=0) as fresh:
                mirror.publish(b'latest\r\n')
                assert fresh.read(8) == b'latest\r\n'
            mirror.reset()
            assert not mirror.link.exists()
            mirror.link.write_text("owner file")
            mirror.activate('sim')
            assert not mirror.status()['serial_ready'] and mirror.error
            assert mirror.link.read_text() == 'owner file'
        finally:
            os.close(handle)
            await mirror.stop()
    asyncio.run(run())


@pytest.mark.parametrize('case', ['other_pair','upstream','physical','redirect','duplicate','valid'])
def test_com_open_is_pinned_to_verified_opposite_virtual_endpoints(monkeypatch, case):
    def port(name, id):
        return SimpleNamespace(device=name, hwid='COM0COM\\PORT\\'+id, vid=None,pid=None)
    ports = [port('COM20','CNCA0'),port('COM21','CNCB0')]
    target = {'COM20':r'\Device\com0com10','COM21':r'\Device\com0com20'}
    if case == 'other_pair':
        ports[1].hwid = 'COM0COM\\PORT\\CNCB1'
        target['COM21'] = r'\Device\com0com21'
    if case == 'physical':
        ports[0].vid = 0x303a
    if case == 'redirect':
        target['COM20'] = r'\Device\USBSER000'
    if case == 'duplicate':
        ports.append(ports[0])
    monkeypatch.setitem(sys.modules,'win32file',SimpleNamespace(QueryDosDevice=target.__getitem__))
    monkeypatch.setattr(rx,'list_serial_ports',lambda: ports)
    native = Mock()
    monkeypatch.setattr(rx.serial,'Serial',native)
    config = rx.MirrorConfig(writer='COM20',reader='COM21').validate('nt')
    if case == 'valid':
        rx._open_pair(config, 'COM3')
        native.assert_called_once_with(r'\\.\GLOBALROOT\Device\com0com10',115200,timeout=0,write_timeout=.1)
    else:
        with pytest.raises(ValueError):
            rx._open_pair(config,'com21' if case == 'upstream' else 'COM3')
        native.assert_not_called()


def test_windows_queue_reset_drops_waiting_bytes_and_never_reads_into_central(monkeypatch):
    async def run():
        entered, release = threading.Event(), threading.Event()
        writes, drained = [], []
        class Device:
            dsr = True
            in_waiting = 17
            def __enter__(self): return self
            def __exit__(self,*exc): pass
            def read(self,n):
                self.in_waiting = 0
                drained.append(n)
                return b'consumer input'
            def write(self, data):
                entered.set()
                assert release.wait(2)
                writes.append(data)
                return len(data)
            def reset_output_buffer(self): pass
        monkeypatch.setattr(rx,'_open_pair',lambda config,upstream: Device())
        worker = rx._WindowsOutput(rx.MirrorConfig(writer='COM20',reader='COM21'))
        try:
            worker.reset('COM3')
            await until(lambda: worker.peer)
            worker.offer(b'first')
            await until(entered.is_set)
            worker.offer(b'old queued')
            worker.reset(None)
            release.set()
            worker.reset('COM3')
            await until(lambda: worker.peer)
            worker.offer(b'fresh')
            await until(lambda: len(writes)==2)
            assert writes == [b'first', b'fresh'] and drained
            worker.offer(b'x'*(rx.LIMIT+1))
            assert not worker.ready and not worker.pending and worker.error
        finally:
            release.set()
            worker.reset(None,stop=True)
            await asyncio.to_thread(worker.thread.join,2)
            assert not worker.thread.is_alive()
    asyncio.run(run())


def test_private_configuration_restart_and_endpoint_isolation(tmp_path, monkeypatch):
    import json
    from server import manage
    from server.main import create_app
    from server.security import Settings
    state = tmp_path/'state'
    monkeypatch.setenv('LE_BMS_DATA_DIR', str(state))
    settings = Settings(state)
    async def run():
        app = create_app(settings)
        async with app.router.lifespan_context(app):
            assert 'rx_mirror' not in await app.state.hub.snapshot()
        # A busy listener must not start a different endpoint or break the service.
        with socket.socket() as occupied:
            occupied.bind(('127.0.0.1',0))
            occupied.listen()
            port = occupied.getsockname()[1]
            monkeypatch.setattr(sys, 'argv', ['manage','rx-mirror','--tcp',str(port)])
            manage.main()
            async with app.router.lifespan_context(app):
                info = (await app.state.hub.snapshot())['rx_mirror']
                assert info['tcp_error'] and info['tcp_port'] is None and not info['verified_stream']
        assert json.loads(app.state.store.metadata('rx-mirror'))['tcp_port'] == port
        monkeypatch.setattr(sys,'argv',['manage','rx-mirror','--off'])
        manage.main()
        app = create_app(settings)
        async with app.router.lifespan_context(app):
            assert 'rx_mirror' not in await app.state.hub.snapshot()
    asyncio.run(run())


def test_tcp_read_only_smoke_utility(tmp_path):
    from pathlib import Path
    async def run():
        mirror = rx.RxMirror(tmp_path)
        await mirror.start(tcp_config())
        mirror.activate('sim')
        worker = await asyncio.create_subprocess_exec(sys.executable,
            str(Path(__file__).resolve().parents[1]/'tools/check_rx_mirror.py'),
            '--tcp',str(mirror.config.tcp_port),stdout=asyncio.subprocess.PIPE)
        try:
            await until(lambda: bool(mirror.readers))
            mirror.publish(b'OK+VPCK=5300\r\nOK+IPCK=35\r\n')
            output,_ = await asyncio.wait_for(worker.communicate(),3)
            assert worker.returncode == 0 and b'2 Central records' in output
        finally:
            if worker.returncode is None:
                worker.kill()
                await worker.wait()
            await mirror.stop()
    asyncio.run(run())
