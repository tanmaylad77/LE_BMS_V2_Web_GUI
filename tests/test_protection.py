import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from bms_gui_backend.commands import CommandError, normalize_command
from bms_gui_backend.profiles import negotiated_profile
from bms_gui_backend.protection import parse_payload, parse_snapshot
from bms_gui_backend.telemetry_parser import parse_telemetry_line
from bms_gui_backend.transactions import parse_ack
from test_operation import DIAG, SOURCE, CAPS
from test_verified_transactions import acknowledgement, verified_hub

V1 = 'profile=v1,rev=0,fault=0,clcv=3000,slcv=3150,shcv=3400,chcv=3550,cnam=200,csam=150,dnam=250,dsam=200,ccam=0,dcam=0,cmax=200,dmax=250'
V2 = V1.replace('v1','v2').replace('cmax=200,dmax=250','cmax=300,dmax=300') + ',dctl=-20,dstl=-15,dsth=50,dcth=55,cctl=0,cstl=5,csth=40,ccth=45'
PAYLOAD = 'v1:0:3150:3400:199:150:249:200'
PAYLOAD2 = PAYLOAD.replace('v1','v2') + ':-15:50:5:40'


def prepared(hub, version='v1'):
    hub.state.connection.controller_uid = "001122334455"
    hub.state.connection.last_connected_at = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
    caps = CAPS | {'txn_prms', 'prms_'+version}
    if version == 'v2':
        caps = (caps - {'can2_diag'}) | {'txn_rtct'}
    hub.state.profile = negotiated_profile('LE_BMS_A_'+version.upper()+'_Central', caps)
    hub.protocol['caps'] = caps
    hub.broker.authorize = lambda token: token == 'operator-session'
    src = SOURCE if version == 'v1' else SOURCE.replace('v1','v2').replace('bq76972','b_nodes').replace('legacy_raw','cumulative').replace('external','b_nodes').replace('unsupported','ds3231').replace('runtime_estimate','cumulative')
    for raw in ('OK+PRMS='+(V1 if version=='v1' else V2), src, DIAG, 'OK+OPER=0', 'OK+CCLA=0','OK+DCLA=0'):
        hub.state.apply(parse_telemetry_line(raw))
    return hub


def test_settings_negotiation_requires_unambiguous_profile_and_txn():
    for ver in ('v1','v2'):
        model = 'LE_BMS_A_'+ver.upper()+'_Central'
        for extra in ({'txn_prms'}, {'prms_'+ver}, {'prms_v1','prms_v2','txn_prms'}):
            p = negotiated_profile(model, CAPS | extra)
            assert not p.supports_command('GET+PRMS') and not p.protection_profile
            assert p.supports_command('GET+CNAM') and not p.supports_command('SET+CNAM=180')
            assert p.supports_command('GET+CSTL') == (ver == 'v2')
        p = negotiated_profile(model, CAPS | {'txn_prms','prms_'+ver})
        assert 'PRMS' in p.reconcile_keys and 'PRMS' in p.poll_keys and p.operation_supported
        assert not p.legacy_parameter_reads
    with pytest.raises(CommandError):
        normalize_command('SET+PRMS='+PAYLOAD).wire_text()


@pytest.mark.parametrize('value', [PAYLOAD.replace(':0:', ':00:'), PAYLOAD.replace('v1','V1'), PAYLOAD + ' ',
                                  PAYLOAD.replace(':199:', ':201:'), PAYLOAD.replace(':249:', ':251:'),
                                  PAYLOAD.replace('3150','2500'), PAYLOAD.replace('3400','3650'),
                                  PAYLOAD.replace('3150','3401'),
                                  PAYLOAD.replace(':0:', ':4294967296:'), PAYLOAD.replace(':150:', ':199:'),
                                  PAYLOAD2.replace(':-15:', ':-20:'), PAYLOAD2.replace(':50:', ':55:'),
                                  PAYLOAD2.replace(':5:', ':40:'), PAYLOAD2.replace(':-15:', ':-0:'),
                                  PAYLOAD2.replace(':-15:', ':+1:'), PAYLOAD2.replace(':199:', ':301:'),
                                  PAYLOAD2.replace(':40', ':45'), PAYLOAD2.replace('v2','v1')])
def test_invalid_payload(value):
    with pytest.raises(CommandError):
        normalize_command('SET+PRMS='+value)


def test_complete_valid_snapshots_and_checked_fixed_bounds():
    assert parse_snapshot(V1)['cnam'] == 200 and parse_snapshot(V2)['dstl'] == -15
    assert parse_payload(PAYLOAD.replace(':150:',':0:'))['csam'] == 0
    assert parse_payload(PAYLOAD2.replace(':199:',':300:'))['cnam'] == 300
    for bad in (V1+',cctl=0',V2.rsplit(',',1)[0],V2.replace('dstl=-15','dstl=-0'),
                V1.replace('fault=0','fault=2'),V1.replace('ccam=0','ccam=1'),V1+',fault=0',
                V1.replace('cmax=200','cmax=300'),V2.replace('rev=0','rev=4294967296')):
        assert parse_telemetry_line('OK+PRMS='+bad).level == 'warning'


@pytest.mark.parametrize('outcome', ['v1','v2','mismatch','wrong_profile','fault','read_timeout','revision_conflict','nvs_readback_failed','nvs_write_failed','no_ack'])
def test_write_requires_matching_revision_ack_and_separate_complete_readback(tmp_path,outcome):
    async def run():
        ver = 'v2' if outcome == 'v2' else 'v1'
        hub = prepared(verified_hub(tmp_path), ver)
        if ver == 'v2':
            assert hub.state.operation_status()['enable_until'] and not hub.state.profile.can2_diagnostics_supported
        broker = hub.broker
        broker.start()
        payload = PAYLOAD if ver == 'v1' else PAYLOAD2
        snapshot = V1 if ver == 'v1' else V2
        after = snapshot.replace('rev=0','rev=1').replace('cnam=200','cnam=199').replace('dnam=250','dnam=249')
        async def write(data):
            if data == b'GET+PRMS\r\n':
                if outcome == 'read_timeout':
                    return
                if outcome == 'wrong_profile':
                    await hub.handle_line('OK+PRMS='+V2)
                elif outcome == 'fault':
                    await hub.handle_line('OK+PRMS='+after.replace('fault=0','fault=1'))
                else:
                    await hub.handle_line('OK+PRMS='+(after.replace('dnam=249','dnam=250') if outcome=='mismatch' else after))
                return
            txn = broker.current['_transaction']
            assert txn['value'] == payload
            assert data == f"SET+TXN1={txn['boot']},{txn['id']},PRMS,{payload}\r\n".encode()
            assert hub.state.operation_status()['enable_until'] is None
            await hub.handle_line('OK+PRMS='+snapshot)
            assert not broker.waiter.done()
            ack = acknowledgement(txn,value='1')
            for before,repl in [('value=1','value=0'), ('reason=ok','reason=error'),('nvs=verified','nvs=na'),
                                 ('rtc=na','rtc=verified'),('ram=verified','ram=unchanged'),(txn['id'],'0'*16)]:
                assert parse_ack(ack.replace(before,repl),txn) is None
            if outcome == 'revision_conflict':
                ack = acknowledgement(txn,'rejected',value='0',ram='unchanged',nvs='na',reason=outcome)
            if outcome.startswith('nvs_'):
                ack = acknowledgement(txn,'uncertain',value='0',ram='unchanged',nvs='unverified',reason=outcome)
            if outcome != 'no_ack':
                broker.observe(ack)
        hub.transport.write.side_effect = write
        initial = broker.submit('SET+PRMS='+payload,'operator','operator-session',broker.protection_context())
        await broker.queue.join()
        result = broker.operations[initial['id']]
        assert result['status'] == ('confirmed' if outcome in ('v1','v2') else 'rejected' if outcome=='revision_conflict' else 'uncertain')
        assert broker.blocked == (result['status']=='uncertain')
        assert sum(c.args[0].startswith(b'SET+') for c in hub.transport.write.await_args_list) == 1
        await broker.stop()
    asyncio.run(run())


@pytest.mark.parametrize('issue', ['enabled','stale_limit','positive_limit','stale_prms','revision','legacy','revoked','controller'])
def test_preconditions_rechecked_before_handoff(tmp_path,issue):
    async def run():
        hub = prepared(verified_hub(tmp_path))
        b = hub.broker
        b.start()
        op = b.submit('SET+PRMS='+PAYLOAD,'operator','operator-session',b.protection_context())
        if issue == 'enabled':
            hub.state.apply(parse_telemetry_line('OK+OPER=1'))
        elif issue.startswith('stale'):
            key = 'PRMS' if issue == 'stale_prms' else 'CCLA'
            hub.state.updated_at[key] = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()
        elif issue == 'positive_limit':
            hub.state.apply(parse_telemetry_line('OK+DCLA=1'))
        elif issue == 'revision':
            hub.state.apply(parse_telemetry_line('OK+PRMS='+V1.replace('rev=0','rev=1')))
        elif issue == 'controller':
            hub.state.connection.controller_uid = '667788990011'
        elif issue == 'legacy':
            hub.protocol['caps'].remove('txn_prms')
        else:
            b.authorize = lambda token: False
        await b.queue.join()
        assert b.operations[op['id']]['status'] == 'rejected'
        hub.transport.write.assert_not_awaited()
        await b.stop()
    asyncio.run(run())


def test_wrong_profile_snapshot_invalidates_recovery(tmp_path):
    hub = prepared(verified_hub(tmp_path))
    assert hub.state.protection_save_until()
    hub.state.apply(parse_telemetry_line('OK+PRMS='+V2))
    assert 'PRMS' not in hub.state.telemetry
    assert not hub.state.protection_save_until()


def test_authenticated_http_full_set_noop_and_stale_revision(operator_client):
    app, client = operator_client
    hub = app.state.hub
    hub.state.connection.connected = hub.state.connection.verified = True
    hub.protocol = {'boot':'a'*32, 'last':0, 'caps':set()}
    auth = hub.broker.authorize
    prepared(hub)
    hub.broker.authorize = auth
    hub.state.apply(parse_telemetry_line('OK+PRMS='+V1.replace('fault=0','fault=1')))
    hub.state.apply(parse_telemetry_line(SOURCE.replace('settings_fault=0','settings_fault=1')))
    cmd = 'SET+PRMS='+PAYLOAD.replace('199','200').replace('249','250')
    async def write(data, *, before_handoff=None):
        if before_handoff:
            before_handoff()
        if data.startswith(b'SET+TXN1='):
            txn = hub.broker.current['_transaction']
            hub.broker.observe(acknowledgement(txn,value='1'))
        elif data == b'GET+PRMS\r\n':
            await hub.handle_line('OK+PRMS='+V1.replace('rev=0','rev=1'))
        else:
            pytest.fail('Unexpected serial write')
    hub.transport.write = write
    assert client.post('/api/command',json={'command':cmd}).status_code == 409
    body = {'command':cmd, 'protection_context':client.get('/api/state').json()['command_control']['protection_context']}
    result = client.post('/api/command',json=body)
    assert result.status_code == 202
    client.portal.call(hub.broker.queue.join)
    op = client.get('/api/operations/'+result.json()['operation']['id']).json()['operation']
    assert op['verified_settings'] == parse_snapshot(V1.replace('rev=0','rev=1'))
    assert op['status'] == 'confirmed' and op['reply'].startswith('OK+PRMS=profile=v1,rev=1,')
    assert client.post('/api/command',json=body).status_code == 409
    assert client.post('/api/command',json={'command':'SET+CNAM=190'}).status_code == 400
    client.post('/api/logout')
    client.headers['X-CSRF-Token'] = client.get('/api/auth').json()['csrf']
    session = client.post('/api/login',json={'name':'viewer','password':'test passphrase only'})
    client.headers['X-CSRF-Token'] = session.json()['csrf']
    assert client.get('/api/state').json()['telemetry']['PRMS']['rev'] == 1
    assert client.post('/api/command',json={'command':cmd}).status_code == 403


@pytest.mark.parametrize("change", ["uid", "connection", "generation", "service"])
def test_protection_set_rejects_old_review_context_at_same_revision(tmp_path, change):
    hub = prepared(verified_hub(tmp_path))
    context = hub.broker.protection_context()
    if change == "uid":
        hub.state.connection.controller_uid = "667788990011"
    elif change == "connection":
        hub.state.connection.last_connected_at = datetime.now(timezone.utc).isoformat()
    elif change == "generation":
        hub.broker.invalidate("reconnect")
    else:
        hub.broker = type(hub.broker)(hub, hub.store, hub.broker.authorize)
    with pytest.raises(RuntimeError, match="context"):
        hub.broker.submit("SET+PRMS="+PAYLOAD, "operator", "operator-session", context)
    assert hub.broker.queue.empty()
    hub.transport.write.assert_not_awaited()


def test_set_requires_both_zero_limits_after_applied_disable_ack(tmp_path):
    async def run():
        hub = prepared(verified_hub(tmp_path))
        broker = hub.broker
        broker.start()
        async def disable(_wire):
            for line in ('OK+CCLA=0', 'OK+DCLA=0'):
                await hub.handle_line(line)
            broker.observe(acknowledgement(broker.current['_transaction'], nvs='na'))
        hub.transport.write.side_effect = disable
        op = broker.submit('SET+OPER=0', 'operator', 'operator-session', broker.controller_context())
        await broker.queue.join()
        assert broker.operations[op['id']]['status'] == 'confirmed'
        for line in ('OK+OPER=0', SOURCE):
            await hub.handle_line(line)
        assert broker.write_restriction('SET+PRMS='+PAYLOAD)
        await hub.handle_line('OK+CCLA=0')
        assert broker.write_restriction('SET+PRMS='+PAYLOAD)
        await hub.handle_line('OK+DCLA=0')
        assert broker.write_restriction('SET+PRMS='+PAYLOAD) is None
        await broker.stop()
    asyncio.run(run())


RECOVERY_CAPS = {'can2_auto_recover', 'operate_readiness', 'operate_hold_reason', 'txn_capa', 'txn_sdir', 'txn_pcfg'}
IDLE = SOURCE + ',oready=1,oreason=ready,ohold=manual,orecovery=idle'
PENDING = SOURCE + ',oready=0,oreason=can2,ohold=can2_arbitration,orecovery=pending'


def recovery_hub(tmp_path):
    hub = prepared(verified_hub(tmp_path))
    hub.protocol['caps'].update(RECOVERY_CAPS)
    hub.state.profile = negotiated_profile(hub.state.profile.name, hub.protocol['caps'])
    assert hub.state.apply(parse_telemetry_line(IDLE))
    return hub


def test_can_hold_and_expiry_block_every_setting_but_allow_explicit_disable(tmp_path):
    hub = recovery_hub(tmp_path)
    state, broker = hub.state, hub.broker
    assert state.protection_save_until()
    assert state.apply(parse_telemetry_line(PENDING))
    assert state.operation_status()['permission'] == 0
    assert state.operation_status()['recovery_pending'] is True
    for mode in ('pending', 'stale', 'missing', 'malformed', 'conflict'):
        if mode == 'stale':
            state.updated_at['SOUR'] = (datetime.now(timezone.utc) - timedelta(seconds=7)).isoformat()
        elif mode == 'missing':
            assert not state.apply(parse_telemetry_line(IDLE.split(',orecovery=')[0]))
        elif mode == 'malformed':
            assert not state.apply(parse_telemetry_line(PENDING.replace('orecovery=pending', 'orecovery=other')))
        elif mode == 'conflict':
            assert state.apply(parse_telemetry_line(PENDING))
            state.apply(parse_telemetry_line('OK+OPER=1'))
        if mode != 'pending':
            assert state.operation_status()['permission'] is None
            assert state.operation_status()['recovery_pending'] is None
        assert not state.operation_status()['enable_until'] and not state.protection_save_until()
        for cmd in ('SET+PRMS='+PAYLOAD, 'SET+PCFG=314:16:6', 'SET+CAPA=1884',
                    'SET+SDIR=0', 'SET+PSOC=8010', 'SET+OPER=1'):
            with pytest.raises(RuntimeError, match='recovery'):
                broker.submit(cmd, 'operator', 'operator-session', broker.controller_context())
        assert broker.write_restriction('SET+OPER=0') is None
    for invalid in (PENDING.replace('commissioned=0','commissioned=1'), PENDING.replace('ohold=can2_arbitration','ohold=manual'),
                    PENDING.replace('oreason=can2','oreason=zero_batch'), IDLE+',orecovery=pending'):
        assert not state.apply(parse_telemetry_line(invalid))
    state.apply(parse_telemetry_line('OK+OPER=0'))
    assert state.apply(parse_telemetry_line(IDLE))
    assert state.operation_status()['recovery_pending'] is False
    assert state.protection_save_until() and state.operation_status()['enable_until']


def test_auto_recovery_changes_during_handoff_and_explicit_cancel_while_paused(tmp_path):
    async def run():
        hub = recovery_hub(tmp_path)
        broker, state = hub.broker, hub.state
        broker.start()
        native_writes = []
        async def write(data, *, before_handoff):
            if broker.current['command'].startswith('SET+PRMS'):
                state.apply(parse_telemetry_line(PENDING))
            before_handoff()
            native_writes.append(data)
            # Pre-ACK reports cannot confirm that a later manual Disable cancelled recovery.
            for line in ('OK+OPER=0', IDLE, 'OK+CCLA=0', 'OK+DCLA=0'):
                state.apply(parse_telemetry_line(line))
            broker.observe(acknowledgement(broker.current['_transaction'], nvs='na'))
        hub.transport.write = write
        op = broker.submit('SET+PRMS='+PAYLOAD, 'operator', 'operator-session', broker.controller_context())
        await broker.queue.join()
        assert broker.operations[op['id']]['status'] == 'rejected' and not native_writes
        broker.blocked = True
        op = broker.submit('SET+OPER=0', 'operator', 'operator-session', broker.controller_context())
        await broker.queue.join()
        assert broker.operations[op['id']]['status'] == 'confirmed' and broker.blocked
        assert len(native_writes) == 1 and native_writes[0].endswith(b',OPER,0\r\n')
        assert not state.protection_save_until() and state.operation_status()['recovery_pending'] is None
        for line in ('OK+CCLA=0','OK+DCLA=0','OK+OPER=0'):
            state.apply(parse_telemetry_line(line))
        assert not state.protection_save_until()
        state.apply(parse_telemetry_line(IDLE))
        assert state.protection_save_until() and state.operation_status()['recovery_pending'] is False
        await broker.stop()
    asyncio.run(run())
