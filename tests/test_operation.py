import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from bms_gui_backend.commands import CommandError, normalize_command
from bms_gui_backend.profiles import negotiated_profile
from bms_gui_backend.telemetry_parser import parse_telemetry_line
from bms_gui_backend.transactions import parse_ack
from test_verified_transactions import acknowledgement, verified_hub


CAPS = {'source_status', 'voltage_bmic', 'current_legacy', 'temperature_external', 'id_nonce',
        'legacy_counting', 'txn_psoc', 'txn_oper', 'can2_diag'}
DIAG = 'OK+C2DG=init=1,batch=1,zero=1,mode=0,eflg=0,tec=0,rec=0,txctrl=0,intf=0,driver=0,errors=0'
SOURCE = ('OK+SOUR=profile=v1,voltage=bq76972,current=legacy_raw,temperature=external,rtc=unsupported,'
          'soc=runtime_estimate,commissioned=0,shunt=3,cfresh=1,vfresh=1,settings_fault=0,can2=1')


def operating(hub):
    hub.protocol['caps'] = CAPS.copy()
    hub.state.profile = negotiated_profile('LE_BMS_A_V1_Central', CAPS)
    hub.broker.authorize = lambda token: token == 'operator-session'
    for line in ('OK+OPER=0', DIAG, SOURCE, 'OK+PCFG=cell=314,series=16,parallel=6,pack=1884,known=1'):
        hub.state.apply(parse_telemetry_line(line))
    return hub


def test_negotiated_operation_reads_and_wire_contract():
    supported = negotiated_profile('LE_BMS_A_V1_Central', CAPS)
    for profile in (negotiated_profile('LE_BMS_A_V1_Central', CAPS - {'txn_oper', 'can2_diag'}),
                    negotiated_profile('LE_BMS_A_V2_Central', CAPS)):
        assert not profile.operation_reads
        assert not any(profile.supports_command(cmd) for cmd in ('SET+OPER=1', 'SET+OPER=0', 'GET+OPER', 'GET+C2DG'))
    assert supported.poll_keys == ('OPER', 'C2DG')
    assert supported.reconcile_keys[-2:] == supported.poll_keys
    assert not supported.supports_command('SET+C2DG=0')
    for cmd in ('SET+OPER=-1', 'SET+OPER=2', 'SET+OPER=01', 'SET+C2DG=0'):
        with pytest.raises(CommandError):
            normalize_command(cmd)
    with pytest.raises(CommandError):
        normalize_command('SET+OPER=1').wire_text()


def test_readback_and_diagnostic_parser_bounds():
    assert parse_telemetry_line('OK+OPER=1').value == 1
    assert parse_telemetry_line('OK+OPER=true').level == 'warning'
    for field in ('mode', 'eflg', 'tec', 'rec', 'txctrl', 'intf', 'driver', 'errors'):
        limit = 2**32 - 1 if field == 'errors' else 255
        assert parse_telemetry_line(DIAG.replace(field+'=0', f'{field}={limit}')).value[field] == limit
        assert parse_telemetry_line(DIAG.replace(field+'=0', f'{field}={limit+1}')).level == 'warning'
    for line in (DIAG+',init=1', DIAG.replace('init=1,', ''), DIAG.replace('batch=1', 'batch=2'),
                 DIAG.replace('zero=1', 'zero=-1'), DIAG.replace('tec=0','err=0')):
        assert parse_telemetry_line(line).level == 'warning'


@pytest.mark.parametrize('change', ['SOUR', 'OPER', 'C2DG', 'future', 'reconnect', 'malformed', 'fault', 'no_batch', 'no_zero', 'stale_current'])
def test_enable_needs_current_readbacks_but_disable_remains_available(tmp_path, change):
    hub = operating(verified_hub(tmp_path))
    state = hub.state
    assert state.operation_status()['enable_until']
    if change in ('SOUR', 'OPER', 'C2DG'):
        state.updated_at[change] = (datetime.now(timezone.utc) - timedelta(seconds=7)).isoformat()
    elif change == 'future':
        state.updated_at['C2DG'] = (datetime.now(timezone.utc) + timedelta(seconds=7)).isoformat()
    elif change == 'reconnect':
        state.connection.last_connected_at = datetime.now(timezone.utc).isoformat()
    else:
        state.apply(parse_telemetry_line({'malformed': DIAG + ',zero=0', 'fault': SOURCE.replace('fault=0','fault=1'),
                    'no_batch': DIAG.replace('batch=1','batch=0'), 'no_zero': DIAG.replace('zero=1','zero=0'),
                    'stale_current': SOURCE.replace('cfresh=1','cfresh=0')}[change]))
    with pytest.raises(RuntimeError, match='fresh'):
        hub.broker.submit('SET+OPER=1', 'operator', 'operator-session', hub.broker.controller_context())
    if change in ('C2DG', 'future', 'reconnect', 'malformed'):
        assert state.operation_status()['can2'] is None
    assert hub.broker.submit('SET+OPER=0', 'operator', 'operator-session', hub.broker.controller_context())['status'] == 'pending'


def test_live_readback_requires_agreement_for_enabled(tmp_path):
    hub = operating(verified_hub(tmp_path))
    hub.state.apply(parse_telemetry_line('OK+OPER=1'))
    assert hub.state.operation_status()['permission'] is None
    hub.state.apply(parse_telemetry_line(SOURCE.replace('commissioned=0', 'commissioned=1')))
    assert hub.state.operation_status()['permission'] == 1
    hub.state.apply(parse_telemetry_line('OK+OPER=bad'))
    assert hub.state.operation_status()['permission'] is None


@pytest.mark.parametrize('action,outcome,paused', [('1','applied',False), ('1','rejected',False),
                                                  ('1','timeout',False), ('0','applied',True)])
def test_oper_handoff_ignores_plain_values_and_preserves_existing_pause(tmp_path, action, outcome, paused):
    async def run():
        hub = operating(verified_hub(tmp_path))
        broker = hub.broker
        hub.store.metadata('write-quarantine', str(int(paused)))
        broker.start()
        for key in ("CCLA", "DCLA"):
            hub.state.apply(parse_telemetry_line("OK+" + key + "=0"))
        async def write(data):
            assert not {"CCLA", "DCLA"} & hub.state.telemetry.keys()
            assert not {"CCLA", "DCLA"} & hub.state.updated_at.keys()
            txn = broker.current['_transaction']
            assert data == f"SET+TXN1={txn['boot']},{txn['id']},OPER,{action}\r\n".encode()
            broker.observe('OK+OPER=' + action)
            assert not broker.waiter.done()
            line = acknowledgement(txn, nvs='na')
            for before, after in (('nvs=na','nvs=verified'), ('reason=ok','reason=failed'),
                                  ('ram=verified','ram=na'), ('rtc=na','rtc=verified'), ('key=OPER','key=SDIR'),
                                  ('value='+action,'value='+str(1-int(action))), (txn['boot'], 'b'*32),
                                  (txn['id'], '0'*16)):
                assert parse_ack(line.replace(before,after),txn) is None
            if outcome == 'rejected':
                line = acknowledgement(txn, 'rejected', ram='unchanged', nvs='na', reason='operate_not_ready')
            if outcome != 'timeout':
                broker.observe(line)
        hub.transport.write.side_effect = write
        if paused:
            with pytest.raises(RuntimeError, match='paused'):
                broker.submit('SET+OPER=1', 'operator', 'operator-session', broker.controller_context())
        op = broker.submit('SET+OPER='+action, 'operator', 'operator-session', broker.controller_context())
        await broker.queue.join()
        result = broker.operations[op['id']]
        assert result['status'] == {'applied':'confirmed', 'rejected':'rejected', 'timeout':'uncertain'}[outcome]
        assert broker.blocked == (paused or outcome == 'timeout')
        assert hub.store.metadata('write-quarantine') == str(int(broker.blocked))
        assert hub.transport.write.await_count == 1
        await broker.stop()
    asyncio.run(run())


def test_queued_enable_rechecks_readback_and_authorization(tmp_path):
    async def run():
        hub = operating(verified_hub(tmp_path))
        broker = hub.broker
        broker.start()
        with pytest.raises(RuntimeError,match='session'):
            broker.submit('SET+OPER=1','service')
        for revoke in (False, True):
            operating(hub)
            op = broker.submit('SET+OPER=1', 'operator', 'operator-session', broker.controller_context())
            if revoke:
                broker.authorize = lambda token: False
            else:
                hub.state.apply(parse_telemetry_line(DIAG.replace('zero=1','zero=0')))
            await broker.queue.join()
            assert broker.operations[op['id']]['status'] == 'rejected'
        hub.transport.write.assert_not_awaited()
        await broker.stop()
    asyncio.run(run())


def test_reconciliation_requires_valid_current_operation_and_diagnostics(tmp_path):
    import time
    hub = operating(verified_hub(tmp_path))
    broker = hub.broker
    broker.blocked = True
    broker.observed.update({key: time.monotonic() for key in hub.state.profile.reconcile_keys
                            if key != 'OPER'})
    with pytest.raises(RuntimeError, match='OPER'):
        broker.acknowledge('operator')
    broker.observed['OPER'] = time.monotonic()
    hub.state.apply(parse_telemetry_line('OK+C2DG=bad'))
    with pytest.raises(RuntimeError, match='C2DG'):
        broker.acknowledge('operator')
    hub.state.apply(parse_telemetry_line(DIAG.replace('batch=1', 'batch=0').replace('zero=1', 'zero=0')))
    broker.acknowledge('operator')
    assert not broker.blocked
    assert not hub.state.operation_status()['enable_until']


def test_http_permissions_and_operator_readback(operator_client):
    app, client = operator_client
    hub = app.state.hub
    hub.state.connection.connected = hub.state.connection.verified = True
    hub.state.connection.controller_uid = '001122334455'
    hub.state.connection.last_connected_at = '2020-01-01T00:00:00+00:00'
    hub.protocol = {'boot':'a'*32, 'last':0, 'caps':CAPS}
    hub.state.profile = negotiated_profile('LE_BMS_A_V1_Central', CAPS)
    for line in ('OK+OPER=0', DIAG, SOURCE, 'OK+PCFG=cell=314,series=16,parallel=6,pack=1884,known=1'):
        hub.state.apply(parse_telemetry_line(line))
    async def write(data, *, before_handoff=None):
        if before_handoff:
            before_handoff()
        txn = hub.broker.current['_transaction']
        hub.broker.observe(acknowledgement(txn,nvs='na'))
    hub.transport.write = write
    response = client.post('/api/command',json={'command':'SET+OPER=1','controller_context':hub.broker.controller_context()})
    assert response.status_code == 202
    client.portal.call(hub.broker.queue.join)
    result = client.get('/api/operations/'+response.json()['operation']['id']).json()['operation']
    assert result['status'] == 'confirmed' and result['scopes'] == {'ram':'verified', 'rtc':'na', 'nvs':'na'}
    # The correlated ACK alone cannot populate a new current permission readback.
    assert client.get('/api/state').json()['derived']['operation']['permission'] is None
    client.post('/api/logout')
    client.headers['X-CSRF-Token'] = client.get('/api/auth').json()['csrf']
    session = client.post('/api/login',json={'name':'viewer','password':'test passphrase only'})
    client.headers['X-CSRF-Token'] = session.json()['csrf']
    for command in ('SET+OPER=0','SET+OPER=1','GET+C2DG'):
        assert client.post('/api/command',json={'command':command}).status_code == 403


def test_negotiated_readiness_and_older_installed_geometry(tmp_path):
    hub = operating(verified_hub(tmp_path))
    state = hub.state
    state.apply(parse_telemetry_line('OK+PCFG=cell=314,series=16,parallel=24,pack=7536,known=1', max_pack_ah=10000))
    assert not state.operation_status()['enable_until']
    state.forget('PCFG')
    assert not state.operation_status()['enable_until']
    state.profile = negotiated_profile(state.profile.name, CAPS | {'operate_readiness'})
    assert not state.operation_status()['enable_until']
    for reason in ('settings_fault', 'geometry', 'voltage', 'current', 'temperature', 'can2', 'zero_batch', 'ready'):
        state.apply(parse_telemetry_line(SOURCE + f',oready={int(reason == "ready")},oreason={reason}'))
        assert bool(state.operation_status()['enable_until']) == (reason == 'ready')
    for suffix in ('', ',oready=1', ',oreason=ready', ',oready=0,oreason=ready',
                   ',oready=1,oreason=voltage', ',oready=0,oreason=other'):
        assert not state.apply(parse_telemetry_line(SOURCE + suffix))
        assert not state.operation_status()['enable_until']
        assert hub.broker.write_restriction('SET+OPER=0') is None


@pytest.mark.parametrize('model', ['LE_BMS_A_V1_Central', 'LE_BMS_A_V2_Central'])
def test_master_hold_is_independent_of_present_readiness_and_directional_limits(tmp_path, model):
    hub = operating(verified_hub(tmp_path))
    state = hub.state
    caps = CAPS | {'operate_readiness', 'operate_hold_reason'}
    source = SOURCE
    if model == 'LE_BMS_A_V2_Central':
        caps |= {'txn_prms', 'prms_v2'}
        source = source.replace('v1','v2').replace('bq76972','b_nodes').replace('legacy_raw','cumulative')
        source = source.replace('external','b_nodes').replace('unsupported','ds3231').replace('runtime_estimate','cumulative')
    state.profile = negotiated_profile(model, caps)
    base = source + ',oready=1,oreason=ready'
    for cause in ('boot','manual','configuration','settings_fault','geometry','voltage','current',
                  'temperature','can1','can2','can2_arbitration','encoding'):
        assert state.apply(parse_telemetry_line(base + ',ohold=' + cause))
        op = state.operation_status()
        assert op['permission'] == 0 and op['enable_until']
    assert state.apply(parse_telemetry_line(base + ',ohold=none'))
    assert state.operation_status()['permission'] is None
    for suffix in ('', ',ohold=ready', ',ohold=can2,ohold=manual'):
        assert not state.apply(parse_telemetry_line(base + suffix))
        assert 'SOUR' not in state.telemetry and not state.operation_status()['enable_until']
    state.apply(parse_telemetry_line('OK+OPER=1'))
    assert state.apply(parse_telemetry_line(base.replace('commissioned=0','commissioned=1') + ',ohold=none'))
    for line in ('OK+CCLA=0', 'OK+DCLA=250', 'OK+VLCK=1'):
        state.apply(parse_telemetry_line(line))
    assert state.operation_status()['permission'] == 1
    state.profile = negotiated_profile(model, caps - {'operate_hold_reason'})
    assert state.apply(parse_telemetry_line(base.replace('commissioned=0','commissioned=1')))


def test_last_can_failure_is_a_negotiated_manual_read(tmp_path):
    async def run():
        hub = operating(verified_hub(tmp_path))
        broker = hub.broker
        cmd = 'GET+C2FL'
        with pytest.raises(RuntimeError, match='unavailable'):
            broker.submit(cmd, 'operator', 'operator-session')
        with pytest.raises(CommandError):
            normalize_command('SET+C2FL=0')
        state = hub.state
        state.profile = negotiated_profile(state.profile.name, CAPS | {'can2_last_failure'})
        assert cmd in state.snapshot()['profile']['commands']
        assert 'C2FL' not in state.profile.poll_keys + state.profile.reconcile_keys
        line = 'OK+C2FL=seen=1,ms=4294967295,id=849,mode=0,eflg=64,tec=0,rec=0,txctrl=32,intf=0,driver=255'
        empty = 'OK+C2FL=seen=0,ms=0,id=0,mode=255,eflg=255,tec=255,rec=255,txctrl=255,intf=255,driver=255'
        assert parse_telemetry_line(empty).value['seen'] == 0
        async def read(wire):
            assert wire == b'GET+C2FL\r\n'
            await hub.handle_line(line.replace('C2FL', 'C2DG'))
            assert not broker.waiter.done()
            for invalid in (line.replace('seen=1','seen=2'), line.replace('id=849','id=2048'), empty.replace('tec=255','tec=0'),
                            empty.replace('ms=0','ms=1'), empty.replace('id=0','id=1'),
                            line.replace('driver=255','driver=256'), line+',ms=1', line.split(',driver')[0]):
                await hub.handle_line(invalid)
                assert not broker.waiter.done() and 'C2FL' not in state.telemetry
            await hub.handle_line(line)
        hub.transport.write.side_effect = read
        broker.start()
        result = broker.submit(cmd, 'operator', 'operator-session')
        await broker.queue.join()
        assert broker.operations[result['id']]['reply'] == line
        assert broker.operations[result['id']]['status'] == 'confirmed'
        assert state.telemetry['C2FL']['eflg'] == 64 and state.telemetry['C2FL']['ms'] == 0xffffffff
        assert not broker.blocked
        await broker.stop()
    asyncio.run(run())
