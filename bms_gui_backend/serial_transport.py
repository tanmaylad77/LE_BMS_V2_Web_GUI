from __future__ import annotations

import asyncio
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import serial
import serial.tools.list_ports

from .discovery import CENTRAL_USB_IDS
from .profiles import CENTRAL_V2_PROFILE

LineCallback = Callable[[str], Awaitable[None]]
StatusCallback = Callable[[bool, str | None], Awaitable[None]]
MAX_LINE_BYTES = 8192
READ_CHUNK_BYTES = 1024
RX_SILENCE_SECONDS = 12.0
RETRY_MAX_SECONDS = 30.0


async def _retain_native(pending: asyncio.Task) -> bool:
    """Finish native I/O despite repeated cancellation; caller consumes result."""
    cancelled = False
    while not pending.done():
        try:
            await asyncio.shield(pending)
        except asyncio.CancelledError:
            cancelled = True
        except Exception:
            break
    return cancelled


@dataclass(frozen=True)
class SerialPortInfo:
    device: str
    description: str
    hwid: str
    vid: int | None = None
    pid: int | None = None
    serial_number: str | None = None
    location: str | None = None


def list_serial_ports() -> list[SerialPortInfo]:
    ports = []
    for port in serial.tools.list_ports.comports():
        serial_number = port.serial_number
        if (sys.platform == 'win32' and (port.vid, port.pid) in CENTRAL_USB_IDS
                and serial_number and '&' in serial_number):
            # A composite interface may fall back to a Windows-generated instance ID.
            # It identifies a USB location and cannot be pinned as a physical device.
            serial_number = None
        ports.append(SerialPortInfo(port.device, port.description, port.hwid, port.vid,
                                    port.pid, serial_number, port.location))
    return ports


def _open_native(port: str, baudrate: int) -> serial.Serial:
    device = serial.Serial(port=None, baudrate=baudrate, timeout=0.2, write_timeout=0.5)
    if sys.platform == 'win32':
        # Configure the closed object: setting these after open would assert the
        # default modem lines first. Central needs neither line for flow control.
        device.dtr = False
        device.rts = False
    device.port = port
    device.open()
    return device


def _drain_output(device):
    # pySerial's Windows flush loops on out_waiting with no deadline even
    # when the underlying write itself has a timeout.
    if sys.platform == 'win32' and isinstance(device, serial.SerialBase):
        deadline = time.monotonic() + device.write_timeout
        while device.out_waiting:
            if time.monotonic() >= deadline:
                raise TimeoutError("Serial output queue did not drain.")
            time.sleep(.02)
    else:
        device.flush()


class SerialTransport:
    def __init__(
        self,
        on_line: LineCallback,
        on_status: StatusCallback,
        baudrate: int = CENTRAL_V2_PROFILE.baudrate,
    ) -> None:
        self.on_line = on_line
        self.on_status = on_status
        self.on_rx: Callable[[bytes], None] | None = None
        self.on_rx_end: Callable[[], None] | None = None
        self.watch_rx = False  # Enabled only for a previously verified USB identity.
        self.verification_timed_out = False
        self.last_rx_at: float | None = None
        self._recovering = False
        self.baudrate = baudrate
        self.resolve_port: Callable[[], str] | None = None
        self.port: str | None = None
        self._serial: serial.Serial | None = None
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._write_lock = asyncio.Lock()
        self._receive_buffer = bytearray()
        self._discard_until_newline = False

    @property
    def connected(self) -> bool:
        return self._serial is not None and self._serial.is_open

    async def connect(self, port: str) -> None:
        await self.disconnect()
        self.port = port
        self._stop_event = asyncio.Event()
        self._task = asyncio.create_task(self._reader_loop())

    async def disconnect(self) -> None:
        self._stop_event.set()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        await self._close_serial()
        await self.on_status(False, None)

    def stop_reconnecting(self) -> None:
        """Stop the read/reopen loop without closing a port owned by an OS write."""
        self._stop_event.set()

    async def write(self, data: bytes, *, before_handoff: Callable[[], None] | None = None) -> None:
        async with self._write_lock:
            if self._recovering or self._stop_event.is_set() or not self.connected or self._serial is None:
                raise RuntimeError("Serial port is not connected.")
            serial_obj = self._serial
            if before_handoff is not None:
                before_handoff()
            def handoff():
                written = serial_obj.write(data)
                if written != len(data):
                    raise RuntimeError("Partial serial write; command outcome unknown.")
                _drain_output(serial_obj)
            pending = asyncio.create_task(asyncio.to_thread(handoff))
            # Repeated cancellation (deadline, then service shutdown) must not
            # cancel the retained task or release ownership of its OS I/O.
            cancelled = await _retain_native(pending)
            if cancelled:
                if not pending.cancelled():
                    pending.exception()  # Consume any handoff error; outcome is unknown.
                raise asyncio.CancelledError
            pending.result()

    async def _reader_loop(self) -> None:
        clock = asyncio.get_running_loop().time
        retry_delay = 1.0
        opened_at = clock()
        while not self._stop_event.is_set():
            try:
                if self._serial is None or not self._serial.is_open:
                    await self._open_serial()
                    if self._stop_event.is_set():
                        await self._close_serial()
                        break
                    opened_at = clock()
                    self.last_rx_at = None
                    self.verification_timed_out = self._recovering = False
                    await self.on_status(True, None)

                rx = self.on_rx  # This physical read belongs to its starting generation.
                chunk = await asyncio.to_thread(self._serial.read, READ_CHUNK_BYTES)
                now = clock()
                if self.watch_rx and self.verification_timed_out and now - opened_at >= RX_SILENCE_SECONDS:
                    raise TimeoutError("Selected controller identity handshake timed out; reopening USB.")
                if not chunk:
                    silence = now - (self.last_rx_at if self.last_rx_at is not None else opened_at)
                    if self.watch_rx and silence >= RX_SILENCE_SECONDS:
                        raise TimeoutError(f"No serial RX for {silence:.1f}s; reopening selected USB.")
                    continue
                self.last_rx_at = now
                if now - opened_at >= RX_SILENCE_SECONDS and not self.verification_timed_out:
                    retry_delay = 1.0
                await self._receive(chunk, rx)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._recovering = True
                if self.on_rx_end:
                    self.on_rx_end()
                # Invalidate queued commands and old observations before waiting
                # for the native writer to release its handle.
                await self.on_status(False, str(exc))
                await self._close_serial()
                await asyncio.sleep(retry_delay)
                retry_delay = min(RETRY_MAX_SECONDS, retry_delay * 2)

    async def _receive(self, chunk: bytes, rx: Callable[[bytes], None] | None):
        if rx is None:
            for line in self._feed_read_data(chunk):
                await self.on_line(line)
            return
        # Interleave exact RX slices with parser callbacks: BOOT in the middle
        # of a native read must revoke the mirror before any following bytes.
        start = 0
        while start < len(chunk):
            lf = chunk.find(b"\n", start)
            end = lf + 1 if lf >= 0 else len(chunk)
            raw = chunk[start:end]
            if self.on_rx is rx:
                rx(raw)
            for line in self._feed_read_data(raw):
                await self.on_line(line)
            start = end

    def _feed_read_data(self, chunk: bytes) -> list[str]:
        """Timeouts delimit reads, never protocol lines. Resync oversized lines at LF."""
        lines = []
        parts = chunk.split(b"\n")
        for index, part in enumerate(parts):
            complete = index < len(parts) - 1
            if self._discard_until_newline:
                if complete:
                    self._discard_until_newline = False
                continue
            if len(self._receive_buffer) + len(part) > MAX_LINE_BYTES:
                self._receive_buffer.clear()
                self._discard_until_newline = not complete
                lines.append(f"WARN Serial line exceeded {MAX_LINE_BYTES} bytes; discarded.")
                continue
            self._receive_buffer.extend(part)
            if complete:
                decoded = self._receive_buffer.decode("utf-8", errors="replace").strip()
                self._receive_buffer.clear()
                if decoded:
                    lines.append(decoded)
        return lines

    def _reset_receive_buffer(self) -> None:
        self._receive_buffer.clear()
        self._discard_until_newline = False

    async def _open_serial(self) -> None:
        self._reset_receive_buffer()
        if not self.port and self.resolve_port is None:
            raise RuntimeError("No serial port selected.")
        async with self._write_lock:
            if self.resolve_port is not None:
                self.port = await asyncio.to_thread(self.resolve_port)
            if self._stop_event.is_set():
                return
            pending = asyncio.create_task(asyncio.to_thread(_open_native, self.port, self.baudrate))
            cancelled = await _retain_native(pending)
            # Retain the resulting handle for disconnect cleanup before re-raising.
            # A cancelled to_thread await must never lose an opened native handle.
            try:
                self._serial = pending.result()
            except Exception:
                if cancelled:
                    raise asyncio.CancelledError
                raise
            if cancelled:
                raise asyncio.CancelledError
            if self.resolve_port is not None and await asyncio.to_thread(self.resolve_port) != self.port:
                raise RuntimeError("USB identity changed during native open; controller verification blocked.")

    async def _close_serial(self) -> None:
        async with self._write_lock:
            self._reset_receive_buffer()
            serial_obj = self._serial
            if serial_obj and serial_obj.is_open:
                pending = asyncio.create_task(asyncio.to_thread(serial_obj.close))
                cancelled = await _retain_native(pending)
                pending.result()
                self._serial = None
                if cancelled:
                    raise asyncio.CancelledError
            else:
                self._serial = None
