import asyncio
import pytest
from bms_gui_backend.commands import normalize_command,CommandError
from bms_gui_backend.profiles import negotiated_profile
from bms_gui_backend.telemetry_parser import parse_telemetry_line
from bms_gui_backend.transactions import parse_ack
from test_verified_transactions import verified_hub,acknowledgement


@pytest.mark.parametrize('command', ['SET+PCFG=314:15:6','SET+PCFG=314:17:6','SET+PCFG=314.0:16:6','SET+PCFG=314:16:0','SET+PCFG=314:16:7','SET+SDIR=-1','SET+SDIR=2','SET+SDIR=1\nGET+CAPA'])
def test_bad_geometry_or_direction_never_normalizes(command):
    with pytest.raises(CommandError):normalize_command(command)


def test_geometry_is_parallel_only_and_readback_is_strict():
    assert normalize_command('SET+PCFG=314:16:6').text=='SET+PCFG=314:16:6'
    parsed=parse_telemetry_line('OK+PCFG=cell=314,series=16,parallel=6,pack=1884,known=1')
    assert parsed.value=={'cell':314,'series':16,'parallel':6,'pack':1884,'known':True}
    assert parse_telemetry_line('OK+PCFG=cell=0,series=16,parallel=0,pack=280,known=0').level=='ok'
    for value in ('cell=314,series=16,parallel=6,pack=30144,known=1','cell=0,series=16,parallel=0,pack=1884,known=1','cell=314,series=16,parallel=6,pack=1884,known=0','cell=314,series=16,parallel=6,pack=1884,known=1,known=1'):
        assert parse_telemetry_line('OK+PCFG='+value).level=='warning'


@pytest.mark.parametrize('key,value,expected', [('PCFG','314:16:6','1884'),('PC10','3141:16:6','18846'),('SDIR','1','1')])
@pytest.mark.parametrize('status', ['applied','partial','rejected'])
def test_correlated_geometry_polarity_scopes_and_clear_current_cache(tmp_path,key,value,expected,status):
    async def scenario():
        hub=verified_hub(tmp_path);broker=hub.broker
        caps=hub.protocol['caps']|{'txn_pcfg','txn_pc10','txn_sdir'}
        hub.protocol['caps']=caps
        hub.state.profile=negotiated_profile('LE_BMS_A_V2_Central',caps)
        for line in ('OK+ISHN=123,0','OK+CFRESH=1,0','OK+SVAL=1'):
            hub.state.apply(parse_telemetry_line(line))
        revision=hub.state.measurement_revision
        async def write(data):
            assert f',{key},{value}\r\n'.encode() in data
            txn=broker.current['_transaction']
            ack=acknowledgement(txn,status,value=expected,ram='unchanged' if status=='rejected' else 'verified',nvs='na' if status=='rejected' else 'unverified' if status=='partial' else 'verified')
            assert parse_ack(ack,txn)
            if key in {'PCFG', 'PC10'}:
                assert parse_ack(ack.replace('value='+expected, 'value=314'), txn) is None
            broker.observe(ack)
        hub.transport.write.side_effect=write;broker.start()
        op=broker.submit(f'SET+{key}={value}', 'operator', 'operator-session', broker.controller_context());await broker.queue.join()
        assert broker.operations[op['id']]['status']=={'applied':'confirmed','partial':'uncertain','rejected':'rejected'}[status]
        if status!='rejected':
            assert hub.state.measurement_revision==revision+1
            assert 'ISHN' not in hub.state.telemetry and 'SVAL' not in hub.state.telemetry
        else:assert hub.state.measurement_revision==revision
        await broker.stop()
    asyncio.run(scenario())


def test_absent_caps_reject_new_settings_and_recovery_adds_only_supported_keys(operator_client):
    app,client=operator_client;hub=app.state.hub
    hub.state.connection.connected=hub.state.connection.verified=True
    for command in ('GET+PCFG','GET+SDIR','SET+SDIR=1','SET+PCFG=314:16:6'):
        assert client.post('/api/command',json={'command':command}).status_code==409
    profile=negotiated_profile('LE_BMS_A_V2_Central',{'id_nonce','txn_rtct','txn_sdir','txn_pcfg'})
    assert profile.reconcile_keys[-2:]==('SDIR','PCFG')


def test_firmware_rejected_geometry_zero_is_correlated_rejection_not_timeout():
    txn={'boot':'a'*32,'id':'0000000000000001','key':'PCFG','value':'314:16:6'}
    zero=acknowledgement(txn,'rejected',ram='unchanged',nvs='na',value='0',reason='replay_conflict')
    assert parse_ack(zero,txn)
    assert parse_ack(zero.replace('ram=unchanged','ram=verified'),txn) is None
    assert parse_ack(zero.replace('status=rejected','status=applied'),txn) is None
    for key,payload,actual in [('SDIR','1','0'),('PCFG','314:16:6','280')]:
        request={**txn,'key':key,'value':payload}
        failed=acknowledgement(request,'uncertain',ram='unverified',nvs='na',value=actual,reason='ram_readback_failed')
        assert parse_ack(failed,request)
        assert parse_ack(failed.replace('status=uncertain','status=applied'),request) is None


@pytest.mark.parametrize('model', ['LE_BMS_A_V1_Central', 'LE_BMS_A_V2_Central'])
@pytest.mark.parametrize('supported', [False, True])
@pytest.mark.parametrize('key,capability', [('SDIR', 'txn_sdir'), ('PCFG', 'txn_pcfg')])
def test_server_setting_poll_follows_capability_and_skips_pending(tmp_path, model, supported, key, capability):
    hub = verified_hub(tmp_path)
    caps = {'source_status', 'voltage_bmic', 'current_legacy', 'temperature_external'}
    if supported:
        caps.add(capability)
    hub.state.profile = negotiated_profile(model, caps)
    hub.protocol['caps'] = caps
    hub.poll_capture()
    hub.poll_capture()
    reads = [op for op in hub.broker.operations.values() if op['command'] == 'GET+' + key]
    assert len(reads) == int(supported)
    if reads:
        assert reads[0]['actor'] == 'service' and reads[0]['status'] == 'pending'
        hub.broker.finish(reads[0], 'confirmed', 'Read complete.')
        hub.poll_capture()
        assert sum(op['command'] == 'GET+' + key for op in hub.broker.operations.values()) == 2


@pytest.mark.parametrize("line,new_only", [
    ("OK+CAPA=10000", True), ("OK+RCAP=1000000", True),
    ("OK+PCFG=cell=314,series=16,parallel=24,pack=7536,known=1", True),
    ("OK+PCFG=cell=500,series=16,parallel=20,pack=10000,known=1", True),
    ("OK+PCFG=cell=20,series=16,parallel=64,pack=1280,known=1", False),
])
def test_capacity_read_and_reconciliation_share_negotiated_bounds(line, new_only):
    from bms_gui_backend.broker import valid_observation
    key = line[3:].partition("=")[0]
    for limit in (2000, 10000):
        valid = not new_only or limit == 10000
        assert valid_observation(line, key, max_pack_ah=limit) == valid
        assert (parse_telemetry_line(line, max_pack_ah=limit).level == "ok") == valid


@pytest.mark.parametrize("line", [
    "OK+CAPA=10001", "OK+RCAP=1000001", "OK+RCAP=-1",
    "OK+PCFG=cell=500,series=16,parallel=21,pack=10500,known=1",
    "OK+PCFG=cell=314,series=16,parallel=25,pack=7850,known=1",
])
def test_extended_capacity_still_rejects_invalid_reports(line):
    assert parse_telemetry_line(line, max_pack_ah=10000).level == "warning"


@pytest.mark.parametrize("command,capacity", [
    ("SET+PCFG=314:16:24", 7536), ("SET+CAPA=10000", 10000),
    ("SET+PCFG=2000:16:5", 10000),
])
def test_large_pack_broker_checks_capability_at_queue_and_handoff(tmp_path, command, capacity):
    async def scenario():
        hub = verified_hub(tmp_path)
        broker = hub.broker
        caps = hub.protocol["caps"]
        caps.add("txn_pcfg")
        hub.state.profile = negotiated_profile("LE_BMS_A_V2_Central", caps)
        with pytest.raises(CommandError):
            broker.submit(command, 'operator', 'operator-session', broker.controller_context())
        caps.add("pack_capacity_10000")
        for invalid in ("SET+PCFG=1:16:25", "SET+CAPA=10001", "SET+PCFG=2000:16:6"):
            with pytest.raises(CommandError):
                broker.submit(invalid, 'operator', 'operator-session', broker.controller_context())
        queued = broker.submit(command, 'operator', 'operator-session', broker.controller_context())
        caps.remove("pack_capacity_10000")
        broker.start()
        await broker.queue.join()
        assert broker.operations[queued["id"]]["status"] == "rejected"
        hub.transport.write.assert_not_awaited()
        caps.add("pack_capacity_10000")
        hub.state.connection.verified = False
        with pytest.raises(CommandError):
            broker.submit(command, 'operator', 'operator-session', broker.controller_context())
        hub.state.connection.verified = True

        async def reply(wire):
            assert b"SET+TXN1=" in wire
            txn = broker.current["_transaction"]
            await hub.handle_line("OK+CAPA=" + str(capacity))
            assert hub.state.telemetry["CAPA"] == capacity and not broker.waiter.done()
            await hub.handle_line(acknowledgement(txn, value=str(capacity)))

        hub.transport.write.side_effect = reply
        op = broker.submit(command, 'operator', 'operator-session', broker.controller_context())
        await broker.queue.join()
        assert broker.operations[op["id"]]["status"] == "confirmed"
        await broker.stop()
    asyncio.run(scenario())


def test_serial_ring_preserves_equal_receipts_within_100_records(monkeypatch):
    from bms_gui_backend.state import BmsState
    monkeypatch.setattr("bms_gui_backend.state.utc_now_iso", lambda: "2026-12-10T00:00:00Z")
    state = BmsState()
    for _ in range(75):
        state.note_tx("GET+CAPA")
        state.apply(parse_telemetry_line("OK+CAPA=1884"))
    log = state.snapshot()["raw_log"]
    assert [row["seq"] for row in log] == list(range(51, 151))
    assert [row["direction"] for row in log] == ["tx", "rx"] * 50
