from conftest import identify_test_controller
import hashlib
import pytest


def test_reader_token_is_hashed_revocable_and_state_only(secured):
    app,client=secured
    store=app.state.store
    token=store.create_reader('node-red')
    headers={'Authorization':'Bearer '+token}
    response=client.get('/api/state',headers=headers)
    assert response.status_code==200 and response.headers['cache-control']=='no-store'
    assert not response.headers.get('set-cookie')
    assert set(response.json()) == {"profile","connection","derived"}
    assert set(response.json()["derived"]) == {"integration"}
    for path in ('/api/ports','/api/auth','/api/operations/unknown','/'):
        assert client.get(path,headers=headers).status_code==403
    for path in ('/api/connect','/api/command','/api/acknowledge','/api/login','/api/logout'):
        assert client.post(path,json={},headers=headers).status_code==403
    with store.db() as db:
        assert db.execute('SELECT token FROM readers').fetchone()[0]==hashlib.sha256(token.encode()).hexdigest()
        audit=' '.join(row['detail'] for row in db.execute('SELECT detail FROM audit'))
        assert token not in audit
    with pytest.raises(ValueError,match='exists'):store.create_reader('node-red')
    store.revoke_reader('node-red')
    assert client.get('/api/state',headers=headers).status_code==401
    replacement=store.create_reader('node-red')
    assert replacement!=token
    assert client.get('/api/state',headers={'Authorization':'Bearer '+replacement}).status_code==200
    assert client.get('/api/state',headers={'Authorization':'Bearer '+token}).status_code==401


def test_reader_does_not_bypass_host_origin_or_browser_authorization(secured):
    app,client=secured
    token=app.state.store.create_reader('integration')
    auth={'Authorization':'Bearer '+token}
    assert client.get('/api/state',headers={**auth,'Host':'wrong.test'}).status_code==403
    assert client.get('/api/state',headers={**auth,'Origin':'https://wrong.test'}).status_code==403
    assert client.get('/api/state',headers={'Authorization':'Bearer invalid'}).status_code==401
    assert client.get('/api/state',params={'token':token}).status_code==401
    assert client.get('/api/state').status_code==401


def test_integration_never_exports_held_or_unverified_current_as_live():
    from datetime import datetime,timezone,timedelta
    from bms_gui_backend.state import BmsState
    from bms_gui_backend.profiles import CENTRAL_V1_PROFILE
    from bms_gui_backend.telemetry_parser import parse_telemetry_line
    from bms_gui_backend.integration import integration_snapshot
    state=BmsState(profile=CENTRAL_V1_PROFILE)
    state.connection.connected=state.connection.verified=True
    for line in ('OK+SOUR=profile=v1,voltage=bq76972,current=legacy_raw,temperature=external,rtc=unsupported,soc=runtime_estimate,commissioned=1,shunt=1,cfresh=1,vfresh=1,settings_fault=0,can2=0','OK+ISHN=0,-123','OK+CFRESH=0,1','OK+IPCK=-123','OK+ICLK=0','OK+PSOC=5000','OK+SVAL=1'):
        state.apply(parse_telemetry_line(line))
    now=datetime.now(timezone.utc)
    fresh=integration_snapshot(state,now)
    assert fresh['channels'][1]['value_a']==-1.23 and fresh['current']['value_a']==-1.23
    assert fresh['soc']['quality']=='runtime_estimate'
    state.telemetry['SOUR'].update(commissioned=False, soc='untrusted')
    state.telemetry['SVAL'] = False
    measurement_only = integration_snapshot(state, now)
    assert measurement_only['current']['value_a'] == -1.23
    assert measurement_only['channels'][1]['quality'] == 'fresh'
    assert measurement_only['commissioned'] is False and not measurement_only['soc']['trusted']
    assert fresh['temperature']=={'value_c':None,'quality':'external_monitor'}
    stale=integration_snapshot(state,now+timedelta(seconds=3))
    assert stale['channels'][1]['value_a'] is None and stale['current']['quality']=='unavailable'
    state.connection.verified=False
    assert integration_snapshot(state,now)['current']['value_a'] is None
    assert not integration_snapshot(state,now)['soc']['trusted']


def test_uncommissioned_counting_v1_reports_only_fresh_controller_anchors(secured):
    from datetime import datetime, timezone, timedelta
    from bms_gui_backend.profiles import negotiated_profile
    from bms_gui_backend.telemetry_parser import parse_telemetry_line

    app, client = secured
    state = app.state.hub.state
    caps = {'source_status', 'voltage_bmic', 'current_legacy', 'temperature_external', 'legacy_counting', 'txn_psoc'}
    model = 'LE_BMS_A_V1_Central'
    state.profile = negotiated_profile(model, caps)
    state.connection.connected = state.connection.verified = True
    source = ('OK+SOUR=profile=v1,voltage=bq76972,current=legacy_raw,temperature=external,rtc=unsupported,'
              'soc=runtime_estimate,commissioned=0,shunt=3,cfresh=1,vfresh=1,settings_fault=0,can2=0')
    token = app.state.store.create_reader('soc-test')

    def report(line):
        state.apply(parse_telemetry_line(line))

    def estimate():
        result = client.get('/api/state', headers={'Authorization': 'Bearer ' + token})
        assert result.status_code == 200
        return result.json()['derived']['integration']

    report(source)
    report('OK+SVAL=1')
    for wire, percent in ((0, 0), (5234, 52.34), (10000, 100)):
        report(f'OK+PSOC={wire}')
        data = estimate()
        assert data['commissioned'] is False
        assert data['soc']['value_percent'] == percent
        assert data['soc']['quality'] == 'runtime_estimate' and data['soc']['trusted'] is True
    for invalid in ('OK+SVAL=0', 'OK+SVAL=invalid', source.replace('soc=runtime_estimate', 'soc=untrusted'),
                    source.replace('settings_fault=0', 'settings_fault=1'), source.replace('cfresh=1', 'cfresh=0'),
                    source.replace('cfresh=1', 'cfresh=invalid'), source.replace('shunt=3', 'shunt=unknown')):
        report(invalid)
        assert estimate()['soc']['trusted'] is False
        report('OK+SVAL=1')
        report(source)
    for key in ('SOUR', 'SVAL', 'PSOC'):
        receipt = state.updated_at[key]
        state.updated_at[key] = (datetime.now(timezone.utc) - timedelta(seconds=10)).isoformat()
        assert estimate()['soc']['trusted'] is False
        state.updated_at[key] = receipt
    for wire in (-1, 10001):
        report(f'OK+PSOC={wire}')
        assert estimate()['soc']['value_percent'] is None
    report('OK+PSOC=10000')
    for missing in ('legacy_counting', 'txn_psoc'):
        state.profile = negotiated_profile(model, caps - {missing})
        assert estimate()['soc']['quality'] == 'untrusted'


@pytest.mark.parametrize('scenario', ['stale_vfresh','false_cfresh','future_receipt','missing_ipck','reconnect','disconnecting'])
def test_machine_measurement_quality_fails_closed(scenario):
    from datetime import datetime,timezone,timedelta
    from bms_gui_backend.state import BmsState
    from bms_gui_backend.telemetry_parser import parse_telemetry_line
    from bms_gui_backend.integration import integration_snapshot
    state=BmsState();state.connection.connected=state.connection.verified=True
    for line in ('OK+VCEL='+','.join(['3300']*16),'OK+VFRESH='+','.join(['1']*16),'OK+VPCK=5280','OK+ISHN=123','OK+CFRESH=1','OK+IPCK=123','OK+ICLK=0'):
        state.apply(parse_telemetry_line(line))
    now=datetime.now(timezone.utc)
    assert integration_snapshot(state,now)['voltage']['quality']=='fresh'
    assert integration_snapshot(state,now)['current']['quality']=='fresh'
    if scenario=='stale_vfresh':state.updated_at['VFRESH']=(now-timedelta(seconds=3)).isoformat()
    if scenario=='false_cfresh':state.telemetry['CFRESH']=[False]
    if scenario=='future_receipt':state.updated_at['IPCK']=(now+timedelta(seconds=3)).isoformat()
    if scenario=='missing_ipck':state.telemetry.pop('IPCK')
    if scenario=='reconnect':state.connection.last_connected_at=(now+timedelta(seconds=1)).isoformat()
    if scenario=='disconnecting':state.connection.disconnecting=True
    data=integration_snapshot(state,now)
    assert data['schema_version']==1
    if scenario in {'stale_vfresh','reconnect','disconnecting'}:
        assert data['voltage']['value_v'] is None
    if scenario!='stale_vfresh':
        assert data['current']['value_a'] is None
        assert data['current']['valid_until'] is None


def test_reader_does_not_allow_machine_header_on_websocket(operator_client):
    from starlette.websockets import WebSocketDisconnect
    app,client=operator_client
    token=app.state.store.create_reader('no-websocket')
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect('/ws',headers={'Origin':'http://127.0.0.1:8000','Authorization':'Bearer '+token}):
            pytest.fail('Read-only credential must not authorize WebSocket.')


def test_settings_fault_does_not_report_commissioned_current_or_trusted_soc():
    from bms_gui_backend.state import BmsState
    from bms_gui_backend.profiles import negotiated_profile
    from bms_gui_backend.telemetry_parser import parse_telemetry_line
    p=negotiated_profile('LE_BMS_A_V2_Central',{'id_nonce','source_status'})
    state=BmsState(profile=p);state.connection.connected=state.connection.verified=True
    for line in ('OK+SOUR=profile=v2,voltage=b_nodes,current=cumulative,temperature=b_nodes,rtc=ds3231,soc=cumulative,commissioned=1,shunt=0,cfresh=1,vfresh=1,settings_fault=1,can2=1','OK+ISHN=123','OK+CFRESH=1','OK+IPCK=123','OK+ICLK=0','OK+PSOC=5000','OK+SVAL=1'):
        state.apply(parse_telemetry_line(line))
    integration=state.snapshot()['derived']['integration']
    assert integration['settings_fault'] is True and integration['commissioned'] is False
    assert integration['current']['value_a'] is None and integration['channels'][0]['value_a'] is None
    assert integration['soc']['trusted'] is False and integration['soc']['quality']=='untrusted'


def test_settings_fault_is_not_cleared_by_transaction_acknowledgement_or_cache_reset(operator_client):
    from datetime import datetime,timezone
    from bms_gui_backend.profiles import negotiated_profile
    from bms_gui_backend.telemetry_parser import parse_telemetry_line
    app,client=operator_client;hub=app.state.hub
    hub.state.profile=negotiated_profile('LE_BMS_A_V2_Central',{'id_nonce','source_status'})
    hub.state.connection.connected=hub.state.connection.verified=True
    line='OK+SOUR=profile=v2,voltage=b_nodes,current=cumulative,temperature=b_nodes,rtc=ds3231,soc=untrusted,commissioned=0,shunt=0,cfresh=0,vfresh=1,settings_fault=1,can2=0'
    hub.state.apply(parse_telemetry_line(line))
    hub.broker.blocked=True
    import time
    hub.broker.observed.update({key:time.monotonic() for key in hub.state.profile.reconcile_keys})
    assert client.post('/api/acknowledge',json=identify_test_controller(app.state.hub)).status_code==200
    assert hub.state.telemetry['SOUR']['settings_fault'] is True
    hub.state.invalidate_current('SDIR')
    assert hub.state.snapshot()['derived']['integration']['settings_fault'] is True
    assert hub.state.snapshot()['derived']['integration']['commissioned'] is False


def test_v2_signed_power_and_soc_while_inhibited():
    from datetime import datetime, timezone, timedelta
    from bms_gui_backend.integration import integration_snapshot
    from bms_gui_backend.profiles import negotiated_profile
    from bms_gui_backend.state import BmsState
    from bms_gui_backend.telemetry_parser import parse_telemetry_line
    state = BmsState(profile=negotiated_profile('LE_BMS_A_V2_Central', {'source_status'}))
    state.connection.connected = state.connection.verified = True
    source = ('OK+SOUR=profile=v2,voltage=b_nodes,current=cumulative,temperature=b_nodes,rtc=ds3231,'
              'soc=cumulative,commissioned=0,shunt=0,cfresh=1,vfresh=1,settings_fault=0,can2=1')
    for line in (source, 'OK+PSOC=5012', 'OK+SVAL=1', 'OK+VCEL='+','.join(['3300']*16),
                 'OK+VFRESH='+','.join(['1']*16), 'OK+VPCK=5280', 'OK+CFRESH=1', 'OK+ICLK=0'):
        state.apply(parse_telemetry_line(line))
    for centiamps, watts in ((-123,-64),(0,0),(123,64)):
        for key in ('ISHN','IPCK'):
            state.apply(parse_telemetry_line(f'OK+{key}={centiamps}'))
        result = integration_snapshot(state)
        assert result['current']['value_a'] == centiamps / 100 and result['power']['value_w'] == watts
        assert result['power']['valid_until'] == min(result[k]['valid_until'] for k in ('voltage', 'current'))
        assert result['soc']['quality'] == 'trusted_cumulative' and result['soc']['trusted']
        assert result['commissioned'] is False
    state.apply(parse_telemetry_line('OK+VPCK=4950'))  # Partial incoming sum precedes new flags.
    assert integration_snapshot(state)['power']['value_w'] is None
    now = datetime.now(timezone.utc)
    assert not integration_snapshot(state, now + timedelta(seconds=7))['soc']['trusted']
    state.apply(parse_telemetry_line('OK+SVAL=0'))
    assert integration_snapshot(state)['soc']['quality'] == 'untrusted'
