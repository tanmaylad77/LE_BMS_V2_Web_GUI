from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from .profiles import CENTRAL_V2_PROFILE, FirmwareProfile
from .integration import integration_snapshot
from .telemetry_parser import ParsedLine


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class CellReading:
    index: int
    millivolts: int | None = None
    stale: bool = True
    missing: bool = True
    zero: bool = False


@dataclass
class ConnectionState:
    connected: bool = False
    verified: bool = False
    verification: str = "unverified"
    controller_uid: str | None = None
    firmware: str | None = None
    disconnecting: bool = False
    port: str | None = None
    baudrate: int = 115200
    error: str | None = None
    last_connected_at: str | None = None
    last_line_at: str | None = None


@dataclass
class BmsState:
    profile: FirmwareProfile = CENTRAL_V2_PROFILE
    connection: ConnectionState = field(default_factory=ConnectionState)
    telemetry: dict[str, Any] = field(default_factory=dict)
    updated_at: dict[str, str] = field(default_factory=dict)
    raw_log: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=250))
    rtc_errors: dict[str, dict[str, str]] = field(default_factory=dict)
    measurement_revision: int = 0
    settings_fault_latched: bool | None = None

    def add_raw_line(self, direction: str, line: str, level: str = "text") -> None:
        at = utc_now_iso()
        self.raw_log.append({"at": at, "direction": direction, "line": line, "level": level})
        if direction == "rx":
            self.connection.last_line_at = at

    def apply(self, parsed: ParsedLine) -> bool:
        if parsed.raw:
            self.add_raw_line("rx", parsed.raw, parsed.level)

        if parsed.key in {"RTCT", "RTCS"}:
            if parsed.level in {"error", "warning"}:
                self.rtc_errors[parsed.key] = {"error": str(parsed.value) if parsed.level == "error" else f"Malformed {parsed.key} response.", "error_at": utc_now_iso()}
                return False
            if parsed.level == "ok":
                self.rtc_errors.pop(parsed.key, None)

        if parsed.key == "BCAP" and parsed.level in {"ok", "error"}:
            at = utc_now_iso()
            previous = self.telemetry.get("BCAP", {})
            # A new serial connection must not inherit active/count fields from an old one.
            if self.connection.last_connected_at and self.updated_at.get("BCAP", "") < self.connection.last_connected_at:
                previous = {}
            capture = dict(previous) if isinstance(previous, dict) else {}
            if parsed.level == "error":
                capture.update(error=str(parsed.value), error_at=at)
            elif isinstance(parsed.value, dict):
                capture.update({key: value for key, value in parsed.value.items() if value is not None})
                if "active" in parsed.value or "event" in parsed.value:
                    capture["status_at"] = at
                if "event" in parsed.value or "last_dropped_address" in parsed.value:
                    capture["event_at"] = at
                if parsed.value.get("event") == "start":
                    capture.update(active=True, captured_count=0, error=None, error_at=None)
                    capture.pop("last_dropped_address", None)
                elif parsed.value.get("event") == "stop":
                    capture["active"] = False
            self.telemetry["BCAP"] = capture
            self.updated_at["BCAP"] = at
            return True

        if parsed.key == "SOUR" and (parsed.level != "ok" or not self.profile.matches_source(parsed.value)):
            if self.profile.legacy_counting:
                # An unusable source report cannot continue to certify an anchored estimate.
                self.telemetry.pop("SOUR", None)
                self.updated_at.pop("SOUR", None)
            return False
        if parsed.level != "ok" or not parsed.key:
            return False

        if parsed.key in {"TEMP", "TCHT", "TCLT", "TCHN", "TCLN"} and self.profile.temperature_source == "external":
            return False
        if parsed.key in {"BCAP", "BORD", "BDBG", "BCLR"} and not self.profile.capture_supported:
            return False
        if parsed.key in {"RTCT", "RTCS"} and not self.profile.rtc_supported:
            return False
        if parsed.key == "SOUR" and parsed.value.get("settings_fault") is not None:
            self.settings_fault_latched = parsed.value["settings_fault"]
        self.telemetry[parsed.key] = parsed.value
        self.updated_at[parsed.key] = utc_now_iso()
        if parsed.key == "PCFG":
            self.telemetry["CAPA"] = parsed.value["pack"]
            self.updated_at["CAPA"] = self.updated_at["PCFG"]
        if parsed.key == "BCLR" and parsed.value == 1:
            at = self.updated_at[parsed.key]
            self.telemetry["BCAP"] = {"active": False, "captured_count": 0, "event": "clear", "event_at": at, "status_at": at}
            self.updated_at["BCAP"] = at
        return True

    def invalidate_current(self, setting=None):
        self.measurement_revision += 1
        keys = ('ISHN','CFRESH','IINS','IFRESH','IPCK','WPCK','ICLK','SVAL','SOUR','PSOC','RCAP') + (('PCFG','CAPA') if setting == 'PCFG' else ('SDIR',) if setting == 'SDIR' else ())
        for key in keys:
            self.telemetry.pop(key, None)
            self.updated_at.pop(key, None)

    def note_tx(self, command: str) -> None:
        self.add_raw_line("tx", command, "command")

    def snapshot(self) -> dict[str, Any]:
        cells = self._cell_snapshot()
        return {
            "profile": {
                "name": self.profile.name,
                "baudrate": self.profile.baudrate,
                "cell_count": self.profile.cell_count,
                "features": self.profile.features(),
                "commands": [command for command in (*self.profile.allowed_commands, "GET+RTCT", "GET+RTCS", "GET+SOUR", "GET+SDIR", "GET+PCFG") if self.profile.supports_command(command)],
            },
            "connection": self.connection.__dict__,
            "telemetry": self.telemetry,
            "updated_at": self.updated_at,
            "derived": {
                "cells": cells,
                "integration": integration_snapshot(self),
                "cell_min": self._cell_extreme(cells, min),
                "cell_max": self._cell_extreme(cells, max),
                "b_node": self._b_node_snapshot(),
                "shunts": self._shunt_snapshot(),
                "rtc": self._rtc_snapshot(),
            },
            "raw_log": list(self.raw_log),
        }

    def _cell_snapshot(self) -> list[dict[str, Any]]:
        values = self.telemetry.get("VCEL")
        if not isinstance(values, list):
            values = []

        result = []
        freshness = self.telemetry.get("VFRESH")
        for idx in range(self.profile.cell_count):
            value = values[idx] if idx < len(values) else None
            valid = type(value) is int and 500 <= value <= 5000
            missing = value is None
            zero = value == 0
            stale = not valid
            if "VFRESH" in self.telemetry:
                stale = stale or not isinstance(freshness, list) or idx >= len(freshness) or freshness[idx] is not True
            result.append(
                CellReading(
                    index=idx + 1,
                    millivolts=value if isinstance(value, int) else None,
                    stale=stale,
                    missing=missing,
                    zero=zero,
                ).__dict__
            )
        return result

    @staticmethod
    def _cell_extreme(cells: list[dict[str, Any]], chooser) -> dict[str, Any] | None:
        valid = [cell for cell in cells if not cell["stale"] and isinstance(cell["millivolts"], int) and cell["millivolts"] > 0]
        if not valid:
            return None
        return chooser(valid, key=lambda cell: cell["millivolts"])

    def _b_node_snapshot(self) -> dict[str, Any]:
        capture = self.telemetry.get("BCAP")
        order = self.telemetry.get("BORD")
        debug = self.telemetry.get("BDBG")
        return {
            "capture": capture if isinstance(capture, dict) else {},
            "order": order if isinstance(order, list) else [],
            "debug": debug if isinstance(debug, dict) else {},
        }

    def _shunt_snapshot(self) -> list[dict[str, Any]]:
        def channel(key, index):
            values = self.telemetry.get(key)
            return values[index] if isinstance(values, list) and index < len(values) else None

        if self.profile.current_source == "legacy_raw_host":
            return [{"address": index, "raw_amps": channel("ISHN", index), "raw_fresh": channel("CFRESH", index) is True}
                    for index in range(self.profile.shunt_count)]
        return [
            {
                "address": index,
                "cumulative_amps": channel("ISHN", index),
                "cumulative_fresh": channel("CFRESH", index) is True,
                "instant_amps": channel("IINS", index),
                "instant_fresh": channel("IFRESH", index) is True,
            }
            for index in range(self.profile.shunt_count)
        ]

    def _rtc_snapshot(self) -> dict[str, str]:
        errors = [error for error in self.rtc_errors.values()
                  if not self.connection.last_connected_at or error["error_at"] >= self.connection.last_connected_at]
        return max(errors, key=lambda error: error["error_at"]) if errors else {}
