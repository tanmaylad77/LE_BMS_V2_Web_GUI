import pytest

from bms_gui_backend.state import BmsState
from bms_gui_backend.telemetry_parser import parse_telemetry_line


def apply(state, line):
    return state.apply(parse_telemetry_line(line))


def capture(state):
    return state.snapshot()["derived"]["b_node"]["capture"]


def test_capture_events_merge_without_losing_status_counts():
    state = BmsState()
    apply(state, "OK+BCAP=0,0,16")
    apply(state, "OK+BCAP=START")
    assert capture(state)["active"] is True
    assert capture(state)["live_count"] == 16
    apply(state, "OK+BCAP=1,2")
    assert capture(state)["captured_count"] == 1
    assert capture(state)["last_dropped_address"] == 2
    assert capture(state)["active"] is True
    apply(state, "OK+BCAP=1,1,16")
    apply(state, "OK+BCAP=STOP")
    assert capture(state)["active"] is False
    assert capture(state)["captured_count"] == 1
    assert capture(state)["live_count"] == 16


@pytest.mark.parametrize("message", [
    "Multiple nodes dropped", "Ambiguous node loss; capture aborted",
    "Start requires all 16 live nodes and idle capture", "Incomplete capture; saved order unchanged",
    "Persistence failed; saved order unchanged", "Capture not saved; previous order retained",
])
def test_controller_errors_visible_and_status_query_resolves_active_state(message):
    state = BmsState()
    apply(state, "OK+BORD=" + ",".join(map(str, range(16))))
    apply(state, "OK+BCAP=1,4,16")
    assert apply(state, "ER+BCAP=" + message)
    assert capture(state)["error"] == message
    assert capture(state)["captured_count"] == 4
    # Error text alone cannot establish whether a Start rejection left capture active.
    assert capture(state)["active"] is True
    apply(state, "OK+BCAP=0,4,16")
    assert capture(state)["active"] is False
    assert capture(state)["error"] == message
    assert state.telemetry["BORD"] == list(range(16))
    apply(state, "OK+BCAP=START")
    assert capture(state)["captured_count"] == 0
    assert capture(state)["error"] is None


@pytest.mark.parametrize("line", ["OK+BCAP=bad,4,16", "OK+BCAP=1,4", "OK+BCAP=1,17,16", "OK+BCAP=1"])
def test_bad_status_does_not_replace_valid_status(line):
    state = BmsState()
    apply(state, "OK+BCAP=1,4,16")
    before = capture(state).copy()
    at = state.updated_at["BCAP"]
    # Two valid integers are a progress event, rather than a truncated status.
    if line == "OK+BCAP=1,4":
        apply(state, line)
        assert capture(state)["active"] is True
        assert capture(state)["live_count"] == 16
    else:
        assert not apply(state, line)
        assert capture(state) == before
        assert state.updated_at["BCAP"] == at


def test_reconnect_cannot_inherit_old_capture_fields_from_progress():
    state = BmsState()
    apply(state, "OK+BCAP=1,8,16")
    state.connection.last_connected_at = "9999-01-01T00:00:00+00:00"
    apply(state, "OK+BCAP=2,3")
    assert "active" not in capture(state)
    assert "live_count" not in capture(state)
    assert capture(state)["captured_count"] == 2


def test_clear_ack_resets_capture_and_errors_without_replacing_saved_map_locally():
    state = BmsState()
    apply(state, "OK+BCAP=1,8,16")
    apply(state, "ER+BCAP=Multiple nodes dropped")
    apply(state, "OK+BCLR=1")
    assert capture(state)["active"] is False
    assert capture(state)["captured_count"] == 0
    assert "error" not in capture(state)
