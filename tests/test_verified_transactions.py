"""Only mocked native I/O; no physical USB discovery or serial openings."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from bms_gui_backend.discovery import UsbIdentity
from bms_gui_backend.transactions import parse_identity, parse_ack
from server.main import create_app
from server.security import Settings

BOOT = 'a' * 32
UID = '001122aabbcc'
CAPS = {'id_nonce', 'txn_rtct', 'txn_capa', 'txn_psoc'}


def identity(nonce, boot=BOOT, last='0000000000000000', uid=UID):
    return f'OK+IDEN=nonce={nonce},model=LE_BMS_A_V2_Central,uid={uid},boot={boot},proto=2,fw=central_v2_20261011,caps=id_nonce|txn_rtct|txn_capa|txn_psoc,last={last}'


def acknowledgement(txn, status='applied', **overrides):
    fields = {**txn, 'status':status, 'ram':'na' if txn['key']=='RTCT' else 'verified', 'rtc':'verified' if txn['key']=='RTCT' else 'na', 'nvs':'na' if txn['key']=='RTCT' else 'verified', 'reason':'ok', **overrides}
    return 'OK+TXN1=' + ','.join(f'{key}={fields[key]}' for key in ('boot','id','key','status','ram','rtc','nvs','value','reason'))


class SimulatedWrite(AsyncMock):
    async def __call__(self, data, *, before_handoff=None):
        if before_handoff:
            before_handoff()
        return await super().__call__(data)


def verified_hub(tmp_path):
    app = create_app(Settings(tmp_path / 'state', command_seconds=.03))
    app.state.store.initialize()
    hub = app.state.hub
    hub.state.connection.connected = hub.state.connection.verified = True
    hub.state.connection.controller_uid = UID
    hub.state.connection.last_connected_at = '2020-01-01T00:00:00+00:00'
    hub.broker.authorize = lambda token: token == 'operator-session'
    hub.protocol = {'boot':BOOT, 'caps':set(CAPS), 'last':3}
    hub.transport.write = SimulatedWrite()
    return hub


@pytest.mark.parametrize('mutation', ['nonce','model','proto','uid','boot','last','duplicate'])
def test_handshake_rejects_malformed_or_unrelated_identity(mutation):
    nonce='1'*32
    line=identity(nonce)
    changes={'nonce':('nonce='+nonce,'nonce='+'2'*32),'model':('LE_BMS_A_V2_Central','wrong'),'proto':('proto=2','proto=1'),'uid':('uid='+UID,'uid=bad'),'boot':('boot='+BOOT,'boot=bad'),'last':('last=0000000000000000','last=bad')}
    if mutation=='duplicate':line+=',proto=2'
    else:line=line.replace(*changes[mutation])
    assert parse_identity(line, nonce) is None


@pytest.mark.parametrize('key', ['RTCT','CAPA','PSOC'])
def test_transaction_ack_requires_matching_identity_and_coherent_scopes(key):
    txn={'boot':BOOT,'id':'0000000000000004','key':key,'value':'1791230000' if key=='RTCT' else '280'}
    assert parse_ack(acknowledgement(txn),txn)
    for field,value in [('boot','b'*32),('id','0000000000000003'),('key','OTHER'),('value','999'),('status','unknown')]:
        assert parse_ack(acknowledgement(txn,**{field:value}),txn) is None
    assert parse_ack(acknowledgement(txn,nvs='unverified') if key!='RTCT' else acknowledgement(txn,rtc='unverified'),txn) is None
    if key=='RTCT':
        assert parse_ack(acknowledgement(txn,value=str(int(txn['value'])+1)),txn)
        assert parse_ack(acknowledgement(txn,value=str(int(txn['value'])+2)),txn) is None


@pytest.mark.parametrize('status', ['applied','partial','rejected'])
def test_negotiated_write_ignores_periodic_values_and_reports_scopes(tmp_path,status):
    async def scenario():
        hub=verified_hub(tmp_path);broker=hub.broker;broker.start()
        async def write(data):
            assert data.startswith(b'SET+TXN1=')
            txn=broker.current['_transaction']
            broker.observe('OK+CAPA=280')
            assert not broker.waiter.done()
            broker.observe(acknowledgement(txn,id='0000000000000003'))
            assert not broker.waiter.done()
            scopes={'ram':'unchanged','nvs':'na'} if status=='rejected' else {'nvs':'unverified'} if status=='partial' else {}
            broker.observe(acknowledgement(txn,status,**scopes))
        hub.transport.write.side_effect=write
        op=broker.submit('SET+CAPA=280', 'operator', 'operator-session', broker.controller_context())
        await broker.queue.join()
        final=broker.operations[op['id']]
        assert final['transaction']['id']=='0000000000000004'
        assert final['status']=={'applied':'confirmed','partial':'uncertain','rejected':'rejected'}[status]
        assert broker.blocked == (status=='partial')
        assert final['persistence']==('verified' if status=='applied' else 'unverified' if status=='partial' else 'na')
        assert hub.transport.write.await_count==1
        await broker.stop()
    asyncio.run(scenario())


def test_timeout_persists_quarantine_and_never_retries_write(tmp_path):
    async def scenario():
        hub=verified_hub(tmp_path);broker=hub.broker;broker.start()
        op=broker.submit('SET+PSOC=5000', 'operator', 'operator-session', broker.controller_context());await broker.queue.join()
        assert broker.operations[op['id']]['status']=='uncertain'
        assert hub.transport.write.await_count==1
        assert hub.store.metadata('write-quarantine')=='1'
        with pytest.raises(RuntimeError,match='Writes paused'):broker.submit('SET+PSOC=5000', 'operator', 'operator-session', broker.controller_context())
        await broker.stop()
    asyncio.run(scenario())


def test_unverified_no_commands_and_negotiated_missing_cap_or_exhaustion_no_write(tmp_path):
    async def scenario():
        hub=verified_hub(tmp_path);broker=hub.broker
        hub.state.connection.verified=False
        with pytest.raises(RuntimeError,match='unverified'):broker.submit('GET+CAPA','operator')
        hub.poll_capture();assert broker.queue.empty()
        hub.state.connection.verified=True;hub.protocol['caps'].remove('txn_capa')
        with pytest.raises(RuntimeError,match='no negotiated'):broker.submit('SET+CAPA=280', 'operator', 'operator-session', broker.controller_context())
        hub.protocol['caps'].add('txn_capa');hub.protocol['last']=0xffffffffffffffff
        broker.start();op=broker.submit('SET+CAPA=280', 'operator', 'operator-session', broker.controller_context());await broker.queue.join()
        assert broker.operations[op['id']]['status']=='rejected'
        assert hub.transport.write.await_count==0
        await broker.stop()
    asyncio.run(scenario())


@pytest.mark.parametrize('command,reply', [('SET+BCAP=1','OK+BCAP=START'),('SET+BCAP=0','OK+BCAP=STOP'),('SET+BCLR=1','OK+BCLR=1')])
def test_verified_central_preserves_capture_legacy_actions_and_scope(tmp_path,command,reply):
    async def scenario():
        hub=verified_hub(tmp_path);broker=hub.broker;broker.start()
        async def write(data):
            assert data== (command+'\r\n').encode()
            broker.observe(reply)
        hub.transport.write.side_effect=write
        op=broker.submit(command, 'operator', 'operator-session', broker.controller_context());await broker.queue.join()
        assert broker.operations[op['id']]['status']=='confirmed'
        if 'BCLR' in command:assert 'unchecked' in broker.operations[op['id']]['detail']
        await broker.stop()
    asyncio.run(scenario())


def test_boot_cancelled_handshake_cannot_clear_replacement_future(tmp_path):
    async def scenario():
        hub=verified_hub(tmp_path)
        hub.selected_identity=UsbIdentity(0x303A,0x1001,'00:11:22:AA:BB:CC')
        hub.protocol=None;hub.state.connection.verified=False
        entered,release=asyncio.Event(),asyncio.Event();attempts=[]
        async def write(data):
            nonce=data.decode().strip().split('=')[1];attempts.append(nonce)
            if len(attempts)==1:
                entered.set()
                try:await release.wait()
                except asyncio.CancelledError:await release.wait();raise
            else:
                await hub.handle_line(identity(nonce,boot='b'*32))
        hub.transport.write.side_effect=write
        old=hub.handshake_task=asyncio.create_task(hub.verify_controller());await entered.wait()
        hub.broker.invalidate('BOOT');hub.cancel_handshake()
        newer=hub.handshake_task=asyncio.create_task(hub.verify_controller());await asyncio.sleep(.001)
        replacement=hub.handshake_reply
        assert replacement is not None
        release.set();await asyncio.gather(old,return_exceptions=True);await newer
        assert hub.state.connection.verified and hub.protocol['boot']=='b'*32
        assert hub.store.metadata('central-identity')==hub.selected_identity.encode()
        assert hub.store.metadata('central-uid')==UID
        assert len(attempts)==2
    asyncio.run(scenario())


def test_successful_handshake_binds_usb_uid_and_persists_private_identity(tmp_path):
    async def scenario():
        hub=verified_hub(tmp_path)
        hub.selected_identity=UsbIdentity(0x303A,0x1001,'00:11:22:AA:BB:CC')
        hub.protocol=None;hub.state.connection.verified=False
        async def write(data):
            nonce=data.decode().strip().split('=')[1]
            await hub.handle_line(identity('0'*32))  # Wrong nonce never enables a command.
            assert not hub.handshake_reply.done() and not hub.state.connection.verified
            await hub.handle_line(identity(nonce,last='000000000000000f'))
        hub.transport.write.side_effect=write
        await hub.verify_controller()
        assert hub.state.connection.verified and hub.protocol['last']==15
        assert hub.store.metadata('central-reconnect')=='1'
        assert not hub.store.path.is_relative_to(__import__('pathlib').Path.cwd())
        assert all(op['command'].startswith('GET+') for op in hub.broker.operations.values())
    asyncio.run(scenario())


def test_handshake_uid_mismatch_never_persists_or_schedules_commands(tmp_path):
    async def scenario():
        hub=verified_hub(tmp_path)
        hub.selected_identity=UsbIdentity(0x303A,0x1001,'00:11:22:AA:BB:CC')
        hub.protocol=None;hub.state.connection.verified=False
        async def write(data):
            await hub.handle_line(identity(data.decode().strip().split('=')[1],uid='c'*12))
        hub.transport.write.side_effect=write
        await hub.verify_controller()
        assert not hub.state.connection.verified and not hub.protocol
        assert 'does not match' in hub.state.connection.error
        assert not hub.broker.operations and hub.store.metadata('central-identity') is None
    asyncio.run(scenario())


def test_saved_identity_restart_resolves_changed_path_and_manual_disconnect_disables_resume(tmp_path,monkeypatch):
    async def scenario():
        from bms_gui_backend.serial_transport import SerialPortInfo
        hub=verified_hub(tmp_path)
        saved=UsbIdentity(0x303A,0x1001,'00:11:22:AA:BB:CC')
        hub.store.metadata('central-identity', saved.encode());hub.store.metadata('central-uid',UID);hub.store.metadata('central-reconnect','1')
        hub.transport.connect=AsyncMock()
        monkeypatch.setattr('server.main.list_serial_ports',lambda:[SerialPortInfo('/sim/new', 'simulated', '',0x303A,0x1001,saved.serial_number)])
        await hub.resume_selected()
        assert hub.transport.resolve_port()=='/sim/new'
        assert hub.selected_uid==UID
        hub.transport.disconnect=AsyncMock()
        await hub.request_disconnect();await hub.disconnect_task
        assert hub.store.metadata('central-reconnect')=='0'
    asyncio.run(scenario())


def test_ack_cannot_finish_before_native_handoff_completes(tmp_path):
    async def scenario():
        hub=verified_hub(tmp_path);broker=hub.broker;broker.start()
        entered,release=asyncio.Event(),asyncio.Event()
        async def write(data):
            broker.observe(acknowledgement(broker.current['_transaction']))
            entered.set();await release.wait()
        hub.transport.write.side_effect=write
        op=broker.submit('SET+CAPA=280', 'operator', 'operator-session', broker.controller_context());await entered.wait()
        assert broker.operations[op['id']]['status']=='pending'
        release.set();await broker.queue.join()
        assert broker.operations[op['id']]['status']=='confirmed'
        await broker.stop()
    asyncio.run(scenario())


def test_defensive_ram_readback_failure_reports_actual_value_without_confirmation(tmp_path):
    async def scenario():
        hub=verified_hub(tmp_path);broker=hub.broker;broker.start()
        async def write(data):
            txn=broker.current['_transaction']
            broker.observe(acknowledgement(txn,'uncertain',ram='unverified',nvs='na',value='0',reason='ram_readback_failed'))
        hub.transport.write.side_effect=write
        op=broker.submit('SET+CAPA=280', 'operator', 'operator-session', broker.controller_context());await broker.queue.join()
        final=broker.operations[op['id']]
        assert final['status']=='uncertain' and broker.blocked
        assert 'value 0' in final['detail'] and 'ram_readback_failed' in final['detail']
        assert hub.store.metadata('write-quarantine')=='1'
        await broker.stop()
    asyncio.run(scenario())


def test_boot_during_correlated_handoff_never_confirms_old_scopes(tmp_path):
    async def scenario():
        hub=verified_hub(tmp_path);broker=hub.broker;broker.start()
        async def write(data):
            broker.observe(acknowledgement(broker.current['_transaction']))
            broker.invalidate('BOOT during handoff')
        hub.transport.write.side_effect=write
        op=broker.submit('SET+CAPA=280', 'operator', 'operator-session', broker.controller_context());await broker.queue.join()
        final=broker.operations[op['id']]
        assert final['status']=='uncertain' and broker.blocked
        assert 'scopes' not in final and final['persistence']=='not established'
        await broker.stop()
    asyncio.run(scenario())


@pytest.mark.parametrize('command', [
    'SET+CAPA=280', 'SET+PSOC=5000', 'SET+RTCT=1791230000',
    'SET+BCAP=1', 'SET+BCAP=0', 'SET+BCLR=1', 'SET+SDIR=0', 'SET+PCFG=314:16:6',
    'SET+OPER=0', 'SET+OPER=1', 'SET+PRMS=v2:0:3150:3400:199:150:249:200:-15:50:5:40',
])
def test_missing_and_previous_boot_context_reject_all_write_paths(tmp_path, command):
    from bms_gui_backend.profiles import negotiated_profile
    hub = verified_hub(tmp_path)
    caps = hub.protocol['caps']
    caps.update(('txn_sdir', 'txn_pcfg', 'txn_oper', 'txn_prms', 'prms_v2'))
    hub.state.profile = negotiated_profile(hub.state.profile.name, caps)
    reviewed = hub.broker.controller_context()
    hub.protocol['boot'] = 'b' * 32
    for context in (None, reviewed):
        with pytest.raises(RuntimeError, match='context'):
            hub.broker.submit(command, 'operator', 'operator-session', context)
    assert not hub.broker.operations and hub.broker.queue.empty()
    hub.transport.write.assert_not_called()


@pytest.mark.parametrize('change', ['boot', 'uid', 'logout', 'capability'])
def test_context_checked_inside_native_write_lock(tmp_path, change):
    from bms_gui_backend.serial_transport import SerialTransport
    from unittest.mock import Mock

    async def run():
        hub = verified_hub(tmp_path)
        broker = hub.broker
        transport = hub.transport
        transport.write = SerialTransport.write.__get__(transport)
        native = Mock(is_open=True)
        transport._serial = native
        await transport._write_lock.acquire()
        broker.timeout = 1
        broker.start()
        op = broker.submit('SET+CAPA=280', 'operator', 'operator-session', broker.controller_context())
        while broker.current is None:
            await asyncio.sleep(0)
        await asyncio.sleep(0)
        if change == 'logout':
            broker.authorize = lambda token: False
        elif change == 'uid':
            hub.state.connection.controller_uid = '112233445566'
        elif change == 'capability':
            hub.protocol['caps'].remove('txn_capa')
        else:
            hub.protocol['boot'] = 'b' * 32
        transport._write_lock.release()
        await broker.queue.join()
        result = broker.operations[op['id']]
        assert result['status'] == 'rejected' and result['sent_at'] is None
        native.write.assert_not_called()
        assert not broker.blocked and hub.store.metadata('write-quarantine') != '1'
        await broker.stop()
    asyncio.run(run())


def test_queued_websocket_snapshot_keeps_its_own_observations(tmp_path):
    async def run():
        hub = verified_hub(tmp_path)
        hub.clients['test'] = queue = asyncio.Queue(maxsize=1)
        await hub.handle_line('OK+VCEL=' + ','.join(['3200'] * 16))
        await hub.handle_line('OK+VFRESH=' + ','.join(['1'] * 16))
        await hub.handle_line('OK+VPCK=5120')
        snapshot = queue.get_nowait()
        previous = snapshot['updated_at']['VCEL']
        hub.state.telemetry['VCEL'][0] = 0
        hub.state.telemetry['VFRESH'][0] = False
        hub.state.updated_at['VCEL'] = 'later'
        hub.state.raw_log[-1]['line'] = 'later'
        hub.state.connection.connected = False
        hub.broker.blocked = True
        hub.broker.invalidate('disconnected')
        await hub.broadcast()
        assert snapshot['connection']['connected'] and snapshot['telemetry']['VCEL'][0] == 3200
        assert snapshot['telemetry']['VFRESH'][0] and snapshot['updated_at']['VCEL'] == previous
        assert snapshot['raw_log'][-1]['line'] == 'OK+VPCK=5120'
        assert snapshot['derived']['integration']['voltage']['value_v'] == 51.2
        assert not snapshot['command_control']['writes_paused']
        replacement = queue.get_nowait()
        assert replacement['command_control']['writes_paused'] and not replacement['connection']['connected']
        assert replacement['derived']['integration']['voltage']['value_v'] is None
    asyncio.run(run())
