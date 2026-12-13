"""Optional local fan-out of verified Central RX. No upstream write interface."""
from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass
import os
from pathlib import Path
import re
import threading

import serial

from .serial_transport import list_serial_ports

LIMIT = 64 * 1024
MAX_READERS = 8
NAME = "LE_BMS_COM"


@dataclass(frozen=True)
class MirrorConfig:
    tcp_port: int | None = None
    pty: bool = False
    writer: str | None = None
    reader: str | None = None

    def validate(self, platform=os.name):
        if self.tcp_port is not None and (type(self.tcp_port) is not int or not 1 <= self.tcp_port <= 65535):
            raise ValueError("Use a loopback TCP port from 1 to 65535.")
        if type(self.pty) is not bool or self.pty and platform != "posix":
            raise ValueError("PTY output requires POSIX.")
        if self.writer is not None or self.reader is not None:
            if (platform != "nt" or not all(isinstance(p, str) and re.fullmatch(r"COM[1-9][0-9]{0,3}", p)
                                            for p in (self.writer, self.reader)) or self.writer == self.reader):
                raise ValueError("Supply two distinct Windows COM numbers for a com0com pair.")
        return self


class _Reader(asyncio.Protocol):
    def __init__(self, mirror):
        self.mirror = mirror

    def connection_made(self, transport):
        self.transport = transport
        if not self.mirror.active or len(self.mirror.readers) >= MAX_READERS:
            transport.abort()
            return
        self.mirror.readers.add(self)

    def data_received(self, data):
        self.close()  # No client input or command protocol.

    def connection_lost(self, exc):
        self.mirror.readers.discard(self)

    def close(self):
        self.mirror.readers.discard(self)
        self.transport.abort()

    def offer(self, data):
        try:
            if self.transport.get_write_buffer_size() + len(data) > LIMIT:
                self.mirror.overruns += 1
                self.close()
                return
            self.transport.write(data)
        except (OSError, RuntimeError):
            self.close()


def _pair_target(writer, reader, upstream):
    import win32file
    if upstream and upstream.upper().removeprefix('\\\\.\\') in (writer, reader):
        raise ValueError("Mirror port conflicts with Central.")
    ports = list_serial_ports()
    ends = []
    for name in (writer, reader):
        matches = [port for port in ports if port.device.upper() == name]
        if len(matches) != 1 or matches[0].vid is not None or matches[0].pid is not None:
            raise ValueError("Mirror requires two enumerated virtual COM ports.")
        # com0com uses CNCA<n>/CNCB<n> instance IDs. Windows may prefix the
        # instance component with a PnP parent identifier.
        part = re.fullmatch(r'COM0COM\\PORT\\(?:[0-9A-F&]+&)?CNC([AB])(\d+)', matches[0].hwid.upper())
        if not part:
            raise ValueError("Mirror endpoint is not an identified com0com port.")
        side, number = part.groups()
        target = '\\Device\\com0com' + ('1' if side == 'A' else '2') + number
        if win32file.QueryDosDevice(name).split('\0')[0].lower() != target.lower():
            raise ValueError("COM mapping differs from the virtual device identity.")
        ends.append((side, number, target))
    if ends[0][0] == ends[1][0] or ends[0][1] != ends[1][1]:
        raise ValueError("Mirror ports are not opposite ends of one pair.")
    # Open the verified NT device, not a COM alias that could be reassigned.
    return r'\\.\GLOBALROOT' + ends[0][2]


def _open_pair(config, upstream):
    target = _pair_target(config.writer, config.reader, upstream)
    return serial.Serial(target, 115200, timeout=0, write_timeout=0.1)


class _WindowsOutput:
    """One worker exclusively owns its virtual handle across all generations."""
    def __init__(self, config):
        self.config = config
        self.changed = threading.Condition()
        self.pending = deque()
        self.size = 0
        self.generation = 0
        self.upstream = None
        self.ready = False
        self.peer = False
        self.stopping = False
        self.error = None
        self.dropped = 0
        self.thread = threading.Thread(target=self.run, name="Central RX mirror", daemon=True)
        self.thread.start()

    def reset(self, upstream, *, stop=False):
        with self.changed:
            self.generation += 1
            self.upstream = upstream
            self.pending.clear()
            self.size = 0
            self.ready = self.peer = False
            self.stopping = stop
            self.changed.notify()

    def offer(self, data):
        with self.changed:
            if not self.ready or not self.peer:
                self.dropped += len(data)
                return
            if self.size + len(data) > LIMIT:
                self.fail("Virtual COM overrun. Reconnect Central to restart the mirror.")
                self.dropped += len(data)
                return
            self.pending.append(data)
            self.size += len(data)
            self.changed.notify()

    def fail(self, message):
        # Called with changed held. End this output generation; never splice a
        # suffix onto a truncated frame. TCP and Central remain independent.
        self.generation += 1
        self.upstream = None
        self.ready = self.peer = False
        self.error = message
        self.dropped += self.size
        self.pending.clear()
        self.size = 0
        self.changed.notify()

    def run(self):
        previous = 0
        while True:
            with self.changed:
                self.changed.wait_for(lambda: self.stopping or (self.upstream and self.generation != previous))
                if self.stopping:
                    return
                previous, upstream = self.generation, self.upstream
            try:
                with _open_pair(self.config, upstream) as port:
                    with self.changed:
                        if self.generation != previous:
                            continue
                        self.ready, self.error = True, None
                    try:
                        while True:
                            with self.changed:
                                self.changed.wait_for(lambda: self.generation != previous or self.pending, .05)
                                if self.generation != previous:
                                    break
                            # Discard consumer TX in bounded work, even when RX is quiet.
                            if port.in_waiting:
                                port.read(4096)
                            peer = port.dsr
                            with self.changed:
                                if self.generation != previous:
                                    break
                                self.peer = peer
                                if not peer:
                                    self.dropped += self.size
                                    self.pending.clear()
                                    self.size = 0
                                    continue
                                if not self.pending:
                                    continue
                                data = self.pending.popleft()
                                self.size -= len(data)
                            if port.write(data) != len(data):
                                raise OSError("Incomplete virtual COM write.")
                    finally:
                        port.reset_output_buffer()
            except Exception as exc:
                # Isolate native driver errors, including pywin32 API failures.
                with self.changed:
                    if self.generation == previous:
                        self.fail(str(exc))


class RxMirror:
    def __init__(self, directory: Path):
        self.link = directory / NAME
        self.config = MirrorConfig()
        self.server = self.windows = self.master = self.poll = self.target = None
        self.readers = set()
        self.active = False
        self.overruns = self.pty_dropped = 0
        self.error = self.tcp_error = None
        self.pty_retry_at = 0

    async def start(self, config):
        self.config = config.validate()
        if config.tcp_port:
            try:
                self.server = await asyncio.get_running_loop().create_server(
                    lambda: _Reader(self), "127.0.0.1", config.tcp_port, backlog=MAX_READERS)
            except OSError as exc:
                self.tcp_error = str(exc)
        if config.writer:
            self.windows = _WindowsOutput(config)

    def activate(self, upstream):
        self.reset()
        self.active = True
        if self.config.pty:
            self.open_pty()
        if self.windows:
            self.windows.reset(upstream)

    def open_pty(self):
        import select
        import termios
        import tty
        try:
            self.master, slave = os.openpty()
            try:
                tty.setraw(slave)
                os.fchmod(slave, 0o600)
                target = os.ttyname(slave)
                # Private service directory and singleton lock. Recover our
                # previous PTY symlink after a crash, never replace files.
                if self.link.is_symlink() and re.fullmatch(r'/dev/(?:pts/\d+|ttys[\da-zA-Z]+)', os.readlink(self.link)):
                    self.link.unlink()
                self.link.symlink_to(target)
                self.target = target
            finally:
                os.close(slave)
            os.set_blocking(self.master, False)
            self.poll = select.poll()
            self.poll.register(self.master, select.POLLOUT | select.POLLIN)
            self.error = None
        except (ValueError, OSError, termios.error) as exc:
            self.error = str(exc)
            self.close_pty()

    def close_pty(self):
        try:
            if self.target and self.link.is_symlink() and os.readlink(self.link) == self.target:
                self.link.unlink()
        except OSError as exc:
            self.error = str(exc)
        if self.master is not None:
            os.close(self.master)
        self.target = self.master = self.poll = None

    def reset(self):
        self.active = False
        self.pty_retry_at = 0
        for reader in tuple(self.readers):
            reader.close()
        self.close_pty()
        if self.windows:
            self.windows.reset(None)

    def publish(self, data):
        if not self.active:
            return
        for reader in tuple(self.readers):
            reader.offer(data)
        if self.pty_retry_at and asyncio.get_running_loop().time() >= self.pty_retry_at:
            self.pty_retry_at = 0
            self.open_pty()
        if self.master is not None:
            import select
            import termios
            import tty
            try:
                events = self.poll.poll(0)
                flags = events[0][1] if events else 0
                written = 0
                if not flags & (select.POLLHUP | select.POLLERR):
                    # macOS resets slave termios on first reopen after HUP.
                    # TCSANOW is immediate and does not flush consumer data.
                    if flags & select.POLLIN:
                        try:
                            os.read(self.master, 4096)  # discard consumer TX
                        except BlockingIOError:
                            pass
                    tty.setraw(self.master, termios.TCSANOW)
                    if flags & select.POLLOUT:
                        written = os.write(self.master, data)
                    if written != len(data):
                        raise BlockingIOError
            except BlockingIOError:
                # Signal a gap with a hangup instead of joining two partial lines.
                self.overruns += 1
                self.close_pty()
                self.pty_retry_at = asyncio.get_running_loop().time() + .25
            except (OSError, termios.error) as exc:
                self.error = str(exc)
                self.close_pty()
                written = 0
            self.pty_dropped += len(data) - written
        elif self.config.pty:
            self.pty_dropped += len(data)
        if self.windows:
            self.windows.offer(data)

    def status(self):
        return {"name": NAME, "verified_stream": self.active, "tcp_port": self.config.tcp_port if self.server else None,
                "tcp_readers": len(self.readers), "overruns": self.overruns, "tcp_error": self.tcp_error,
                "serial_reader": str(self.link) if self.target else self.config.reader if self.windows else None,
                "serial_ready": self.master is not None or bool(self.windows and self.windows.ready),
                "serial_error": self.windows.error if self.windows else self.error,
                "serial_dropped_bytes": self.windows.dropped if self.windows else self.pty_dropped}

    async def stop(self):
        self.reset()
        if self.server:
            self.server.close()
            await self.server.wait_closed()
            self.server = None
        if self.windows:
            self.windows.reset(None, stop=True)
            await asyncio.to_thread(self.windows.thread.join)
            self.windows = None
