"""Read-only USB enumeration and stable Central selection; paths are not identities."""
from __future__ import annotations
from dataclasses import asdict, dataclass
import json
import plistlib
from pathlib import Path
import subprocess
import sys

CENTRAL_USB_IDS = {(0x303A, 0x1001)}  # Native ESP32-S3 USB, still requires a Central handshake.
class InventoryError(RuntimeError):
    def __init__(self, message, serials):
        super().__init__(message)
        self.serials = serials


BENCH_NAMES = ('DPS150', 'Analog Discovery 3', 'MPLAB SNAP')

def validate_bench_config(value):
    if not isinstance(value, dict) or any(name not in BENCH_NAMES or not isinstance(serial, str) or not 1 <= len(serial) <= 128 or not serial.isascii() or any(ord(char) < 33 for char in serial) for name, serial in value.items()):
        raise ValueError('Bench configuration must map supported instrument names to USB serial strings.')
    return value



@dataclass(frozen=True)
class UsbIdentity:
    vid: int
    pid: int
    serial_number: str

    @classmethod
    def from_port(cls, port):
        serial = getattr(port, 'serial_number', None)
        vid, pid = getattr(port, 'vid', None), getattr(port, 'pid', None)
        if (vid, pid) not in CENTRAL_USB_IDS or not isinstance(serial, str) or not serial.strip() or set(serial.strip()) <= {'0', ':', '-'}:
            raise ValueError('Select a Central USB candidate with VID/PID and a unique serial number.')
        return cls(vid, pid, serial.strip())

    def resolve(self, ports):
        matches = [port for port in ports if (port.vid, port.pid, port.serial_number) == (self.vid, self.pid, self.serial_number)]
        if len(matches) != 1:
            raise RuntimeError('Selected Central USB device is missing.' if not matches else 'Selected Central USB identity is ambiguous; reconnect blocked.')
        return matches[0].device

    def encode(self):
        return json.dumps(asdict(self), sort_keys=True)

    @classmethod
    def decode(cls, value):
        data = json.loads(value)
        identity = cls(**data)
        if (identity.vid, identity.pid) not in CENTRAL_USB_IDS or not isinstance(identity.serial_number, str) or not identity.serial_number.strip():
            raise ValueError('Invalid saved Central USB identity.')
        return identity


def select_identity(path, ports, forbidden_serials=()):
    matches = [port for port in ports if port.device == path]
    if len(matches) != 1:
        raise ValueError('Selected serial path is missing or ambiguous. Scan devices again.')
    if matches[0].serial_number in forbidden_serials:
        raise ValueError("Known bench instrument cannot be selected as Central.")
    identity = UsbIdentity.from_port(matches[0])
    identity.resolve(ports)  # Duplicate identity must fail before any native open.
    return identity


def usb_serial_inventory():
    """No device handles/SDKs: USB metadata only. An enumeration error means unknown."""
    if sys.platform == 'darwin':
        result = subprocess.run(['/usr/sbin/ioreg', '-p', 'IOUSB', '-l', '-a'], capture_output=True, timeout=10, check=True)
        tree = plistlib.loads(result.stdout)
        serials = set()
        def walk(value):
            if isinstance(value, dict):
                serial = value.get('USB Serial Number')
                if isinstance(serial, str):
                    serials.add(serial.strip())
                for child in value.values():
                    walk(child)
            elif isinstance(value, list):
                for child in value:
                    walk(child)
        walk(tree)
        return serials
    if sys.platform.startswith('linux'):
        root = Path('/sys/bus/usb/devices')
        if not root.is_dir():
            raise RuntimeError('USB metadata unavailable.')
        serials, unreadable = set(), False
        for path in root.glob('*/serial'):
            try:
                serials.add(path.read_text().strip())
            except OSError:
                unreadable = True
        if unreadable:
            raise InventoryError('Some USB metadata could not be read; absence is unknown.', serials)
        return serials
    raise RuntimeError('USB enumeration is unavailable on this host.')


def bench_status(ports, inventory=usb_serial_inventory, expected=None):
    expected = validate_bench_config(expected or {})
    serials = {port.serial_number for port in ports if port.serial_number}
    error = None
    try:
        serials.update(inventory())
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        serials.update(getattr(exc, 'serials', set()))
        error = 'USB enumeration unavailable: ' + str(exc)
    return {'devices': [{'name': name, 'status': 'unconfigured' if name not in expected else 'detected' if expected[name] in serials else 'unknown' if error else 'missing'} for name in BENCH_NAMES], 'error': error}
