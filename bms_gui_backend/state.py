from __future__ import annotations

from collections import deque
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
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
    raw_log: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=100))
    rtc_errors: dict[str, dict[str, str]] = field(default_factory=dict)
    measurement_revision: int = 0
    settings_fault_latched: bool | None = None

    def add_raw_line(self, direction: str, line: str, level: str = "text") -> None:
        at = utc_now_iso()
        sequence = self.raw_log[-1]["seq"] + 1 if self.raw_log else 1
        self.raw_log.append({"seq": sequence, "at": at, "direction": direction, "line": line, "level": level})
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

        if parsed.key == "PRMS" and (parsed.level != "ok" or not self.profile.protection_profile
                                     or ("ramp" in parsed.value) != self.profile.soc_ramp
                                     or parsed.value["profile"] != self.profile.protection_profile):
            self.forget("PRMS")
            return False
        aliases = {"PC10": "PCFG", "CA10": "CAPA"}
        if parsed.key in aliases:
            if not self.profile.precise_capacity:
                return False
            if parsed.level != "ok":
                self.forget(parsed.key, aliases[parsed.key], "CAPA")
                return False
        if self.profile.precise_capacity and parsed.key in {"PCFG", "CAPA"}:
            return False
        if parsed.key in {"OPER", "C2DG", "C2FL"}:
            if not self.profile.supports_command("GET+" + parsed.key):
                return False
            if parsed.level != "ok":
                self.forget(parsed.key)
                return False
        if parsed.key == "SOUR" and (parsed.level != "ok" or not self.profile.matches_source(parsed.value)):
            if self.profile.legacy_counting or self.profile.operation_supported or self.profile.current_source == "cumulative_nodes":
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
        if parsed.key in aliases:
            alias = aliases[parsed.key]
            self.telemetry[alias] = parsed.value
            self.updated_at[alias] = self.updated_at[parsed.key]
        if parsed.key in {"PCFG", "PC10"}:
            self.telemetry["CAPA"] = parsed.value["pack"]
            self.updated_at["CAPA"] = self.updated_at["PCFG"]
        if parsed.key == "BCLR" and parsed.value == 1:
            at = self.updated_at[parsed.key]
            self.telemetry["BCAP"] = {"active": False, "captured_count": 0, "event": "clear", "event_at": at, "status_at": at}
            self.updated_at["BCAP"] = at
        return True

    def invalidate_current(self, setting=None):
        self.measurement_revision += 1
        keys = ('ISHN','CFRESH','IINS','IFRESH','IPCK','WPCK','ICLK','SVAL','SOUR','PSOC','RCAP','OPER','C2DG') + (('PCFG','CAPA','PC10','CA10') if setting in {'PCFG','PC10'} else ('SDIR',) if setting == 'SDIR' else ())
        self.forget(*keys)

    def forget(self, *keys):
        for key in keys:
            self.telemetry.pop(key, None)
            self.updated_at.pop(key, None)

    def fresh_until(self, key, seconds=6):
        if key not in self.updated_at or not self.connection.connected or not self.connection.verified or self.connection.disconnecting:
            return None
        now = datetime.now(timezone.utc)
        at = datetime.fromisoformat(self.updated_at[key])
        until = at + timedelta(seconds=seconds)
        start = self.connection.last_connected_at
        return until.isoformat() if at <= now < until and (not start or at >= datetime.fromisoformat(start)) else None

    def protection_save_until(self):
        schema = self.profile.protection_profile
        if not schema:
            return None
        deadlines = [self.fresh_until("PRMS", 60)]
        if self.profile.operation_supported:
            operation = self.operation_status()
            if operation["permission"] != 0 or operation["recovery_pending"] is True:
                return None
            deadlines.append(operation["valid_until"])
        else:
            source = self.telemetry.get("SOUR")
            if schema != "v1" or not source or source["commissioned"]:
                return None
            deadlines.append(self.fresh_until("SOUR"))
        for key in ("CCLA", "DCLA"):
            if type(self.telemetry.get(key)) is not int or self.telemetry[key] != 0:
                return None
            deadlines.append(self.fresh_until(key))
        return min(deadlines) if all(deadlines) else None

    def operation_status(self):
        oper_until = self.fresh_until('OPER') if self.profile.operation_supported else None
        diag_until = self.fresh_until('C2DG') if self.profile.can2_diagnostics_supported else None
        source_until = self.fresh_until('SOUR') if self.profile.operation_supported else None
        source = self.telemetry.get('SOUR') if source_until else None
        diag = self.telemetry.get('C2DG') if diag_until else None
        permission = self.telemetry.get('OPER') if oper_until else None
        # Polls can straddle a permission change. Conflicting reports are inconclusive.
        if (self.profile.can2_auto_recover and (not source or not self.profile.matches_source(source))
                or permission == 1 and (not source or source['settings_fault'] is not False)
                or source and permission is not None and (bool(permission) != source['commissioned']
                    or self.profile.operate_hold_reason and bool(permission) != (source['ohold'] == 'none'))):
            permission = None
        recovery_pending = None
        if self.profile.can2_auto_recover and permission is not None:
            recovery_pending = source['orecovery'] == 'pending'
        ready = (permission == 0 and not recovery_pending and source and not source['commissioned'] and source['settings_fault'] is False
                 and source['cfresh'] and source['vfresh'] and source['can2'])
        deadlines = [oper_until, source_until]
        if self.profile.operate_readiness:
            ready = ready and source.get("oready") is True
        elif self.profile.current_source == "legacy_raw_host":
            # Earlier V1 operating firmware only qualifies this installed geometry.
            geometry = self.telemetry.get("PCFG")
            geometry_until = self.fresh_until("PCFG")
            ready = ready and geometry_until and geometry == {
                "cell": 314, "series": 16, "parallel": 6, "pack": 1884, "known": True,
            }
            deadlines.append(geometry_until)
        if self.profile.can2_diagnostics_supported:
            ready = ready and diag and diag['init'] and diag['batch'] and diag['zero']
            deadlines.append(diag_until)
        valid_until = oper_until if permission is not None else None
        if valid_until and (self.profile.can2_auto_recover or permission == 1):
            valid_until = min(valid_until, source_until)
        return {'permission': permission, 'recovery_pending': recovery_pending, 'valid_until': valid_until,
                'enable_until': min(deadlines) if ready else None,
                'can2': diag, 'can2_valid_until': diag_until}

    def note_tx(self, command: str) -> None:
        self.add_raw_line("tx", command, "command")

    def snapshot(self) -> dict[str, Any]:
        cells = self._cell_snapshot()
        return deepcopy({
            "profile": {
                "name": self.profile.name,
                "baudrate": self.profile.baudrate,
                "cell_count": self.profile.cell_count,
                "features": self.profile.features(),
                "commands": [command for command in (*self.profile.allowed_commands, "GET+RTCT", "GET+RTCS", "GET+SOUR", "GET+SDIR", "GET+PCFG", "GET+PC10", "GET+CA10", "GET+OPER", "GET+C2DG", "GET+C2FL", "GET+PRMS") if self.profile.supports_command(command)],
            },
            "connection": self.connection.__dict__,
            "telemetry": self.telemetry,
            "updated_at": self.updated_at,
            "derived": {
                "cells": cells,
                "operation": self.operation_status(),
                "protection_save_until": self.protection_save_until(),
                "integration": integration_snapshot(self),
                "cell_min": self._cell_extreme(cells, min),
                "cell_max": self._cell_extreme(cells, max),
                "b_node": self._b_node_snapshot(),
                "shunts": self._shunt_snapshot(),
                "rtc": self._rtc_snapshot(),
            },
            "raw_log": list(self.raw_log),
        })

    def complete_pack_voltage(self, cells):
        # VPCK can arrive before a new VCEL/VFRESH block, including partial sums
        # from older firmware. Match the controller's rounded, whole-pack mV sum.
        value = self.telemetry.get("VPCK")
        if (type(value) not in (float, int) or not 0 < value <= 5 * self.profile.cell_count
                or len(cells) != self.profile.cell_count or any(cell["stale"] for cell in cells)):
            return False
        centivolts = (sum(cell["millivolts"] for cell in cells) + 5) // 10
        return round(value * 100) == centivolts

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
