import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from bms_gui_backend.commands import CommandError, normalize_command
from bms_gui_backend.integration import integration_snapshot
from bms_gui_backend.profiles import negotiated_profile
from bms_gui_backend.protection import parse_payload
from bms_gui_backend.telemetry_parser import parse_telemetry_line
from test_protection import prepared, V1, V2
from test_verified_transactions import acknowledgement, verified_hub


@pytest.mark.parametrize('version,original,temps', [('v1', V1, ''), ('v2', V2, ':-15:50:5:40')])
def test_negotiated_protection_shape_and_legacy_writes(tmp_path, version, original, temps):
    hub = prepared(verified_hub(tmp_path), version)
    broker = hub.broker
    payload = version + ':0:3150:3400:300:150:400:200' + temps
    caps = hub.protocol['caps']
    wire = original.split('cmax=')[0] + 'cmax=300,dmax=400'
    if version == 'v2':
        wire += ',dctl=' + original.split(',dctl=')[1]
    modern = 'OK+PRMS=' + wire + ',ramp=0,dsoc=1000,csoc=9000'
    assert not hub.state.apply(parse_telemetry_line(modern))
    with pytest.raises(CommandError):
        normalize_command('SET+PRMS='+payload)
    caps.add('soc_ramp')
    hub.state.profile = negotiated_profile(hub.state.profile.name, caps)
    assert hub.state.apply(parse_telemetry_line(modern))
    for proposal in (payload, payload + ':1:1:9999'):
        assert broker.write_restriction('SET+PRMS='+proposal) is None
    assert hub.state.apply(parse_telemetry_line(modern.replace('ramp=0', 'ramp=1')))
    assert broker.write_restriction('SET+PRMS='+payload)
    assert not hub.state.apply(parse_telemetry_line('OK+PRMS='+original))
    assert 'PRMS' not in hub.state.telemetry
    hard = payload.replace(':3150:3400:', ':2500:3150:3400:3650:') + ':1:1000:9000'
    assert parse_payload(hard, hard=True)['dsoc'] == 1000


@pytest.mark.parametrize('suffix', [':1:0:9000', ':1:100:10000', ':1:400:399', ':1:100:100',
                                    ':1:1000', ':2:1000:9000', ':1:1.1:9000'])
def test_invalid_ramp(suffix):
    with pytest.raises(CommandError):
        normalize_command('SET+PRMS=v1:0:3150:3400:300:299:400:399' + suffix)


def test_capacity_readback_aliases_and_machine_units(tmp_path):
    hub = verified_hub(tmp_path)
    state = hub.state
    pc10 = 'OK+PC10=cell=3141,series=16,parallel=6,pack=18846,known=1'
    assert not state.apply(parse_telemetry_line(pc10))
    state.profile = negotiated_profile(state.profile.name, {'txn_pc10'})
    assert 'PC10' in state.profile.poll_keys and 'PCFG' not in state.profile.poll_keys
    assert {'PC10','CA10'}.issubset(state.profile.reconcile_keys)
    assert not {'PCFG','CAPA'}.intersection(state.profile.reconcile_keys)
    assert state.apply(parse_telemetry_line(pc10))
    assert state.telemetry['PCFG']['cell'] == 314.1
    assert state.apply(parse_telemetry_line('OK+CA10=18846'))
    assert not state.apply(parse_telemetry_line('OK+CAPA=1884'))
    assert state.telemetry['CAPA'] == integration_snapshot(state)['capacity_ah'] == 1884.6
    assert integration_snapshot(state, datetime.now(timezone.utc)+timedelta(seconds=61))['capacity_ah'] is None
    assert not state.apply(parse_telemetry_line(pc10.replace('18846','18845')))
    assert integration_snapshot(state)['capacity_ah'] is None
    assert parse_telemetry_line('OK+CA10=100000').value == 10000
    assert parse_telemetry_line('OK+CA10=100001').level == 'warning'
    assert parse_telemetry_line('OK+PC10=cell=200,series=16,parallel=32,pack=6400,known=1').level == 'ok'
    assert parse_telemetry_line('OK+PC10=cell=201,series=16,parallel=32,pack=6432,known=1').level == 'warning'
    assert parse_telemetry_line('OK+DCLA=400').value == 400


@pytest.mark.parametrize('cell,parallel,valid', [('10',1,True), ('9',1,False), ('3141',24,True),
                                                ('20000',5,True), ('20000',6,False), ('20001',1,False),
                                                ('314.1',6,False), ('100',25,False)])
def test_pc10_write_integer_boundaries(cell, parallel, valid):
    wire = f'SET+PC10={cell}:16:{parallel}'
    if valid:
        assert normalize_command(wire).text == wire
        with pytest.raises(CommandError):
            normalize_command(wire).wire_text()
    else:
        with pytest.raises(CommandError):
            normalize_command(wire)


@pytest.mark.parametrize('verified', [True, False])
def test_settings_confirmation_compares_ramp_readback(tmp_path, verified):
    async def exercise():
        hub = prepared(verified_hub(tmp_path))
        broker = hub.broker
        hub.protocol['caps'].add('soc_ramp')
        hub.state.profile = negotiated_profile(hub.state.profile.name, hub.protocol['caps'])
        base = 'OK+PRMS='+V1.replace('cmax=200,dmax=250','cmax=300,dmax=400')
        assert hub.state.apply(parse_telemetry_line(base + ',ramp=0,dsoc=1000,csoc=9000'))
        payload = 'v1:0:3150:3400:200:150:250:200:1:1000:9200'

        async def write(data):
            if data == b'GET+PRMS\r\n':
                returned = '9200' if verified else '9000'
                await hub.handle_line(base.replace('rev=0','rev=1') + ',ramp=1,dsoc=1000,csoc=' + returned)
            else:
                txn = broker.current['_transaction']
                assert txn['value'] == payload
                broker.observe(acknowledgement(txn,value='1'))

        hub.transport.write.side_effect = write
        broker.start()
        op = broker.submit('SET+PRMS='+payload,'operator','operator-session',broker.controller_context())
        await broker.queue.join()
        result = broker.operations[op['id']]
        assert result['status'] == ('confirmed' if verified else 'uncertain')
        assert broker.blocked == (not verified)
        if verified:
            assert result['verified_settings']['csoc'] == 9200
        await broker.stop()
    asyncio.run(exercise())
