import asyncio
import json
import plistlib
from unittest.mock import Mock
import pytest
from bms_gui_backend.discovery import UsbIdentity, bench_status, select_identity, usb_serial_inventory
from bms_gui_backend.serial_transport import SerialPortInfo, SerialTransport


def port(device='/fake/central', serial='CENTRAL-UNIQUE', vid=0x303A, pid=0x1001):
    return SerialPortInfo(device, 'USB', '', vid, pid, serial)


def test_identity_resolves_new_path_and_never_reused_or_duplicate_path():
    identity = select_identity('/fake/central', [port()])
    assert identity.resolve([port('/fake/new'), port('/fake/central', 'OTHER')]) == '/fake/new'
    with pytest.raises(RuntimeError, match='missing'):
        identity.resolve([port('/fake/central', 'OTHER')])
    with pytest.raises(RuntimeError, match='ambiguous'):
        identity.resolve([port('/fake/a'), port('/fake/b')])
    assert UsbIdentity.decode(identity.encode()) == identity


@pytest.mark.parametrize('entry', [port(serial=None), port(serial=''), port(serial='000000'), port(vid=0x1234), port(serial='SUPPLY-TEST-001', vid=0x2E8A, pid=0x000A)])
def test_unknown_identity_and_instruments_cannot_be_selected(entry):
    with pytest.raises(ValueError):
        select_identity(entry.device, [entry])


EXPECTED = {'DPS150':'SUPPLY-TEST-001', 'Analog Discovery 3':'AD3-TEST-001', 'MPLAB SNAP':'SNAP-TEST-001'}

def test_bench_enumeration_detected_missing_unknown_without_device_probes():
    result = bench_status([], lambda: {'SUPPLY-TEST-001', 'AD3-TEST-001'}, expected=EXPECTED)
    assert [row['status'] for row in result['devices']] == ['detected', 'detected', 'missing']
    def unavailable():
        raise RuntimeError('enumeration failed')
    result = bench_status([port(serial='SUPPLY-TEST-001')], unavailable, expected=EXPECTED)
    assert [row['status'] for row in result['devices']] == ['detected', 'unknown', 'unknown']


def test_macos_metadata_walk_is_read_only(monkeypatch):
    import bms_gui_backend.discovery as discovery
    monkeypatch.setattr(discovery.sys, 'platform', 'darwin')
    run = Mock(return_value=Mock(stdout=plistlib.dumps([{'IORegistryEntryChildren':[{'USB Serial Number':'SNAP-TEST-001'}]}])))
    monkeypatch.setattr(discovery.subprocess, 'run', run)
    assert usb_serial_inventory() == {'SNAP-TEST-001'}
    assert run.call_args.args[0] == ['/usr/sbin/ioreg', '-p', 'IOUSB', '-l', '-a']


def test_transport_resolves_identity_before_each_open_and_blocks_ambiguity(monkeypatch):
    async def scenario():
        async def noop(*args): pass
        transport = SerialTransport(noop, noop)
        current = [port('/fake/a')]
        identity = UsbIdentity.from_port(current[0])
        transport.port = '/fake/a'
        transport.resolve_port = lambda: identity.resolve(current)
        native = Mock(return_value=Mock(is_open=True))
        monkeypatch.setattr('bms_gui_backend.serial_transport._open_native', native)
        await transport._open_serial()
        assert native.call_args.args[0] == '/fake/a'
        await transport._close_serial()
        current[:] = [port('/fake/b')]
        await transport._open_serial()
        assert native.call_args.args[0] == '/fake/b'
        await transport._close_serial()
        current.append(port('/fake/c'))
        with pytest.raises(RuntimeError, match='ambiguous'):
            await transport._open_serial()
        assert native.call_count == 2
    asyncio.run(scenario())


def test_reused_path_belonging_to_instrument_is_blocked_before_native_open(monkeypatch):
    async def scenario():
        async def noop(*args): pass
        transport=SerialTransport(noop,noop)
        selected=UsbIdentity.from_port(port())
        transport.port='/fake/central'
        instrument=port('/fake/central','SUPPLY-TEST-001',vid=0x2E8A,pid=0x000A)
        transport.resolve_port=lambda:selected.resolve([instrument])
        native=Mock();monkeypatch.setattr('bms_gui_backend.serial_transport.serial.Serial',native)
        with pytest.raises(RuntimeError,match='missing'):await transport._open_serial()
        native.assert_not_called()
        with pytest.raises(ValueError):select_identity('/fake/central',[port(serial='SUPPLY-TEST-001')], forbidden_serials=EXPECTED.values())
    asyncio.run(scenario())


def test_partial_usb_enumeration_retains_detections_and_marks_absence_unknown():
    from bms_gui_backend.discovery import InventoryError
    def partial():raise InventoryError('unreadable entry', {'AD3-TEST-001'})
    result=bench_status([],partial, expected=EXPECTED)
    assert [row['status'] for row in result['devices']]==['unknown','detected','unknown']


def test_windows_composite_physical_serial_and_generated_instance(monkeypatch):
    from bms_gui_backend import serial_transport
    parent = port('COM3', '00:11:22:AA:BB:CC')
    generated = port('COM4', '6&ABC123&0&0000')
    monkeypatch.setattr(serial_transport.sys, 'platform', 'win32')
    monkeypatch.setattr(serial_transport.serial.tools.list_ports, 'comports', lambda: [parent, generated])
    ports = serial_transport.list_serial_ports()
    assert select_identity('COM3', ports).serial_number == parent.serial_number
    assert ports[1].serial_number is None
    with pytest.raises(ValueError, match='unique serial'):
        select_identity('COM4', ports)


@pytest.mark.parametrize(('platform', 'expected'), [('win32', False), ('darwin', True)])
def test_native_open_applies_control_lines_before_every_open(monkeypatch, platform, expected):
    from bms_gui_backend import serial_transport
    from serial.serialutil import SerialBase

    opened = []

    class FakeSerial(SerialBase):
        def open(self):
            opened.append((self.port, self.dtr, self.rts, self.baudrate, self.timeout, self.write_timeout))
            self.is_open = True

        def close(self):
            self.is_open = False

    monkeypatch.setattr(serial_transport.sys, 'platform', platform)
    monkeypatch.setattr(serial_transport.serial, 'Serial', FakeSerial)
    for port_name in ('COM3', 'COM9'):
        device = serial_transport._open_native(port_name, 115200)
        assert device.is_open
        device.close()
    assert opened == [(name, expected, expected, 115200, .2, .5) for name in ('COM3', 'COM9')]
