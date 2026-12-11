"""Privileged protection writes against a synthetic controller only."""
import asyncio

import pytest

from bms_gui_backend.commands import CommandError, normalize_command
from bms_gui_backend.profiles import negotiated_profile
from bms_gui_backend.telemetry_parser import parse_telemetry_line
from bms_gui_backend.transactions import parse_ack
from server.security import AuthStore, Settings
from test_protection import PAYLOAD, V1, V2, prepared
from test_operation import SOURCE
from test_verified_transactions import acknowledgement, verified_hub

HARD = 'SET+HPRM=v1:0:2500:2600:3600:3650:199:150:249:200'
PASSWORD = 'fixture password only'


def negotiate(hub, version='v1'):
    authorize = hub.broker.authorize
    prepared(hub, version)
    hub.broker.authorize = authorize
    hub.protocol['caps'].add('txn_hprm')
    hub.state.profile = negotiated_profile(hub.state.profile.name, hub.protocol['caps'])
    return hub


def test_old_accounts_and_local_password_exception(tmp_path):
    local = AuthStore(Settings(tmp_path/'db'))
    local.initialize()
    local.manage_user('existing', role='admin', password=PASSWORD)
    with pytest.raises(ValueError, match='12'):
        local.manage_user('tester', role='superuser', password='testonly')
    local.manage_user('tester', role='superuser', password='testonly', allow_short_local=True)
    assert local.login('tester','testonly','test') == 'ok'
    token = local.new_session('tester')
    assert local.session(token)['role'] == 'superuser'
    lan = AuthStore(Settings(tmp_path/'db', public_url='https://example.test', mode='lan'))
    lan.initialize()
    assert lan.session(token) is None
    assert lan.login('tester','testonly','test') == 'denied'
    with pytest.raises(ValueError, match='loopback'):
        lan.manage_user('other', role='superuser', password='testonly', allow_short_local=True)
    assert lan.login('existing', PASSWORD, 'test') == 'ok'
    local.manage_user('tester', password=PASSWORD)
    assert lan.login('tester',PASSWORD,'test') == 'ok'


@pytest.mark.parametrize('band', ['2499:2600:3600:3650', '2500:2600:3600:3651', '2500:2500:3600:3650',
                                  '2500:3600:3600:3650', '2500:2600:3650:3650', '2501:2502:2503:2504'])
def test_cutoff_bounds_and_can_resolution(band):
    with pytest.raises(CommandError):
        normalize_command(HARD.replace('2500:2600:3600:3650', band))
    with pytest.raises(CommandError):
        normalize_command(HARD).wire_text()


def test_forged_http_writes_and_machine_credentials(secured):
    app, client = secured
    hub = app.state.hub
    hub.state.connection.connected = hub.state.connection.verified = True
    hub.protocol = {'boot':'a'*32,'last':0,'caps':set()}
    negotiate(hub)
    # Deliberately give this name an unprivileged role.
    hub.store.manage_user('superuser', role='operator', password=PASSWORD)
    body = {'command':HARD,'controller_context':hub.broker.controller_context(), 'role':'superuser'}
    for name in ('viewer','operator','admin','superuser'):
        client.headers.update({'Origin':'http://127.0.0.1:8000','X-CSRF-Token':client.get('/api/auth').json()['csrf']})
        login = client.post('/api/login',json={'name':name,'password':PASSWORD if name=='superuser' else 'test passphrase only'})
        client.headers['X-CSRF-Token'] = login.json()['csrf']
        assert client.post('/api/command',json=body).status_code in (403,422)
        assert client.post('/api/command',json={k:v for k,v in body.items() if k!='role'}).status_code == 403
        client.post('/api/logout')
    reader = hub.store.create_reader('reader')
    assert client.post('/api/command',json=body,headers={'Authorization':'Bearer '+reader}).status_code == 403
    assert not hub.broker.operations


@pytest.mark.parametrize('outcome',['v1','v2','revoke','mismatch','ordinary','ordinary_mismatch'])
def test_revision_bound_writes_preserve_or_replace_both_cutoffs(tmp_path, outcome):
    async def run():
        version = 'v2' if outcome == 'v2' else 'v1'
        hub = negotiate(verified_hub(tmp_path), version)
        s, broker = hub.state, hub.broker
        hub.store.manage_user('tech', role='superuser', password=PASSWORD)
        token = hub.store.new_session('tech')
        broker.authorize = lambda t: bool(hub.store.session(t))
        original = V2 if version=='v2' else V1
        original = original.replace('clcv=3000','clcv=2800').replace('chcv=3550','chcv=3600')
        assert s.apply(parse_telemetry_line('OK+PRMS='+original))
        soft = outcome.startswith('ordinary')
        cmd = 'SET+PRMS='+PAYLOAD if soft else HARD
        if version=='v2':
            cmd = cmd.replace('v1:', 'v2:') + ':-15:50:5:40'
        after = original.replace('rev=0','rev=1').replace('cnam=200','cnam=199').replace('dnam=250','dnam=249')
        if not soft:
            after = after.replace('clcv=2800','clcv=2500').replace('slcv=3150','slcv=2600').replace('shcv=3400','shcv=3600').replace('chcv=3600','chcv=3650')
        # Ordinary writes must validate against the actual stored cutoffs.
        if version == 'v1':
            assert broker.write_restriction('SET+PRMS='+PAYLOAD.replace('3150','2800'))
        broker.start()
        wire = []
        async def write(data, *, before_handoff=None):
            if before_handoff:
                if outcome == 'revoke':
                    hub.store.manage_user('tech',role='admin')
                before_handoff()
            wire.append(data)
            if data.startswith(b'SET+TXN1='):
                txn = broker.current['_transaction']
                assert data == f"SET+TXN1={txn['boot']},{txn['id']},{txn['key']},{txn['value']}\r\n".encode()
                assert txn['key'] == ('PRMS' if soft else 'HPRM')
                ack = acknowledgement(txn,value='1')
                assert not parse_ack(ack.replace('key=HPRM','key=PRMS') if not soft else ack.replace('key=PRMS','key=HPRM'),txn)
                broker.observe(ack)
            else:
                assert data == b'GET+PRMS\r\n'
                actual = after.replace('clcv=2500','clcv=2501').replace('clcv=2800','clcv=2801') if 'mismatch' in outcome else after
                await hub.handle_line('OK+PRMS='+actual)
        hub.transport.write = write
        op = broker.submit(cmd,'tech',token,broker.controller_context())
        await broker.queue.join()
        result = broker.operations[op['id']]
        if outcome=='revoke':
            assert result['status']=='rejected' and not wire and hub.store.session(token) is None
        elif 'mismatch' in outcome:
            assert result['status']=='uncertain' and broker.blocked and 'verified_settings' not in result
        else:
            assert result['status']=='confirmed' and result['verified_settings']==parse_telemetry_line('OK+PRMS='+after).value
            with pytest.raises(RuntimeError, match='review'):
                broker.submit(cmd,'tech',token,broker.controller_context())
            assert len(wire)==2
        await broker.stop()
    asyncio.run(run())


def test_legacy_fault_repair_and_current_role_gate(tmp_path):
    hub = prepared(verified_hub(tmp_path))
    state, broker = hub.state, hub.broker
    assert not state.profile.supports_command(HARD)
    assert state.apply(parse_telemetry_line('OK+PRMS='+V1.replace('fault=0','fault=1')))
    assert broker.write_restriction('SET+PRMS='+PAYLOAD) is None
    hub.protocol['caps'].add('txn_hprm')
    state.profile = negotiated_profile(state.profile.name,hub.protocol['caps'])
    assert 'superuser' in broker.write_restriction('SET+PRMS='+PAYLOAD)
    assert not broker.write_restriction(HARD)


def test_zero_soc_and_changed_pack_geometry_follow_reported_readiness(tmp_path):
    hub = negotiate(verified_hub(tmp_path))
    hub.protocol['caps'].update({'operate_readiness', 'operate_hold_reason', 'can2_auto_recover'})
    hub.state.profile = negotiated_profile(hub.state.profile.name, hub.protocol['caps'])
    for raw in ('OK+PCFG=cell=226,series=16,parallel=6,pack=1356,known=1', 'OK+CAPA=1356',
                'OK+PSOC=0', 'OK+SVAL=1', 'OK+SDIR=1'):
        assert hub.state.apply(parse_telemetry_line(raw))
    for ready, reason in [(False,'geometry'), (True,'ready')]:
        source = SOURCE + f',oready={int(ready)},oreason={reason},ohold=manual,orecovery=idle'
        assert hub.state.apply(parse_telemetry_line(source))
        assert bool(hub.state.operation_status()['enable_until']) is ready


def test_hard_save_requires_fresh_manual_inhibition_and_reviewed_target(tmp_path):
    from test_protection import IDLE, PENDING
    hub = negotiate(verified_hub(tmp_path))
    broker, state = hub.broker, hub.state
    hub.protocol['caps'].update({'operate_readiness', 'operate_hold_reason', 'can2_auto_recover'})
    state.profile = negotiated_profile(state.profile.name,hub.protocol['caps'])
    hub.store.manage_user('tech',role='superuser',password=PASSWORD)
    token = hub.store.new_session('tech')
    broker.authorize = lambda t: bool(hub.store.session(t))
    target = broker.controller_context()
    assert state.apply(parse_telemetry_line(IDLE))
    with pytest.raises(RuntimeError, match='context'):
        broker.submit(HARD,'tech',token,'old-connection')
    for line, reason in [(PENDING,'recovery'), (IDLE.replace('commissioned=0','commissioned=1').replace('ohold=manual','ohold=none'),'inhibit')]:
        if reason=='inhibit':
            state.apply(parse_telemetry_line('OK+OPER=1'))
        assert state.apply(parse_telemetry_line(line))
        with pytest.raises(RuntimeError, match=reason):
            broker.submit(HARD,'tech',token,target)
    hub.transport.write.assert_not_awaited()
