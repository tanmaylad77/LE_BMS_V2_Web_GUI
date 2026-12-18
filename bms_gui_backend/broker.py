"""One serial owner; fresh observations never imply causality or persistence."""
from __future__ import annotations
import asyncio
import hashlib
from collections import OrderedDict
import re
import time
import uuid
from .protection import validate, parse_payload, MAX_REV, LEGACY_KEYS, LEGACY_TEMP_KEYS
from .commands import CommandError, normalize_command
from .profiles import CAPACITY_CAP, EXTENDED_PACK_AH, LEGACY_PACK_AH
from .transactions import WRITE_CAPS, parse_ack
from .telemetry_parser import parse_telemetry_line

class HandoffRejected(RuntimeError):
    """Preconditions failed before bytes were handed to the serial driver."""


RECONCILE_KEYS = ('BCAP', 'BORD', 'CAPA', 'PSOC', 'RCAP', 'RTCS')
RECONCILE_MAX_AGE = 60  # Monotonic receipt age; repeat reads if review takes longer.


def valid_observation(line, key, *, max_pack_ah=LEGACY_PACK_AH):
    parsed = parse_telemetry_line(line, max_pack_ah=max_pack_ah)
    if parsed.level != 'ok' or parsed.key != key:
        return False
    raw = line.partition('=')[2]
    if key in {'BDBG', 'CDBG'}:
        names = [re.split('[:=]', part, maxsplit=1)[0] for part in raw.split(',')]
        if len(names) != len(set(names)):
            return False
    if key == 'PSOC':
        if not re.fullmatch(r'[0-9]{1,9}', raw):
            return False
        return 0 <= int(raw) <= 10000
    if key in {'CAPA', 'CA10', 'RCAP'}:
        return bool(re.fullmatch(r'[0-9]{1,9}', raw))  # Parser also checks the negotiated ceiling.
    if key in LEGACY_KEYS + LEGACY_TEMP_KEYS:
        return type(parsed.value) is int and -32768 <= parsed.value <= 32767
    if key in {'SDIR', 'OPER'}:
        return type(parsed.value) is int and parsed.value in (0, 1)
    if key in {'PCFG', 'PC10', 'SOUR', 'C2DG', 'C2FL', 'PRMS'}:
        return isinstance(parsed.value, dict)
    if key in {'RTCT', 'RTCS'}:
        return True  # Parser validates complete shape and range.
    if key == 'BCAP':
        return isinstance(parsed.value, dict) and 'active' in parsed.value
    if key == 'BORD':
        fields = raw.split(',')
        return len(fields) == 16 and all(x == '-' or re.fullmatch(r'[0-9]|1[0-5]', x) for x in fields) and len([x for x in fields if x != '-']) == len(set(x for x in fields if x != '-'))
    if key == 'BDBG':
        value = parsed.value
        return set(('live', 'temp', 'volt', 'vvalid', 'vunk', 'vinv')).issubset(value) and isinstance(value['live'], list) and all(type(x) is int and 0 <= x <= 15 for x in value['live']) and all(type(value[x]) is int and value[x] >= 0 for x in ('temp', 'volt', 'vvalid', 'vunk', 'vinv'))
    if key == 'CDBG':
        value = parsed.value
        arrays = ('frames', 'accepted', 'rejected', 'session', 'current', 'sessionchg', 'instant', 'instant_frames')
        counters = ('unk', 'invalid', 'instant_invalid')
        if not set((*arrays, *counters, 'live')).issubset(value):
            return False
        if not isinstance(value['live'], list) or any(type(x) is not int or not 0 <= x <= 7 for x in value['live']):
            return False
        for name in arrays:
            items = value[name]
            if not isinstance(items, list) or len(items) != 8 or any(type(x) is not int for x in items):
                return False
            if name not in {'current', 'instant'} and any(x < 0 for x in items):
                return False
        return all(type(value[name]) is int and value[name] >= 0 for name in counters)
    return False


class Broker:
    def __init__(self, hub, store, authorize, timeout=4):
        self.hub, self.store, self.authorize, self.timeout = hub, store, authorize, timeout
        self.connection_lock = asyncio.Lock()
        self.queue = asyncio.Queue(maxsize=32)
        self.operations = OrderedDict()
        self.service_id = uuid.uuid4().hex
        self.generation = 0
        self.current = None
        self.waiter = None
        self.task = None
        self.observed = {}
        self.blocked = False
        self.transport_failure_logged = False
        self.accepting = True

    def start(self):
        self.blocked = self.store.metadata('write-quarantine') == '1'
        self.task = asyncio.create_task(self.run())

    async def stop(self):
        self.invalidate('Service stopped')
        if self.task:
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass

    def invalidate(self, reason):
        self.generation += 1
        self.transport_failure_logged = False
        self.observed.clear()
        if self.waiter and not self.waiter.done():
            self.waiter.set_result(('uncertain', reason, None))

    @property
    def max_pack_ah(self):
        connection = self.hub.state.connection
        if (getattr(self.hub, 'requires_verification', False) and connection.connected
                and connection.verified and not connection.disconnecting and self.hub.protocol
                and bool({CAPACITY_CAP, 'txn_pc10'} & self.hub.protocol['caps'])):
            return EXTENDED_PACK_AH
        return LEGACY_PACK_AH

    def write_restriction(self, command):
        if not command.startswith('SET+'):
            return None
        if command.startswith(('SET+CAPA=', 'SET+PCFG=')):
            try:
                normalize_command(command, max_pack_ah=self.max_pack_ah)
            except CommandError as exc:
                return str(exc)
        if command.startswith('SET+OPER='):
            if not (getattr(self.hub, 'requires_verification', False) and self.hub.state.connection.verified
                    and self.hub.state.profile.operation_supported and self.hub.protocol
                    and 'txn_oper' in self.hub.protocol['caps']):
                return 'Operation requires a verified controller with correlated operation support.'
            if command == 'SET+OPER=0':
                return None
        if self.blocked:
            return 'Writes paused: read current state and explicitly acknowledge the uncertain outcome.'
        if self.hub.state.profile.can2_auto_recover:
            pending = self.hub.state.operation_status()['recovery_pending']
            if pending is True:
                return 'Disable operation to cancel CAN recovery before writing settings.'
            if pending is None:
                return 'Wait for fresh operation and CAN recovery status before writing.'
        if command.startswith(('SET+PRMS=', 'SET+HPRM=')):
            proposal = parse_payload(command.partition('=')[2], hard=command.startswith('SET+HPRM='), modern_limits=self.hub.state.profile.soc_ramp)
            state = self.hub.state
            actual = state.telemetry.get('PRMS')
            if (not getattr(self.hub, 'requires_verification', False) or not self.hub.protocol
                    or state.profile.protection_profile != proposal['profile'] or 'txn_prms' not in self.hub.protocol['caps']):
                return 'This controller does not support the requested protection settings.'
            if not actual or proposal['rev'] != actual['rev'] or actual['rev'] == MAX_REV:
                return 'Read the current settings and review your changes again.'
            if (('ramp' in proposal and not state.profile.soc_ramp) or
                    ('ramp' not in proposal and actual.get('ramp') == 1)):
                return 'Taper mode has changed or is unsupported. Read the settings and review again.'
            if state.profile.hard_cutoffs_supported and actual['fault'] and command.startswith('SET+PRMS='):
                return 'A superuser must review both hard cutoffs to repair this settings fault.'
            try:
                validate({**actual, **proposal})
            except ValueError as exc:
                return str(exc)
            if not state.protection_save_until():
                return 'Read current settings and inhibit charge and discharge before saving.'
        if command == 'SET+OPER=1' and not self.hub.state.operation_status()['enable_until']:
            return 'Enable requires fresh inhibited state and ready controller inputs.'
        return None

    def connection_context(self):
        connection = self.hub.state.connection
        protocol = self.hub.protocol or {}
        selected = self.hub.selected_identity
        parts = (self.service_id, str(self.generation), connection.controller_uid or '',
                 connection.last_connected_at or '', protocol.get('boot', ''), self.hub.state.profile.name,
                 selected.encode() if selected else '', str(connection.connected), str(connection.disconnecting))
        return hashlib.sha256('|'.join(parts).encode()).hexdigest()

    def controller_context(self):
        connection = self.hub.state.connection
        if not (connection.connected and connection.verified and not connection.disconnecting and
                connection.controller_uid and connection.last_connected_at and self.hub.protocol):
            return None
        return self.connection_context()

    def protection_context(self):
        return self.controller_context() if self.hub.state.profile.protection_profile else None

    def check_target(self, context):
        if not context or context != self.controller_context():
            raise HandoffRejected("Controller context changed or missing. Refresh and review before submitting.")

    def command_authorized(self, token, command):
        if command.startswith('SET+HPRM='):
            session = self.store.session(token)
            return bool(session and session['name'] and session['role'] == 'superuser')
        return self.authorize(token)

    def submit(self, text, actor, token=None, controller_context=None):
        command = normalize_command(text, max_pack_ah=self.max_pack_ah, modern_limits=self.hub.state.profile.soc_ramp).text
        targeted = command.startswith("SET+") and getattr(self.hub, "requires_verification", False)
        if command.startswith('SET+HPRM=') and (not targeted or not self.command_authorized(token, command)):
            raise PermissionError('Superuser permission and a verified controller are required.')
        if targeted and (token is None or not self.authorize(token)):
            raise RuntimeError('Operation requires an active operator session.')
        if getattr(self.hub, "requires_verification", False):
            if not self.hub.state.profile.supports_command(command):
                raise RuntimeError("Command is unavailable on this controller profile.")
            if not self.hub.state.connection.verified:
                raise RuntimeError("Central is unverified; commands and polling are disabled.")
            if command.startswith("SET+"):
                key = command[4:].split("=")[0]
                if key in WRITE_CAPS and (not self.hub.protocol or WRITE_CAPS[key] not in self.hub.protocol["caps"]):
                    raise RuntimeError("This write has no negotiated correlated acknowledgement; disabled.")
        if not self.accepting:
            raise RuntimeError('Serial commands stopped by Disconnect; connect again before submitting commands.')
        if self.queue.full() or len([o for o in self.operations.values() if o['status'] == 'pending']) >= 32:
            raise RuntimeError('Command queue full.')
        if targeted:
            self.check_target(controller_context)
        restriction = self.write_restriction(command)
        if restriction:
            raise RuntimeError(restriction)
        op = dict(id=uuid.uuid4().hex, command=command, actor=actor, status='pending', detail='Queued', generation=self.generation, created_at=time.time(), sent_at=None, reply=None, persistence='not established')
        if targeted:
            op['controller_context'] = controller_context
        self.operations[op['id']] = op
        while len(self.operations) > 128:
            first = next(iter(self.operations))
            if self.operations[first]['status'] == 'pending':
                break
            self.operations.pop(first)
        self.queue.put_nowait((op, token))
        return dict(op)

    def suspend(self, reason):
        """Stop new handoffs immediately; the active OS write still owns its lock."""
        self.accepting = False
        self.invalidate(reason)
        while not self.queue.empty():
            op, _ = self.queue.get_nowait()
            self.finish(op, 'rejected', 'Disconnected before serial handoff.')
            self.queue.task_done()

    def finish(self, op, status, detail, reply=None):
        op.update(status=status, detail=detail, reply=reply, completed_at=time.time())
        if status == 'uncertain':
            self.blocked = True
            self.observed.clear()
            self.store.metadata('write-quarantine', '1')
        self.store.audit(op['actor'], 'command-result', op)

    def observe(self, line):
        op = self.current
        if not op or not self.waiter or self.waiter.done() or op['generation'] != self.generation or op['sent_at'] is None or time.monotonic() < op['_sent_monotonic']:
            return
        cmd = op['command']
        if op.get('_readback'):
            parsed = parse_telemetry_line(line)
            if parsed.key != 'PRMS' or parsed.level != 'ok':
                return
            expected = op['_readback']
            if parsed.value == expected and parsed.value['fault'] == 0:
                self.waiter.set_result(('confirmed', 'Settings saved and verified against controller readback.', line))
            else:
                self.waiter.set_result(('uncertain', 'Controller readback differs from the acknowledged settings.', line))
            return
        transaction = op.get('_transaction')
        if transaction:
            ack = parse_ack(line, transaction)
            if ack:
                status = 'confirmed' if ack['status'] == 'applied' else 'rejected' if ack['status'] == 'rejected' else 'uncertain'
                if ack['key'] in {'SDIR','PCFG','PC10'} and ack['status'] in {'applied','partial','uncertain'}:
                    self.hub.state.invalidate_current(ack['key'])
                if cmd == 'SET+OPER=0' and ack['status'] == 'applied':
                    # A zero received while Disable was in flight predates confirmed inhibition.
                    self.hub.state.forget('CCLA', 'DCLA')
                    if self.hub.state.profile.can2_auto_recover:
                        # OPER=0 alone cannot distinguish pending recovery from manual inhibition.
                        self.hub.state.forget('SOUR', 'OPER')
                        self.observed.pop('SOUR', None)
                        self.observed.pop('OPER', None)
                op['persistence'] = ack['nvs']
                op['scopes'] = {key: ack[key] for key in ('ram', 'rtc', 'nvs')}
                detail = f"{ack['status']}: RAM {ack['ram']}; RTC {ack['rtc']}; NVS {ack['nvs']}; value {ack['value']}; {ack['reason']}."
                if ack['nvs'] == 'verified':
                    detail += ' Immediate NVS readback verified; power-loss retention untested.'
                if ack['rtc'] == 'verified':
                    detail += ' Clock readback verified; battery retention untested.'
                self.waiter.set_result((status, detail, line))
            return
        match = None
        if cmd == 'GET+SOUR' and not self.hub.state.profile.matches_source(parse_telemetry_line(line).value):
            return
        if cmd == 'GET+PRMS':
            result = parse_telemetry_line(line)
            if result.key != 'PRMS' or result.level != 'ok' or ('ramp' in result.value) != self.hub.state.profile.soc_ramp or result.value['profile'] != self.hub.state.profile.protection_profile:
                return
        if cmd.startswith('GET+') and valid_observation(line, cmd[4:], max_pack_ah=self.max_pack_ah):
            match = ('confirmed', 'Fresh observed state; query attribution and persistence are not established.', line)
            self.observed[cmd[4:]] = time.monotonic()
        elif cmd.startswith('SET+CAPA=') and line == 'OK+CAPA=' + cmd.split('=')[1]:
            match = ('uncertain', 'Matching capacity observed; a same-key GET reply cannot be distinguished from this SET acknowledgement. RAM state observed; NVS persistence is unchecked.', line)
        elif cmd in {'SET+BCAP=1', 'SET+BCAP=0', 'SET+BCLR=1'}:
            ack = {'SET+BCAP=1': 'OK+BCAP=START', 'SET+BCAP=0': 'OK+BCAP=STOP', 'SET+BCLR=1': 'OK+BCLR=1'}[cmd]
            if line == ack:
                detail = {'SET+BCAP=1': 'Capture started; saved map unchanged.', 'SET+BCAP=0': 'Complete capture committed after checked NVS write; read saved map separately.', 'SET+BCLR=1': 'Map cleared in RAM; NVS persistence is unchecked. Read order separately.'}[cmd]
                match = ('confirmed', detail, line)
            rejection = {'SET+BCAP=1': 'ER+BCAP=Start requires all 16 live nodes and idle capture', 'SET+BCAP=0': 'ER+BCAP=Capture not saved; previous order retained'}.get(cmd)
            if rejection and line == rejection:
                match = ('rejected', line[3:], line)
        elif cmd.startswith(('SET+PSOC=', 'SET+RTCT=')):
            key, value = cmd[4:].split('=')
            expected = {int(value), int(value) + 1} if key == 'RTCT' else {int(value)}
            if valid_observation(line, key) and int(line.partition('=')[2]) in expected:
                match = ('uncertain', 'Matching state observed; periodic telemetry cannot confirm this write. Read state before further writes.', line)
            if key == 'RTCT' and line in {'ER+RTCT=invalid_epoch', 'ER+RTCT=invalid_command', 'ER+RTCT=missing'}:
                match = ('rejected', line[3:], line)
            if key == 'RTCT' and line in {'ER+RTCT=write_failed', 'ER+RTCT=readback_failed'}:
                match = ('uncertain', 'Clock write/readback failed; partial change is possible.', line)
        if cmd in {'GET+PCFG', 'GET+CAPA'} and line == f"ER+{cmd[4:]}=fractional_capacity":
            match = ('rejected', 'Whole-Ah read cannot represent this capacity. Use PC10 or CA10.', line)
        if line.startswith('ER+CODE='):
            match = ('uncertain', 'Generic device error has no command identity.', line)
        if match:
            self.waiter.set_result(match)

    def _prepare_handoff(self, op, token, key):
        if 'controller_context' in op:
            self.check_target(op['controller_context'])
            if not self.accepting or not self.command_authorized(token, op['command']):
                raise HandoffRejected("Operator session or connection expired before sending.")
            if not self.hub.state.profile.supports_command(op['command']) or (
                    key in WRITE_CAPS and WRITE_CAPS[key] not in self.hub.protocol['caps']):
                raise HandoffRejected("Write capability changed before sending.")
            reason = self.write_restriction(op['command'])
            if reason:
                raise HandoffRejected(reason)
        if key in {'OPER', 'SDIR', 'PCFG', 'PC10', 'CAPA', 'PRMS', 'HPRM'} and op['command'].startswith('SET+') and self.hub.state.profile.operation_supported:
            self.hub.state.forget('OPER', 'C2DG')
            self.observed.pop('OPER', None)
            self.observed.pop('C2DG', None)
        if key == 'OPER' and op['command'].startswith('SET+'):
            self.hub.state.forget('CCLA', 'DCLA')
        if key in {'PRMS', 'HPRM'} and op['command'].startswith('SET+'):
            current = self.hub.state.telemetry['PRMS']
            proposal = parse_payload(op['command'].partition('=')[2], hard=key == 'HPRM', modern_limits=self.hub.state.profile.soc_ramp)
            op['_expected_settings'] = {**current, **proposal, 'rev': current['rev'] + 1, 'fault': 0}
            self.hub.state.forget('PRMS')
            self.observed.pop('PRMS', None)
        op['sent_at'] = time.time()
        op['_sent_monotonic'] = time.monotonic()
        # Persist quarantine BEFORE handing off any write, covering process crash.
        if op['command'].startswith('SET+'):
            self.store.metadata('write-quarantine', '1')

    async def run(self):
        while True:
            op, token = await self.queue.get()
            try:
                async with self.connection_lock:
                    if getattr(self.hub, 'requires_verification', False) and not self.hub.state.profile.supports_command(op['command']):
                        self.finish(op, 'rejected', 'Command is unavailable on the current controller profile.')
                        continue
                    if getattr(self.hub, 'requires_verification', False) and not self.hub.state.connection.verified:
                        self.finish(op, 'rejected', 'Central verification lost before sending.')
                        continue
                    if not self.accepting or op['generation'] != self.generation or not self.hub.state.connection.connected:
                        self.finish(op, 'rejected', 'Connection changed or unavailable before sending.')
                        continue
                    if token is not None and not self.command_authorized(token, op['command']):
                        self.finish(op, 'rejected', 'Session expired, revoked or no longer authorized before sending.')
                        continue
                    if 'controller_context' in op and op['controller_context'] != self.controller_context():
                        self.finish(op, 'rejected', 'Controller changed before sending. Review the current state.')
                        continue
                    restriction = self.write_restriction(op['command'])
                    if restriction:
                        self.finish(op, 'rejected', restriction)
                        continue
                    key = op['command'][4:].partition('=')[0]
                    if op['command'].startswith('SET+') and key in WRITE_CAPS and getattr(self.hub, 'requires_verification', False):
                        key, value = op['command'][4:].split('=')
                        protocol = self.hub.protocol
                        if not protocol or key not in WRITE_CAPS or WRITE_CAPS[key] not in protocol['caps'] or protocol['last'] >= 0xffffffffffffffff:
                            self.finish(op, 'rejected', 'Write capability unavailable or transaction IDs exhausted; reconnect/reconcile required.')
                            continue
                        protocol['last'] += 1
                        transaction = dict(boot=protocol['boot'], id=f"{protocol['last']:016x}", key=key, value=value)
                        op['_transaction'] = transaction
                        op['transaction'] = dict(transaction)
                        wire = f"SET+TXN1={transaction['boot']},{transaction['id']},{key},{value}\r\n".encode()
                    else:
                        wire = normalize_command(op['command']).wire_text()
                    self.current = op
                    self.waiter = asyncio.get_running_loop().create_future()

                    try:
                        phase = 'native_write'
                        if 'controller_context' in op:
                            write = self.hub.transport.write(wire, before_handoff=lambda: self._prepare_handoff(op, token, key))
                        else:
                            self._prepare_handoff(op, token, key)
                            write = self.hub.transport.write(wire)
                        await asyncio.wait_for(write, self.timeout)
                        self.hub.state.note_tx(op['command'])
                        phase = 'response'
                        status, detail, reply = await asyncio.wait_for(self.waiter, self.timeout)
                        if key in {'PRMS', 'HPRM'} and op.get('_transaction') and status == 'confirmed' and self.generation == op['generation']:
                            op['acknowledgement'] = reply
                            op['_readback'] = op['_expected_settings']
                            self.waiter = asyncio.get_running_loop().create_future()
                            phase = 'readback_write'
                            await asyncio.wait_for(self.hub.transport.write(b'GET+PRMS\r\n'), self.timeout)
                            self.hub.state.note_tx('GET+PRMS')
                            phase = 'readback_response'
                            status, detail, reply = await asyncio.wait_for(self.waiter, self.timeout)
                            if status == 'confirmed':
                                self.observed['PRMS'] = time.monotonic()
                    except HandoffRejected as exc:
                        self.finish(op, 'rejected', str(exc))
                        continue
                    except (TimeoutError, RuntimeError, OSError) as exc:
                        reason = str(exc) or f'{phase} timeout'
                        if not self.transport_failure_logged:
                            self.store.serial_event('transport_failure', {
                                'service': self.service_id, 'generation': op['generation'],
                                'key': key, 'phase': phase, 'error': reason[:256]})
                            self.transport_failure_logged = True
                        status, detail, reply = 'uncertain', 'Outcome unknown after transport attempt: ' + reason, None
                        op.pop('scopes', None)
                        op['persistence'] = 'not established'
                    if op['generation'] != self.generation:
                        status, detail, reply = 'uncertain', 'Connection generation changed during transport handoff; outcome unknown.', None
                        op.pop('scopes', None)
                        op['persistence'] = 'not established'
                    if status == 'confirmed' and key in {'PRMS', 'HPRM'} and op.get('_readback'):
                        op['verified_settings'] = parse_telemetry_line(reply).value
                    if status == 'confirmed':
                        self.transport_failure_logged = False
                    self.finish(op, status, detail, reply)
                    if op['command'].startswith('SET+') and not self.blocked and status in {'confirmed', 'rejected'}:
                        self.store.metadata('write-quarantine', '0')
                    await self.hub.broadcast()
            except asyncio.CancelledError:
                if op['status'] == 'pending':
                    self.finish(op, 'uncertain' if op['sent_at'] else 'rejected', 'Service stopped; no automatic retry.')
                raise
            finally:
                self.current = self.waiter = None
                op.pop('_sent_monotonic', None)
                op.pop('_transaction', None)
                op.pop('_readback', None)
                op.pop('_expected_settings', None)
                self.queue.task_done()

    def acknowledge(self, actor):
        now = time.monotonic()
        required = self.hub.state.profile.reconcile_keys
        recent = all(key in self.observed and 0 <= now - self.observed[key] <= RECONCILE_MAX_AGE for key in required)
        if self.hub.state.profile.protection_profile and not self.hub.state.fresh_until('PRMS', RECONCILE_MAX_AGE):
            recent = False
        if self.hub.state.profile.operation_reads:
            state = self.hub.state.operation_status()
            if self.hub.state.profile.operation_supported and state['permission'] is None:
                recent = False
            if self.hub.state.profile.can2_diagnostics_supported and state['can2'] is None:
                recent = False
        if getattr(self.hub, "requires_verification", False) and not self.hub.state.connection.verified or not self.accepting or not self.hub.state.connection.connected or self.current or not self.queue.empty() or not recent:
            raise RuntimeError('Wait for fresh ' + '/'.join(required) + ' observations from the last 60 seconds before acknowledging.')
        self.blocked = False
        self.store.metadata('write-quarantine', '0')
        self.store.audit(actor, 'uncertainty-acknowledged', {'generation': self.generation})
