import asyncio
import os

import pytest
import serial

from bms_gui_backend.serial_transport import MAX_LINE_BYTES, SerialTransport
from bms_gui_backend.state import BmsState
from bms_gui_backend.telemetry_parser import parse_telemetry_line


def temperature_line(stride=24):
    return "OK+TEMP=" + ",".join(
        str(200 + node * 10 + sensor if sensor < 16 else 0)
        for node in range(16) for sensor in range(stride)
    )


@pytest.mark.parametrize("stride", [16, 24])
def test_complete_layouts_keep_all_16_nodes(stride):
    state = BmsState()
    assert state.apply(parse_telemetry_line(temperature_line(stride)))
    temps = state.snapshot()["telemetry"]["TEMP"]
    assert len(temps) == 16 * stride
    for node in range(16):
        for sensor in range(16):
            assert temps[node * stride + sensor] == (200 + node * 10 + sensor) / 10


@pytest.mark.parametrize("payload", [
    "", ",".join(["201"] * 128), ",".join(["201"] * 192),
    ",".join(["201"] * 383), ",".join(["201"] * 385),
    ",".join(["201"] * 255 + ["bad"]), ",".join(["201"] * 255 + [""]),
])
def test_bad_messages_keep_last_snapshot_and_receipt_time(payload):
    state = BmsState()
    state.apply(parse_telemetry_line(temperature_line()))
    old_values, old_at = state.telemetry["TEMP"], state.updated_at["TEMP"]
    parsed = parse_telemetry_line("OK+TEMP=" + payload)
    assert parsed.level == "warning"
    assert not state.apply(parsed)
    assert state.telemetry["TEMP"] is old_values
    assert state.updated_at["TEMP"] == old_at
    assert state.raw_log[-1]["level"] == "warning"


def test_overlong_lines_are_bounded_and_resynchronize_at_newline():
    transport = SerialTransport(None, None)
    assert transport._feed_read_data(b"x" * MAX_LINE_BYTES) == []
    warnings = transport._feed_read_data(b"extra")
    assert len(warnings) == 1 and warnings[0].startswith("WARN")
    assert len(transport._receive_buffer) == 0
    assert transport._feed_read_data(b"OK+PSOC=100\nOK+PSOC=200\r\n") == ["OK+PSOC=200"]


@pytest.mark.skipif(not hasattr(os, "openpty"), reason="POSIX pseudo-terminal required")
def test_actual_pyserial_timeout_split_does_not_publish_prefix():
    async def check():
        master, slave = os.openpty()
        port = serial.Serial(os.ttyname(slave), 115200, timeout=0.2)
        state = BmsState()
        state.apply(parse_telemetry_line(temperature_line(16)))
        old_at = state.updated_at["TEMP"]
        lines, statuses = [], []
        received = asyncio.Event()

        async def on_line(line):
            lines.append(line)
            state.apply(parse_telemetry_line(line))
            received.set()

        async def on_status(connected, error):
            statuses.append((connected, error))

        transport = SerialTransport(on_line, on_status)
        transport._serial = port
        transport._task = asyncio.create_task(transport._reader_loop())
        values = temperature_line().removeprefix("OK+TEMP=").split(",")
        try:
            await asyncio.to_thread(os.write, master, ("OK+TEMP=" + ",".join(values[:128])).encode())
            await asyncio.sleep(0.35)
            assert lines == []
            assert state.updated_at["TEMP"] == old_at
            await asyncio.to_thread(os.write, master, ("," + ",".join(values[128:]) + "\r\n").encode())
            await asyncio.wait_for(received.wait(), 3)
            assert lines == [temperature_line()]
            assert len(state.telemetry["TEMP"]) == 384
            assert state.updated_at["TEMP"] != old_at
            assert statuses == []
        finally:
            await transport.disconnect()
            os.close(master)
            os.close(slave)
    asyncio.run(check())


@pytest.mark.skipif(not hasattr(os, "openpty"), reason="POSIX pseudo-terminal required")
def test_reconnect_discards_partial_line_on_real_virtual_ports():
    async def check():
        master1, slave1 = os.openpty()
        master2, slave2 = os.openpty()
        lines = []
        received = asyncio.Event()
        opened = asyncio.Event()

        async def on_line(line):
            lines.append(line)
            received.set()

        async def on_status(connected, error):
            if connected:
                opened.set()

        transport = SerialTransport(on_line, on_status)
        try:
            await transport.connect(os.ttyname(slave1))
            await asyncio.wait_for(opened.wait(), 3)
            await asyncio.to_thread(os.write, master1, b"OK+TEMP=201,201")
            await asyncio.sleep(0.35)
            assert lines == []
            assert transport._receive_buffer
            opened.clear()
            await transport.connect(os.ttyname(slave2))
            await asyncio.wait_for(opened.wait(), 3)
            await asyncio.to_thread(os.write, master2, (temperature_line() + "\n").encode())
            await asyncio.wait_for(received.wait(), 3)
            assert lines == [temperature_line()]
            transport._feed_read_data(b"x" * (MAX_LINE_BYTES + 1))
            assert transport._discard_until_newline
            await transport.disconnect()
            assert not transport._discard_until_newline
            assert not transport._receive_buffer
        finally:
            await transport.disconnect()
            for fd in (master1, slave1, master2, slave2):
                os.close(fd)
    asyncio.run(check())
