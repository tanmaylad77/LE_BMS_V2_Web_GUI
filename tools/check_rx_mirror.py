"""Read-only smoke test of an already configured mirror. Never opens a USB port."""
import argparse
import os
from pathlib import Path
import select
import socket
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bms_gui_backend.rx_mirror import MirrorConfig, _pair_target
from server.security import Settings
import serial


def verify(read, seconds):
    end = time.monotonic() + seconds
    buf = b''
    received = 0
    lines = 0
    while time.monotonic() < end:
        try:
            chunk = read()
        except (TimeoutError, BlockingIOError):
            continue
        if chunk:
            received += len(chunk)
            complete = (buf + chunk).split(b'\n')
            buf = complete.pop()[-8192:]
            lines += sum(line.startswith(b'OK+') and b'=' in line for line in complete)
            if lines >= 2:
                print(f"Received {received} bytes and {lines} Central records.")
                return
    raise SystemExit("Timed out waiting for two complete Central records.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--tcp', type=int, nargs='?', const=8766, metavar='PORT')
    mode.add_argument('--pty', action='store_true')
    mode.add_argument('--com-pair', nargs=2, metavar=('WRITER','READER'))
    args = parser.parse_args()
    if args.tcp is not None:
        with socket.create_connection(('127.0.0.1', args.tcp), timeout=5) as conn:
            conn.settimeout(.5)
            def read():
                chunk = conn.recv(4096)
                if not chunk:
                    raise SystemExit("Mirror closed. Check Central verification and reconnect.")
                return chunk
            verify(read, 10)
    elif args.pty:
        if os.name != 'posix':
            parser.error('PTY requires POSIX.')
        path = Settings.from_env().data_dir / 'LE_BMS_COM'
        # The backend owns this symlink in its private state directory.
        import re
        target = os.readlink(path) if path.is_symlink() else ""
        if not re.fullmatch(r'/dev/(?:pts/\d+|ttys[\da-zA-Z]+)', target):
            parser.error('Verified PTY mirror unavailable.')
        fd = os.open(target, os.O_RDONLY | os.O_NOCTTY | os.O_NONBLOCK)
        try:
            verify(lambda: os.read(fd,4096) if select.select([fd],[],[],.5)[0] else b'', 10)
        finally:
            os.close(fd)
    else:
        writer, reader = (name.upper() for name in args.com_pair)
        MirrorConfig(writer=writer, reader=reader).validate()
        # Resolve the consumer side with the same virtual-only proof as the service.
        target = _pair_target(reader, writer, upstream=None)
        with serial.Serial(target, 115200, timeout=.3) as consumer:
            verify(lambda: consumer.read(4096), 10)


if __name__ == '__main__':
    main()
