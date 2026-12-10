"""Profile policy scaffolding; no provisional V1 wire fields or model accepted."""
from conftest import identify_test_controller
from dataclasses import replace
import time
import pytest
from bms_gui_backend.profiles import CENTRAL_V2_PROFILE
from bms_gui_backend.transactions import parse_identity


def test_v2_features_and_recovery_remain_unchanged():
    assert CENTRAL_V2_PROFILE.reconcile_keys == ('BCAP','BORD','CAPA','PSOC','RCAP','RTCS')
    assert CENTRAL_V2_PROFILE.poll_keys == ('BCAP','BORD','BDBG')
    assert CENTRAL_V2_PROFILE.supports_command('SET+BCAP=1')
    assert CENTRAL_V2_PROFILE.supports_command('SET+RTCT=1791230000')


def test_absent_capture_and_clock_have_no_queries_or_unsupported_writes(operator_client):
    app, client = operator_client
    hub=app.state.hub
    hub.state.profile=replace(CENTRAL_V2_PROFILE,capture_supported=False,rtc_supported=False,temperature_source='external')
    hub.state.connection.connected=hub.state.connection.verified=True
    hub.broker.blocked=True
    assert hub.state.profile.reconcile_keys==('CAPA','PSOC','RCAP')
    assert hub.state.profile.poll_keys==()
    hub.poll_capture();assert hub.broker.queue.empty()
    for command in ('SET+BCAP=1','SET+BCLR=1','GET+BORD','GET+RTCS','SET+RTCT=1791230000'):
        assert client.post('/api/command',json={'command':command}).status_code==409
    hub.broker.observed.update({key:time.monotonic() for key in hub.state.profile.reconcile_keys})
    assert client.post('/api/acknowledge',json=identify_test_controller(app.state.hub)).status_code==200
    assert not hub.broker.blocked


V1_CAPS={'id_nonce','txn_capa','txn_psoc','source_status','voltage_bmic','current_legacy','temperature_external','rtc_unsupported','experimental'}
SOUR='profile=v1,voltage=bq76972,current=legacy_raw,temperature=external,rtc=unsupported,soc=untrusted,commissioned=0,shunt=unknown,cfresh=0,vfresh=0,settings_fault=0,can2=0'


def test_v1_identity_is_explicit_and_requires_source_capabilities():
    from bms_gui_backend.profiles import negotiated_profile
    nonce='1'*32
    line=f'OK+IDEN=nonce={nonce},model=LE_BMS_A_V1_Central,uid=001122aabbcc,boot={"a"*32},proto=2,fw=v1_test,caps={"|".join(sorted(V1_CAPS))},last={"0"*16}'
    parsed=parse_identity(line,nonce)
    assert parsed and negotiated_profile(parsed['model'],parsed['caps']).current_source=='legacy_raw_host'
    assert parse_identity(line.replace('LE_BMS_A_V1_Central','LE_BMS_A_Unknown'),nonce) is None
    assert parse_identity(line.replace('|voltage_bmic',''),nonce) is None
    assert negotiated_profile('LE_BMS_A_V2_Central',{'id_nonce','txn_rtct','txn_capa','txn_psoc'}).capture_supported


def test_v1_source_status_is_strict_and_not_cumulative_or_fake_temperature():
    from bms_gui_backend.profiles import negotiated_profile
    from bms_gui_backend.state import BmsState
    from bms_gui_backend.telemetry_parser import parse_telemetry_line
    state=BmsState(profile=negotiated_profile('LE_BMS_A_V1_Central',V1_CAPS))
    assert state.apply(parse_telemetry_line('OK+SOUR='+SOUR))
    receipt=state.updated_at['SOUR']
    for value in (SOUR+',cfresh=1',SOUR.replace('cfresh=0','cfresh=2'),SOUR.replace('shunt=unknown','shunt=8'),SOUR.replace('current=legacy_raw','current=garbage')):
        assert parse_telemetry_line('OK+SOUR='+value).level=='warning'
        assert not state.apply(parse_telemetry_line('OK+SOUR='+value))
    assert state.updated_at['SOUR']==receipt
    state.apply(parse_telemetry_line('OK+ISHN=0,1234'))
    state.apply(parse_telemetry_line('OK+CFRESH=0,1'))
    shunt=state.snapshot()['derived']['shunts'][1]
    assert shunt['raw_amps']==12.34 and shunt['raw_fresh']
    assert 'cumulative_amps' not in shunt
    assert not state.apply(parse_telemetry_line('OK+TEMP='+','.join(['0']*384)))
    assert 'TEMP' not in state.telemetry


def test_v1_startup_polling_and_reconcile_only_supported_keys(operator_client):
    from bms_gui_backend.profiles import negotiated_profile
    from unittest.mock import Mock
    app,client=operator_client;hub=app.state.hub
    hub.state.profile=negotiated_profile('LE_BMS_A_V1_Central',V1_CAPS)
    hub.state.connection.connected=hub.state.connection.verified=True
    original=hub.broker.submit
    hub.broker.submit=Mock(return_value={})
    hub.schedule_queries();hub.poll_capture()
    assert [call.args[0] for call in hub.broker.submit.call_args_list]==['GET+CAPA','GET+PSOC','GET+RCAP','GET+SOUR']
    hub.broker.submit=original
    for command in ('GET+BCAP','SET+BCLR=1','GET+RTCS','GET+CDBG'):
        assert client.post('/api/command',json={'command':command}).status_code==409
    hub.broker.blocked=True
    hub.broker.observed.update({key:time.monotonic() for key in hub.state.profile.reconcile_keys})
    assert client.post('/api/acknowledge',json=identify_test_controller(app.state.hub)).status_code==200


def test_victron_default_is_negotiated_metadata_and_never_measured_temperature():
    from bms_gui_backend.profiles import negotiated_profile
    from bms_gui_backend.state import BmsState
    p=negotiated_profile('LE_BMS_A_V1_Central',V1_CAPS|{'victron_temp_default_10c'})
    state=BmsState(profile=p)
    data=state.snapshot()
    assert data['profile']['features']['victron_temperature_default_c']==10
    assert data['derived']['integration']['victron_temperature']=={'value_c':10,'quality':'configured_default','measured':False}
    assert data['derived']['integration']['temperature']['value_c'] is None
    assert 'TEMP' not in data['telemetry'] and 'TCHT' not in data['telemetry']
    assert negotiated_profile('LE_BMS_A_V2_Central',V1_CAPS|{'victron_temp_default_10c'}).victron_temperature_default_c is None


@pytest.mark.parametrize('profile,voltage,current,temp,rtc,soc', [('v1','bq76972','legacy_raw','external','unsupported','runtime_estimate'),('v2','b_nodes','cumulative','b_nodes','ds3231','cumulative')])
def test_final_firmware_source_literals_and_fault_contract(profile,voltage,current,temp,rtc,soc):
    from bms_gui_backend.telemetry_parser import parse_telemetry_line
    line=f'OK+SOUR=profile={profile},voltage={voltage},current={current},temperature={temp},rtc={rtc},soc={soc},commissioned=1,shunt=0,cfresh=1,vfresh=1,settings_fault=0,can2=1'
    parsed=parse_telemetry_line(line)
    assert parsed.level=='ok' and parsed.value['settings_fault'] is False
    assert parse_telemetry_line(line.replace('settings_fault=0','settings_fault=1')).value['settings_fault'] is True
    assert parse_telemetry_line(line.replace('settings_fault=0','settings_fault=2')).level=='warning'
    assert parse_telemetry_line(line.replace(',settings_fault=0','')).value['settings_fault'] is None
