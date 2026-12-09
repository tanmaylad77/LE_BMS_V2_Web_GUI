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
    state.telemetry['SOUR']['commissioned'] = False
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
    assert client.post('/api/acknowledge',json={}).status_code==200
    assert hub.state.telemetry['SOUR']['settings_fault'] is True
    hub.state.invalidate_current('SDIR')
    assert hub.state.snapshot()['derived']['integration']['settings_fault'] is True
    assert hub.state.snapshot()['derived']['integration']['commissioned'] is False
