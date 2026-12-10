from conftest import identify_test_controller
import pytest
from unittest.mock import AsyncMock
from fastapi.testclient import TestClient

from bms_gui_backend.commands import CommandError, RTC_MIN_EPOCH, RTC_MAX_EPOCH, normalize_command
from bms_gui_backend.state import BmsState
from bms_gui_backend.telemetry_parser import parse_telemetry_line


STATUS = "present=1,valid=1,lost=0,reason=ok,saved=1791230000,age=3600,maxage=86400,restore=restored"


@pytest.mark.parametrize("command", ["GET+RTCT", "GET+RTCS", f"SET+RTCT={RTC_MIN_EPOCH}", f"SET+RTCT={RTC_MAX_EPOCH}"])
def test_rtc_commands_match_wire_contract(command):
    assert normalize_command(command).wire_text() == (command + "\r\n").encode()


@pytest.mark.parametrize("value", ["0", str(RTC_MIN_EPOCH - 1), str(RTC_MAX_EPOCH + 1), "-1", "1791230000.0", "1e9", "NaN", "+1791230000", "1791230000\nGET+PSOC", "1791230000 extra", "999999999999999"])
def test_invalid_rtc_setters_never_become_commands(value):
    with pytest.raises(CommandError):
        normalize_command("SET+RTCT=" + value)


def test_typed_status_and_invalid_clock_are_displayable():
    assert parse_telemetry_line("OK+RTCT=0").value == 0
    parsed = parse_telemetry_line("OK+RTCS=" + STATUS)
    assert parsed.value == {"present": True, "valid": True, "lost": False, "reason": "ok", "saved": 1791230000, "age": 3600, "maxage": 86400, "restore": "restored"}
    assert parse_telemetry_line("OK+RTCS=present=0,valid=0,lost=1,reason=missing,saved=0,age=-1,maxage=86400,restore=clock_invalid").level == "ok"
    # Central can report a CRC-valid record with an invalid uint32 timestamp.
    diagnostic = parse_telemetry_line("OK+RTCS=" + STATUS.replace("saved=1791230000", "saved=4294967295").replace("age=3600", "age=-1").replace("restore=restored", "restore=invalid_timestamp"))
    assert diagnostic.value["restore"] == "invalid_timestamp"


@pytest.mark.parametrize("line", [
    "OK+RTCT=NaN", "OK+RTCT=-1", "OK+RTCT=4102444800", "OK+RTCT=1.5", "OK+RTCT",
    "OK+RTCS=present=1", "OK+RTCS=" + STATUS.replace("valid=1", "valid=bad"),
    "OK+RTCS=" + STATUS.replace("age=3600", "age=oops"),
    "OK+RTCS=" + STATUS.replace("maxage=86400", "maxage=0"),
    "OK+RTCS=" + STATUS + ",present=0",
])
def test_malformed_rtc_preserves_last_valid_value_and_exposes_error(line):
    state = BmsState()
    for good in ("OK+RTCT=1791230000", "OK+RTCS=" + STATUS):
        state.apply(parse_telemetry_line(good))
    before = state.updated_at.copy()
    assert not state.apply(parse_telemetry_line(line))
    assert state.updated_at == before
    assert "Malformed" in state.snapshot()["derived"]["rtc"]["error"]
    assert state.telemetry["RTCT"] == 1791230000


def test_controller_error_and_recovery_and_reconnect():
    state = BmsState()
    state.apply(parse_telemetry_line("ER+RTCT=RTC missing"))
    assert state.snapshot()["derived"]["rtc"]["error"] == "RTC missing"
    state.apply(parse_telemetry_line("OK+RTCT=1791230000"))
    assert state.snapshot()["derived"]["rtc"] == {}
    state.apply(parse_telemetry_line("ER+RTCT=RTC write failed"))
    state.connection.last_connected_at = "9999-01-01T00:00:00+00:00"
    assert state.snapshot()["derived"]["rtc"] == {}


def test_rtc_setting_wire_write_is_explicit_and_does_not_anchor_soc(monkeypatch, operator_client):
    import time
    app, client = operator_client
    hub = app.state.hub
    state = BmsState()
    state.connection.connected = True
    state.connection.verified = True
    hub.protocol = {"boot":"a"*32, "caps":{"txn_capa", "txn_psoc", "txn_rtct"}, "last":0}
    state.apply(parse_telemetry_line("OK+PSOC=5000"))
    state.apply(parse_telemetry_line("OK+SVAL=0"))
    monkeypatch.setattr(hub, "state", state)
    from test_verified_transactions import SimulatedWrite
    write = SimulatedWrite()
    monkeypatch.setattr(hub.transport, "write", write)
    assert client.post("/api/command", json={"command": "SET+RTCT=1791230000", **identify_test_controller(hub)}).status_code == 202
    for _ in range(50):
        if write.await_count:
            break
        time.sleep(.002)
    write.assert_awaited_once_with(f"SET+TXN1={'a'*32},0000000000000001,RTCT,1791230000\r\n".encode())
    assert state.telemetry["PSOC"] == 50
    assert state.telemetry["SVAL"] is False
    assert client.post("/api/command", json={"command": "SET+RTCT=0"}).status_code == 400
    assert write.await_count == 1
