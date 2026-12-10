from conftest import identify_test_controller
import pytest
from unittest.mock import AsyncMock
from fastapi.testclient import TestClient

from bms_gui_backend.commands import normalize_command, CommandError
from bms_gui_backend.state import BmsState
from bms_gui_backend.telemetry_parser import parse_telemetry_line


@pytest.mark.parametrize("command", ["GET+CAPA", "GET+PSOC", "GET+RCAP", "GET+CDBG",
                                     "SET+CAPA=1", "SET+CAPA=2000", "SET+PSOC=0", "SET+PSOC=10000"])
def test_current_commands_use_existing_serial_contract(command):
    assert normalize_command(command).wire_text() == (command + "\r\n").encode()


@pytest.mark.parametrize("command", ["SET+CAPA=0", "SET+CAPA=2001", "SET+CAPA=1.5",
                                     "SET+PSOC=-1", "SET+PSOC=10001", "SET+PSOC=NaN",
                                     "SET+PSOC=1\nSET+BCAP=1", "SET+CAPA=1e3"])
def test_invalid_settings_never_reach_serial(command):
    with pytest.raises(CommandError):
        normalize_command(command)


def test_current_scaling_and_independent_freshness():
    state = BmsState()
    for line in ["OK+ISHN=0,0,-123", "OK+CFRESH=0,0,0", "OK+IINS=0,0,-1250",
                 "OK+IFRESH=0,0,1", "OK+ICLK=1"]:
        state.apply(parse_telemetry_line(line))
    shunt = state.snapshot()["derived"]["shunts"][2]
    assert shunt == {"address": 2, "cumulative_amps": -1.23, "cumulative_fresh": False,
                     "instant_amps": -1.25, "instant_fresh": True}
    assert state.telemetry["ICLK"] is True
    assert len(state.snapshot()["derived"]["shunts"]) == 8


def test_stale_voltage_is_excluded_from_extremes():
    state = BmsState()
    state.apply(parse_telemetry_line("OK+VCEL=3000,3300,3500"))
    state.apply(parse_telemetry_line("OK+VFRESH=0,1,0"))
    result = state.snapshot()["derived"]
    assert result["cells"][0]["stale"]
    assert result["cell_min"]["index"] == result["cell_max"]["index"] == 2


def test_debug_arrays_and_bad_freshness():
    debug = parse_telemetry_line("OK+CDBG=live:2,frames=0|0|42,session=0|0|7,invalid=3").value
    assert debug == {"live": [2], "frames": [0, 0, 42], "session": [0, 0, 7], "invalid": 3}
    assert parse_telemetry_line("OK+CFRESH=1,0,bad,2").value == [True, False, None, None]


def test_http_command_validation_and_wire_write(monkeypatch, operator_client):
    import time
    app, client = operator_client
    hub = app.state.hub
    hub.state.connection.connected = True
    hub.state.connection.verified = True
    hub.protocol = {"boot":"a"*32, "caps":{"txn_capa", "txn_psoc", "txn_rtct"}, "last":0}
    from test_verified_transactions import SimulatedWrite
    write = SimulatedWrite()
    monkeypatch.setattr(hub.transport, "write", write)
    response = client.post("/api/command", json={"command": "SET+CAPA=280", **identify_test_controller(hub)})
    assert response.status_code == 202
    for _ in range(50):
        if write.await_count:
            break
        time.sleep(.002)
    write.assert_awaited_once_with(f"SET+TXN1={'a'*32},0000000000000001,CAPA,280\r\n".encode())
    assert client.post("/api/command", json={"command": "SET+PSOC=10001"}).status_code == 400
    assert write.await_count == 1


@pytest.mark.parametrize("line", [
    "OK+BORD=oops,<script>,99,-1,2", "OK+BDBG=live:bad|2,temp=oops",
    "OK+CDBG=live:bad|2,frames=oops|42", "OK+ICLK=oops", "OK+SVAL=2",
    "OK+ISHN=oops,NaN," + "9" * 400, "OK+IINS=oops,Infinity," + "9" * 400,
    "OK+VPCK=NaN", "OK+IPCK=Infinity", "OK+PSOC=-Infinity", "OK+RCAP=1e999",
    "OK+BCAP=bad,2,3", "OK+ISHN",
])
def test_malformed_telemetry_keeps_snapshot_json_serializable(line):
    import json
    state = BmsState()
    state.apply(parse_telemetry_line(line))
    json.dumps(state.snapshot(), allow_nan=False)


def test_bad_flags_and_order_fail_closed():
    assert parse_telemetry_line("OK+ICLK=oops").value is None
    assert parse_telemetry_line("OK+SVAL=2").value is None
    assert parse_telemetry_line("OK+BORD=bad,99,-1,2").value == [None, None, None, 2]


def test_malformed_freshness_and_out_of_range_cells_are_stale():
    state = BmsState()
    state.apply(parse_telemetry_line("OK+VCEL=-1,6000,3300"))
    assert state.snapshot()["derived"]["cell_min"]["index"] == 3
    state.apply(parse_telemetry_line("OK+VFRESH=bad"))
    assert state.snapshot()["derived"]["cell_min"] is None


def test_missing_payload_does_not_replace_last_reading_or_refresh_timestamp():
    state = BmsState()
    state.apply(parse_telemetry_line("OK+ISHN=123"))
    at = state.updated_at["ISHN"]
    assert not state.apply(parse_telemetry_line("OK+ISHN"))
    assert state.telemetry["ISHN"] == [1.23]
    assert state.updated_at["ISHN"] == at
