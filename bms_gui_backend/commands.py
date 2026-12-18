from __future__ import annotations

from dataclasses import dataclass
import re

from .protection import parse_payload, LEGACY_KEYS, LEGACY_TEMP_KEYS
from .profiles import CENTRAL_V2_ALLOWED_COMMANDS, LEGACY_PACK_AH


class CommandError(ValueError):
    pass


RTC_MIN_EPOCH = 1577836800  # 2020-01-01 00:00:00 UTC
RTC_MAX_EPOCH = 4102444799  # 2099-12-31 23:59:59 UTC


@dataclass(frozen=True)
class SerialCommand:
    text: str

    def wire_text(self) -> bytes:
        if self.text.startswith(("SET+PC10=", "SET+OPER=", "SET+PRMS=", "SET+HPRM=")):
            raise CommandError("This write requires a correlated transaction.")
        return f"{self.text}\r\n".encode("utf-8")


def normalize_command(text: str, *, max_pack_ah: int = LEGACY_PACK_AH, modern_limits=False) -> SerialCommand:
    key = text.strip().upper().partition('=')[0]
    if key in {"SET+PRMS", "SET+HPRM"}:
        payload = text.partition('=')[2]
        try:
            parse_payload(payload, hard=key == "SET+HPRM", modern_limits=modern_limits)
        except ValueError as exc:
            raise CommandError(str(exc)) from exc
        return SerialCommand(key + "=" + payload)
    command = text.strip().upper()
    if not command:
        raise CommandError("Command is empty.")

    if command.startswith("GET+") and command[4:] in LEGACY_KEYS + LEGACY_TEMP_KEYS:
        return SerialCommand(command)
    if command in {"GET+CA10", "GET+PC10", "GET+SDIR", "GET+PCFG", "GET+OPER", "GET+C2DG", "GET+C2FL", "GET+PRMS"}:
        return SerialCommand(command)
    if re.fullmatch(r"SET\+(?:SDIR|OPER)=[01]", command):
        return SerialCommand(command)
    geometry = re.fullmatch(r"SET\+PCFG=([0-9]{1,4}):16:([0-9]{1,2})", command)
    if geometry:
        cell, parallel = map(int, geometry.groups())
        if not 1 <= cell <= 2000 or not 1 <= parallel <= 24 or cell * parallel > max_pack_ah:
            raise CommandError(f"Pack geometry requires cell 1..2000 Ah, 16 series, 1..24 parallel and pack capacity <={max_pack_ah} Ah.")
        return SerialCommand(f"SET+PCFG={cell}:16:{parallel}")
    geometry10 = re.fullmatch(r"SET\+PC10=([1-9][0-9]{0,4}):16:([1-9][0-9]?)", command)
    if geometry10:
        cell, parallel = map(int, geometry10.groups())
        if not 10 <= cell <= 20000 or parallel > 24 or cell * parallel > 100000:
            raise CommandError("Invalid pack geometry in tenths of an ampere-hour.")
        return SerialCommand(command)
    rtc = re.fullmatch(r"SET\+RTCT=([0-9]{1,10})", command)
    if rtc:
        epoch = int(rtc.group(1))
        if not RTC_MIN_EPOCH <= epoch <= RTC_MAX_EPOCH:
            raise CommandError("RTC time must be UTC Unix seconds from 2020-01-01 through 2099-12-31.")
        return SerialCommand(f"SET+RTCT={epoch}")

    setting = re.fullmatch(r"SET\+(CAPA|PSOC)=([0-9]{1,5})", command)
    if setting:
        key, raw = setting.groups()
        value = int(raw)
        minimum, maximum = (1, max_pack_ah) if key == "CAPA" else (0, 10000)
        if not minimum <= value <= maximum:
            raise CommandError(f"{key} must be an integer from {minimum} to {maximum}.")
        return SerialCommand(f"SET+{key}={value}")

    if command not in (*CENTRAL_V2_ALLOWED_COMMANDS, "GET+SOUR"):
        allowed = ", ".join(CENTRAL_V2_ALLOWED_COMMANDS)
        raise CommandError(f"Unsupported Central command. Allowed: {allowed}")

    return SerialCommand(command)


def b_node_command(action: str) -> SerialCommand:
    commands = {
        "start_capture": "SET+BCAP=1",
        "stop_capture": "SET+BCAP=0",
        "clear_order": "SET+BCLR=1",
        "get_capture": "GET+BCAP",
        "get_order": "GET+BORD",
        "get_debug": "GET+BDBG",
    }
    try:
        return SerialCommand(commands[action])
    except KeyError as exc:
        raise CommandError(f"Unknown B-node action: {action}") from exc
