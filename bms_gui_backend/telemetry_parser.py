from __future__ import annotations

from dataclasses import dataclass
import math
import re
from typing import Any
from .profiles import LEGACY_PACK_AH
from .protection import parse_snapshot
from .commands import RTC_MIN_EPOCH, RTC_MAX_EPOCH


@dataclass(frozen=True)
class ParsedLine:
    raw: str
    level: str
    key: str | None = None
    value: Any = None


def _parse_int(value: str) -> int | str:
    try:
        return int(value)
    except ValueError:
        return value


def _parse_float(value: str) -> float | str | None:
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except ValueError:
        return value


def _scaled_int(value: str, divisor: int) -> float | None:
    number = _parse_int(value)
    if type(number) is not int:
        return None
    try:
        scaled = number / divisor
        return scaled if math.isfinite(scaled) else None
    except OverflowError:
        return None


def _parse_csv(value: str, converter=_parse_int) -> list[Any]:
    if value == "":
        return []
    return [converter(part.strip()) for part in value.split(",")]


def _parse_boot(value: str) -> dict[str, int | str]:
    parts = value.split(",")
    boot: dict[str, int | str] = {"count": _parse_int(parts[0]) if parts else ""}
    for part in parts[1:]:
        if "=" not in part:
            continue
        name, raw_value = part.split("=", 1)
        boot[name.strip()] = _parse_int(raw_value.strip())
    return boot


def _parse_bcap(value: str) -> dict[str, Any]:
    if value in {"START", "STOP"}:
        return {"event": value.lower()}

    parts = _parse_csv(value)
    if len(parts) == 3:
        if not (type(parts[0]) is int and parts[0] in (0, 1) and
                all(type(item) is int and 0 <= item <= 16 for item in parts[1:])):
            return {"raw": value}
        return {"active": parts[0] == 1 if type(parts[0]) is int and parts[0] in (0, 1) else None,
                "captured_count": parts[1], "live_count": parts[2]}
    if len(parts) == 2:
        if not (type(parts[0]) is int and 0 <= parts[0] <= 16 and
                type(parts[1]) is int and 0 <= parts[1] <= 15):
            return {"raw": value}
        return {"captured_count": parts[0], "last_dropped_address": parts[1]}
    return {"raw": value}


def _parse_bord(value: str) -> list[int | None]:
    order: list[int | None] = []
    for part in value.split(","):
        part = part.strip()
        address = _parse_int(part)
        order.append(address if type(address) is int and 0 <= address <= 15 else None)
    return order


def _parse_bdbg(value: str) -> dict[str, Any]:
    debug: dict[str, Any] = {}
    for part in value.split(","):
        if "=" in part:
            name, raw_value = part.split("=", 1)
        elif ":" in part:
            name, raw_value = part.split(":", 1)
        else:
            continue

        name = name.strip()
        raw_value = raw_value.strip()
        if name == "live" or "|" in raw_value:
            debug[name] = [] if raw_value in {"", "-"} else [_parse_int(item) for item in raw_value.split("|")]
        else:
            debug[name] = _parse_int(raw_value)
    return debug


def _parse_rtcs(value: str) -> dict[str, Any] | None:
    fields = {}
    for part in value.split(","):
        key, separator, item = part.partition("=")
        if not separator or key in fields:
            return None
        fields[key] = item
    required = {"present", "valid", "lost", "reason", "saved", "age", "maxage", "restore"}
    if not required.issubset(fields):
        return None
    result = {}
    for key in ("present", "valid", "lost"):
        if fields[key] not in {"0", "1"}:
            return None
        result[key] = fields[key] == "1"
    for key in ("reason", "restore"):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", fields[key]):
            return None
        result[key] = fields[key]
    for key in ("saved", "age", "maxage"):
        item = fields[key]
        if not re.fullmatch(r"[0-9]{1,10}", item) and not (key == "age" and item == "-1"):
            return None
        number = int(item)
        if number > 4294967295 or (key == "maxage" and number == 0):
            return None
        result[key] = number
    return result


def parse_source_status(value: str) -> dict[str, Any] | None:
    enums = {"profile":{"v1","v2"}, "voltage":{"bq76972","b_nodes"}, "current":{"legacy_raw","cumulative"},
             "temperature":{"external","b_nodes"}, "rtc":{"unsupported","ds3231"}, "soc":{"untrusted","runtime_estimate","cumulative"}}
    names = {*enums, "commissioned", "shunt", "cfresh", "vfresh", "settings_fault", "can2"}
    result = {}
    for part in value.split(','):
        key, sep, item = part.partition('=')
        if not sep or key not in names | {"oready", "oreason", "ohold", "orecovery"} or key in result:
            return None
        if key in enums:
            if item not in enums[key]: return None
            result[key] = item
        elif key == "orecovery":
            if item not in {"pending", "idle"}: return None
            result[key] = item
        elif key == "ohold":
            if item not in {"none", "boot", "manual", "configuration", "settings_fault", "geometry",
                            "voltage", "current", "temperature", "can1", "can2", "can2_arbitration", "encoding"}:
                return None
            result[key] = item
        elif key == "oreason":
            if item not in {"settings_fault", "geometry", "voltage", "current", "temperature", "can2", "zero_batch", "ready"}:
                return None
            result[key] = item
        elif key == "shunt":
            if item != "unknown" and not re.fullmatch('[0-7]', item): return None
            result[key] = None if item == "unknown" else int(item)
        else:
            if item not in {"0", "1"}: return None
            result[key] = item == "1"
    if "oready" in result or "oreason" in result:
        if not {"oready", "oreason"} <= result.keys() or result["oready"] != (result["oreason"] == "ready"):
            return None
        names.update(("oready", "oreason"))
    if "orecovery" in result:
        if result["orecovery"] == "pending" and (
                result.get("commissioned") is not False or result.get("ohold") not in {"can2", "can2_arbitration"}
                or result.get("oready") is not False or result.get("oreason") != "can2"):
            return None
        names.add("orecovery")
    if "ohold" in result:
        names.add("ohold")
    if set(result) == names - {"settings_fault"}:
        result["settings_fault"] = None  # Explicitly unknown on earlier source-status builds.
    return result if set(result) == names else None


def parse_telemetry_line(line: str, *, max_pack_ah: int = LEGACY_PACK_AH) -> ParsedLine:
    raw = line.strip()
    if not raw:
        return ParsedLine(raw=line, level="empty")

    if raw.startswith("ER+"):
        key, _, value = raw[3:].partition("=")
        return ParsedLine(raw=raw, level="error", key=key or None, value=value)

    if raw.startswith("WARN"):
        return ParsedLine(raw=raw, level="warning", value=raw)

    if not raw.startswith("OK+"):
        return ParsedLine(raw=raw, level="text", value=raw)

    payload = raw[3:]
    key, separator, value = payload.partition("=")
    if not separator:
        return ParsedLine(raw=raw, level="warning", key=key.strip().upper(), value=None)

    key = key.strip().upper()
    value = value.strip()

    if key == "BOOT":
        parsed_value = _parse_boot(value)
    elif key == "PRMS":
        try:
            parsed_value = parse_snapshot(value)
        except ValueError:
            return ParsedLine(raw=raw, level="warning", key=key)
    elif key in {"C2DG", "C2FL"}:
        limits = dict.fromkeys(("mode", "eflg", "tec", "rec", "txctrl", "intf", "driver"), 255)
        if key == "C2FL":
            limits.update(seen=1, ms=0xffffffff, id=0x7ff)
        else:
            limits.update(init=1, batch=1, zero=1, errors=0xffffffff)
        parsed_value = {}
        for part in value.split(","):
            name, _, token = part.partition("=")
            if (name not in limits or name in parsed_value or not re.fullmatch(r"0|[1-9][0-9]{0,9}", token)
                    or int(token) > limits[name]):
                return ParsedLine(raw=raw, level="warning", key=key)
            parsed_value[name] = int(token)
        if parsed_value.keys() != limits.keys():
            return ParsedLine(raw=raw, level="warning", key=key)
        if key == "C2FL" and not parsed_value["seen"] and (
                parsed_value["ms"] or parsed_value["id"] or
                any(parsed_value[name] != 255 for name in limits if name not in {"seen", "ms", "id"})):
            return ParsedLine(raw=raw, level="warning", key=key)
    elif key in {"SDIR", "OPER"}:
        if value not in {"0", "1"}:
            return ParsedLine(raw=raw, level="warning", key=key)
        parsed_value = int(value)
    elif key in {"PCFG", "PC10"}:
        parts = value.split(',')
        pairs = [part.split('=', 1) for part in parts]
        if len(pairs) != 5 or any(len(pair) != 2 for pair in pairs) or len({pair[0] for pair in pairs}) != 5:
            return ParsedLine(raw=raw, level="warning", key=key)
        fields = dict(pairs)
        digits = r'[0-9]{1,6}' if key == 'PC10' else r'[0-9]{1,5}'
        if set(fields) != {"cell", "series", "parallel", "pack", "known"} or any(not re.fullmatch(digits, item) for item in fields.values()):
            return ParsedLine(raw=raw, level="warning", key=key)
        parsed_value = {name:int(item) for name,item in fields.items()}
        cell, series, parallel, pack, known = [parsed_value[name] for name in ('cell','series','parallel','pack','known')]
        # Earlier firmware could persist up to 64 parallel cells within 2000 Ah.
        scale = 10 if key == "PC10" else 1
        ceiling = 10000 if key == "PC10" else max_pack_ah
        max_parallel = 64 if cell % scale == 0 and pack <= LEGACY_PACK_AH * scale else 24
        valid_geometry = scale <= cell <= 2000 * scale and 1 <= parallel <= max_parallel and cell * parallel == pack
        if (series != 16 or not scale <= pack <= ceiling * scale or known not in {0, 1}
                or known == 1 and not valid_geometry or known == 0 and (cell != 0 or parallel != 0)):
            return ParsedLine(raw=raw, level="warning", key=key)
        parsed_value['known'] = known == 1
        if key == 'PC10':
            parsed_value.update(cell=cell / 10, pack=pack / 10)
    elif key == "SOUR":
        parsed_value = parse_source_status(value)
        if parsed_value is None:
            return ParsedLine(raw=raw, level="warning", key=key)
    elif key == "RTCT":
        if not re.fullmatch(r"[0-9]{1,10}", value):
            return ParsedLine(raw=raw, level="warning", key=key)
        parsed_value = int(value)
        if parsed_value != 0 and not RTC_MIN_EPOCH <= parsed_value <= RTC_MAX_EPOCH:
            return ParsedLine(raw=raw, level="warning", key=key)
    elif key == "RTCS":
        parsed_value = _parse_rtcs(value)
        if parsed_value is None:
            return ParsedLine(raw=raw, level="warning", key=key)
    elif key == "INFO":
        parsed_value = value
    elif key in {"ISHN"}:
        parsed_value = _parse_csv(value, lambda item: _scaled_int(item, 100))
    elif key == "IINS":
        parsed_value = _parse_csv(value, lambda item: _scaled_int(item, 1000))
    elif key in {"CFRESH", "IFRESH", "VFRESH"}:
        parsed_value = [bool(item) if type(item) is int and item in (0, 1) else None
                        for item in _parse_csv(value)]
    elif key == "TEMP":
        parsed_value = _parse_csv(value, lambda item: _scaled_int(item, 10))
        if len(parsed_value) not in (256, 384) or any(item is None for item in parsed_value):
            return ParsedLine(raw=raw, level="warning", key=key, value=None)
    elif key in {"VCEL"}:
        parsed_value = _parse_csv(value)
    elif key in {"VPCK", "IPCK"}:
        parsed_value = _parse_float(value)
        if isinstance(parsed_value, float):
            parsed_value /= 100.0
    elif key in {"VCLV", "VCHV"}:
        parsed_value = _parse_float(value)
        if isinstance(parsed_value, float):
            parsed_value /= 1000.0
    elif key == "PSOC":
        parsed_value = _parse_float(value)
        if isinstance(parsed_value, float):
            parsed_value /= 100.0
    elif key in {"CAPA", "CA10", "RCAP"}:
        if not re.fullmatch(r"[0-9]{1,9}", value):
            return ParsedLine(raw=raw, level="warning", key=key)
        number = int(value)
        if key == "CAPA" and 1 <= number <= max_pack_ah:
            parsed_value = number
        elif key == "CA10" and 10 <= number <= 100000:
            parsed_value = number / 10
        elif key == "RCAP" and number <= 100 * max_pack_ah:
            parsed_value = number / 100.0
        else:
            return ParsedLine(raw=raw, level="warning", key=key)
    elif key in {"VLCK", "TLCK", "ICLK", "SVAL"}:
        parsed_value = {"0": False, "1": True}.get(value)
    elif key == "STAT":
        status = {0: "Idle", 1: "Charging", 2: "Discharging"}
        parsed_value = status.get(int(value), value) if value.isdigit() else value
    elif key == "BCAP":
        parsed_value = _parse_bcap(value)
        if "raw" in parsed_value:
            return ParsedLine(raw=raw, level="warning", key=key, value=parsed_value)
    elif key == "BORD":
        parsed_value = _parse_bord(value)
    elif key in {"BDBG", "CDBG"}:
        parsed_value = _parse_bdbg(value)
    elif "," in value:
        parsed_value = _parse_csv(value)
    else:
        parsed_value = _parse_int(value)

    return ParsedLine(raw=raw, level="ok", key=key, value=parsed_value)
