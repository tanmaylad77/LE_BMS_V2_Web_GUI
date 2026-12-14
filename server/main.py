from __future__ import annotations
import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import hmac
import json
import secrets
from pathlib import Path
from typing import Any
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from bms_gui_backend.rx_mirror import MirrorConfig, RxMirror
from bms_gui_backend.discovery import UsbIdentity, bench_status, select_identity, validate_bench_config
from bms_gui_backend.transactions import parse_identity
from bms_gui_backend.broker import Broker, RECONCILE_KEYS
from bms_gui_backend.commands import CommandError, b_node_command
from bms_gui_backend.profiles import CENTRAL_V2_PROFILE, negotiated_profile
from bms_gui_backend.serial_transport import SerialTransport, list_serial_ports
from bms_gui_backend.state import BmsState
from bms_gui_backend.telemetry_parser import parse_telemetry_line
from .service_lock import service_lock
from .security import AuthStore, COOKIE, ROLES, Settings

STATIC_DIR = Path(__file__).resolve().parent / 'static'

class ConnectionTarget(BaseModel):
    connection_context: str | None = Field(default=None, max_length=64)
class ConnectRequest(ConnectionTarget):
    port: str = Field(min_length=1, max_length=256)
class ControllerTarget(BaseModel):
    controller_context: str | None = Field(default=None, max_length=64)
class CommandRequest(ControllerTarget):
    command: str = Field(max_length=128)
    protection_context: str | None = Field(default=None, max_length=64)
class BNodeActionRequest(ControllerTarget):
    action: str = Field(max_length=64)
class LoginRequest(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)

class Hub:
    def __init__(self, store):
        self.state = BmsState()
        self.clients = {}
        self.store = store
        self.mirror = RxMirror(store.settings.data_dir)
        self.broker = None
        self.disconnect_task = None
        self.requires_verification = True
        self.selected_identity = None
        self.selected_uid = None
        self.handshake_task = None
        self.handshake_reply = None
        self.protocol = None
        self.transport = SerialTransport(on_line=self.handle_line, on_status=self.handle_status, baudrate=CENTRAL_V2_PROFILE.baudrate)

    def reset(self):
        connection = self.state.connection
        self.state = BmsState()
        self.state.connection = connection
        connection.last_connected_at = datetime.now(timezone.utc).isoformat()

    def bench_config(self):
        try:
            return validate_bench_config(json.loads(self.store.metadata('bench-usb') or '{}'))
        except (ValueError, TypeError):
            return {}

    def resolve_selected(self):
        if self.selected_identity.serial_number in self.bench_config().values():
            raise RuntimeError('Known bench instrument cannot be selected as Central.')
        return self.selected_identity.resolve(list_serial_ports())

    def serial_event(self, event, **fields):
        self.store.serial_event(event, {
            "service": self.broker.service_id, "generation": self.broker.generation,
            "port": self.transport.port, "last_rx_line_utc": self.state.connection.last_line_at,
            "verified": self.state.connection.verified,
            **fields,
        })

    def cancel_handshake(self):
        self.transport.on_rx = self.transport.on_rx_end = None
        self.mirror.reset()
        self.protocol = None
        self.state.connection.verified = False
        self.state.connection.controller_uid = self.state.connection.firmware = None
        self.state.connection.verification = "unverified"
        if self.handshake_task and not self.handshake_task.done():
            self.handshake_task.cancel()

    async def verify_controller(self):
        nonce = secrets.token_hex(16)
        generation = self.broker.generation
        reply = asyncio.get_running_loop().create_future()
        self.handshake_reply = reply
        self.handshake_nonce = nonce
        self.state.connection.verification = 'checking Central'
        await self.broadcast()
        try:
            async with self.broker.connection_lock:
                await asyncio.wait_for(self.transport.write(f'GET+IDEN={nonce}\r\n'.encode()), 4)
                data = await asyncio.wait_for(reply, 4)
                if generation != self.broker.generation or not self.state.connection.connected or self.state.connection.disconnecting:
                    return
                # Native ESP32 serials expose their MAC; bind handshake UID to it.
                usb_uid = self.selected_identity.serial_number.replace(':', '').replace('-', '').lower()
                if (len(usb_uid) == 12 and all(char in '0123456789abcdef' for char in usb_uid) and usb_uid != data['uid']) or (self.selected_uid and self.selected_uid != data['uid']):
                    raise RuntimeError('Central handshake UID does not match the selected device.')
                previous_boot = self.store.metadata('central-boot')
                if previous_boot and previous_boot != data['boot']:
                    self.broker.blocked = True
                    self.store.metadata('write-quarantine', '1')
                self.store.metadata('central-boot', data['boot'])
                self.protocol = data
                # Promote only data received after verification; keep the raw diagnostic log.
                log = self.state.raw_log
                self.state = BmsState(profile=negotiated_profile(data["model"], data["caps"]), connection=self.state.connection)
                self.state.raw_log = log
                self.selected_uid = data['uid']
                self.state.connection.verified = True
                self.state.connection.verification = 'verified Central'
                self.state.connection.controller_uid = data['uid']
                self.state.connection.firmware = data['fw']
                self.transport.watch_rx = True
                self.transport.verification_timed_out = False
                self.serial_event("verified", uid=data['uid'], firmware=data['fw'],
                                  boot=data['boot'], previous_boot=previous_boot,
                                  writes_paused=self.broker.blocked)
                self.store.metadata('central-identity', self.selected_identity.encode())
                self.store.metadata('central-uid', data['uid'])
                self.store.metadata('central-reconnect', '1')
                if self.mirror.config != MirrorConfig():
                    self.mirror.activate(self.transport.port)
                    self.transport.on_rx = self.mirror.publish
                    self.transport.on_rx_end = self.mirror.reset
                self.schedule_queries()
        except (RuntimeError, OSError, TimeoutError) as exc:
            if generation == self.broker.generation:
                self.state.connection.verification = 'unverified / read-only'
                self.state.connection.error = str(exc) or 'Central handshake timed out; commands and polling disabled.'
                self.transport.verification_timed_out = isinstance(exc, TimeoutError)
                self.serial_event("verification_failed", error=self.state.connection.error)
        finally:
            if self.handshake_reply is reply:
                self.handshake_reply = None
            await self.broadcast()

    async def resume_selected(self):
        if self.store.metadata('central-reconnect') != '1':
            return
        try:
            self.selected_identity = UsbIdentity.decode(self.store.metadata('central-identity'))
            self.selected_uid = self.store.metadata('central-uid')
        except (TypeError, ValueError):
            return
        self.transport.resolve_port = self.resolve_selected
        self.transport.watch_rx = bool(self.selected_uid)
        await self.transport.connect('Selected Central USB')

    async def handle_line(self, line):
        if line.startswith('OK+IDEN='):
            data = parse_identity(line, getattr(self, 'handshake_nonce', ''))
            if data and self.handshake_reply and not self.handshake_reply.done():
                self.handshake_reply.set_result(data)
            self.state.add_raw_line('rx', line)
            await self.broadcast()
            return
        parsed = parse_telemetry_line(line, max_pack_ah=self.broker.max_pack_ah)
        if parsed.level == 'ok' and parsed.key == 'BOOT':
            self.serial_event("boot_report", **{key: parsed.value[key] for key in
                              ('count', 'reset', 'last_stage', 'last_ms') if type(parsed.value.get(key)) is int})
            self.broker.invalidate('Controller BOOT; previous attribution invalidated.')
            self.broker.blocked = True
            self.store.metadata('write-quarantine', '1')
            self.cancel_handshake()
            self.reset()
            if self.state.connection.connected:
                self.handshake_task = asyncio.create_task(self.verify_controller())
        self.state.apply(parsed)
        self.broker.observe(line)
        await self.broadcast()

    async def handle_status(self, connected, error):
        previous = self.state.connection.connected
        if previous != connected or error and error != self.state.connection.error:
            self.serial_event("port_open" if connected else "port_loss" if error else "port_closed",
                              error=error, boot=(self.protocol or {}).get('boot'))
        if connected != previous:
            self.cancel_handshake()
            self.broker.invalidate('Serial connection changed; outcome unknown.')
            self.reset()
        self.state.connection.connected = connected
        self.state.connection.port = self.transport.port
        self.state.connection.baudrate = self.transport.baudrate
        self.state.connection.error = error
        if not connected:
            self.state.connection.verification = "waiting for selected USB" if self.selected_identity else "unverified"
        if connected and not previous:
            self.handshake_task = asyncio.create_task(self.verify_controller())
        await self.broadcast()

    def schedule_queries(self):
        for key in self.state.profile.reconcile_keys:
            try:
                self.broker.submit('GET+' + key, 'service')
            except RuntimeError:
                break

    async def request_disconnect(self):
        if self.disconnect_task and not self.disconnect_task.done():
            return
        if not self.broker.accepting and not self.state.connection.connected and not self.transport.connected and not self.state.connection.error:
            return
        self.store.metadata("central-reconnect", "0")
        self.cancel_handshake()
        self.state.connection.disconnecting = True
        self.broker.suspend('Disconnect requested; pending attribution invalidated.')
        self.transport.stop_reconnecting()
        self.disconnect_task = asyncio.create_task(self.finish_disconnect())
        await self.broadcast()

    async def finish_disconnect(self):
        try:
            # Do not cancel the writer or race native write/flush. Invalidation
            # ends reply waiting; actual handoff ownership must finish first.
            async with self.broker.connection_lock:
                await self.transport.disconnect()
        except Exception as exc:
            self.state.connection.error = 'Disconnect failed: ' + str(exc)
        finally:
            self.state.connection.disconnecting = False
            await self.broadcast()

    async def snapshot(self):
        result = self.state.snapshot()
        result['command_control'] = {'writes_paused': self.broker.blocked, 'generation': self.broker.generation, 'server_polling': True, 'verified': self.state.connection.verified, 'capabilities': sorted(self.protocol['caps']) if self.protocol else [], 'measurement_revision': self.state.measurement_revision}
        result['command_control']['connection_context'] = self.broker.connection_context()
        result['command_control']['controller_context'] = self.broker.controller_context()
        result['command_control']['protection_context'] = self.broker.protection_context()
        result['selected_usb'] = json.loads(self.selected_identity.encode()) if self.selected_identity else None
        if self.mirror.config != MirrorConfig() or self.mirror.error:
            result["rx_mirror"] = self.mirror.status()
        return result

    async def broadcast(self):
        if self.clients:
            snapshot = await self.snapshot()
            for queue in tuple(self.clients.values()):
                if queue.full():
                    queue.get_nowait()
                queue.put_nowait(snapshot)

    async def poll(self):
        while True:
            await asyncio.sleep(3)
            self.poll_capture()

    def poll_capture(self):
        if self.state.connection.connected and self.state.connection.verified and not self.state.connection.disconnecting and self.broker.accepting:
            pending = {o['command'] for o in self.broker.operations.values() if o['status'] == 'pending'}
            for key in self.state.profile.poll_keys:
                if 'GET+' + key not in pending:
                    try:
                        self.broker.submit('GET+' + key, 'service')
                    except RuntimeError:
                        break


def create_app(settings=None):
    settings = settings or Settings.from_env()
    store = AuthStore(settings)
    hub = Hub(store)
    def authorized(token):
        session = store.session(token)
        return bool(session and session['name'] and ROLES.get(session['role'], -1) >= 1)
    hub.broker = Broker(hub, store, authorized, settings.command_seconds)

    @asynccontextmanager
    async def lifespan(app):
        store.initialize()
        with service_lock(settings.data_dir):
            hub.broker.start()
            poll = None
            try:
                try:
                    mirror_config = MirrorConfig(**json.loads(store.metadata('rx-mirror') or '{}'))
                    await hub.mirror.start(mirror_config)
                except (ValueError, TypeError, OSError) as exc:
                    hub.mirror.error = str(exc)
                await hub.resume_selected()
                poll = asyncio.create_task(hub.poll())
                yield
            finally:
                if poll:
                    poll.cancel()
                hub.cancel_handshake()
                await hub.broker.stop()
                if hub.handshake_task:
                    await asyncio.gather(hub.handshake_task, return_exceptions=True)
                if hub.disconnect_task:
                    await hub.disconnect_task
                await hub.transport.disconnect()
                await hub.mirror.stop()

    app = FastAPI(title='Loup Energy Battery Management', lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.hub, app.state.store, app.state.settings = hub, store, settings
    login_slots = asyncio.Semaphore(2)

    def identity(request, minimum='viewer'):
        authorization = request.headers.get('authorization')
        if authorization:
            if request.method != 'GET' or request.url.path != '/api/state' or minimum != 'viewer' or not authorization.startswith('Bearer '):
                raise HTTPException(403, 'Machine credentials allow GET /api/state only.')
            reader = store.reader(authorization[7:])
            if not reader:
                raise HTTPException(401, 'Read-only credential unavailable.')
            return reader
        session = store.session(request.cookies.get(COOKIE), touch=request.method == 'POST')
        if not session or not session['name']:
            raise HTTPException(401, 'Login required.')
        if ROLES.get(session['role'], -1) < ROLES[minimum]:
            raise HTTPException(403, 'Operator permission required.')
        return session

    @app.middleware('http')
    async def protect(request, call_next):
        if not settings.check_peer(request.scope, request.headers):
            return JSONResponse({'detail': 'Host, peer or TLS configuration rejected.'}, status_code=403)
        if request.headers.get('authorization') and (request.method != 'GET' or request.url.path != '/api/state'):
            return JSONResponse({'detail': 'Machine credentials allow GET /api/state only.'}, status_code=403)
        origin = request.headers.get('origin')
        if origin and origin != settings.origin:
            return JSONResponse({'detail': 'Origin rejected.'}, status_code=403)
        if request.method not in {'GET', 'HEAD', 'OPTIONS'}:
            session = store.session(request.cookies.get(COOKIE))
            if origin != settings.origin or not session or not hmac.compare_digest(request.headers.get('x-csrf-token', ''), session['csrf']):
                return JSONResponse({'detail': 'Origin and CSRF token required.'}, status_code=403)
            if request.headers.get('content-type', '').split(';')[0] != 'application/json':
                return JSONResponse({'detail': 'JSON required.'}, status_code=415)
        response = await call_next(request)
        response.headers['X-Content-Type-Options'] = 'nosniff'
        styles = "'self'"
        if request.url.path == '/static/loup-energy.svg' and response.headers.get('content-type', '').split(';')[0] == 'image/svg+xml':
            # Exact dark-tab media rule in the favicon. Other styles and responses use the default policy.
            styles += " 'sha256-JIfvc6fRhiguR8A0jmVSbNwBlOeXU8n2JcoJ2rT50dQ='"
        response.headers['Content-Security-Policy'] = f"default-src 'self'; script-src 'self'; style-src {styles}; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        response.headers['Referrer-Policy'] = 'same-origin'
        if request.url.path.startswith('/api/'):
            response.headers['Cache-Control'] = 'no-store'
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        return JSONResponse({'detail': 'Invalid request fields.'}, status_code=422)

    def cookie(response, token):
        response.set_cookie(COOKIE, token, max_age=settings.absolute_seconds, httponly=True, secure=settings.mode == 'lan', samesite='strict', path='/')

    def account(session):
        return {'authenticated': bool(session['name']), 'username': session['name'], 'role': session['role'], 'csrf': session['csrf'], 'setup_required': not bool(store.users())}

    app.mount('/static', StaticFiles(directory=STATIC_DIR), name='static')
    @app.get('/')
    async def index():
        return FileResponse(STATIC_DIR / 'index.html', headers={'Cache-Control': 'no-store'})
    @app.get('/api/auth')
    async def auth(request: Request):
        token = request.cookies.get(COOKIE)
        session = store.session(token)
        if not session:
            try:
                token = store.new_session()
            except ValueError:
                raise HTTPException(429, 'Session capacity reached.')
            session = store.session(token)
        response = JSONResponse(account(session))
        cookie(response, token)
        return response
    @app.post('/api/login')
    async def login(body: LoginRequest, request: Request):
        if login_slots.locked():
            raise HTTPException(429, 'Login busy; try later.')
        async with login_slots:
            # Loopback proxy users deliberately share a peer throttle. Never trust forwarded IPs.
            outcome = await asyncio.to_thread(store.login, body.name, body.password, request.client.host)
        if outcome != 'ok':
            raise HTTPException(429 if outcome == 'throttled' else 401, 'Login unavailable; check credentials or try later.')
        store.revoke(request.cookies[COOKIE])
        token = store.new_session(body.name)
        response = JSONResponse(account(store.session(token)))
        cookie(response, token)
        return response
    @app.post('/api/logout')
    async def logout(request: Request):
        session = identity(request)
        store.revoke(request.cookies[COOKIE])
        store.audit(session['name'], 'logout')
        response = JSONResponse({'authenticated': False})
        response.delete_cookie(COOKIE, path='/', secure=settings.mode == 'lan', httponly=True, samesite='strict')
        return response
    @app.get('/api/ports')
    async def ports(request: Request):
        identity(request)
        ports = await asyncio.to_thread(list_serial_ports)
        bench = await asyncio.to_thread(bench_status, ports, expected=hub.bench_config())
        return {'ports': [port.__dict__ for port in ports], 'bench_usb': bench}
    @app.get('/api/state')
    async def state(request: Request):
        principal = identity(request)
        snapshot = await hub.snapshot()
        if principal.get('machine'):
            return {'profile':{'name':snapshot['profile']['name']},
                    'connection':{k:snapshot['connection'][k] for k in ('connected', 'verified')},
                    'derived':{'integration':snapshot['derived']['integration']}}
        return snapshot
    def check_connection(body):
        if not body or body.connection_context != hub.broker.connection_context():
            raise HTTPException(409, 'Connection changed or missing. Refresh and review the selected port.')

    @app.post('/api/connect')
    async def connect(body: ConnectRequest, request: Request):
        session = identity(request, 'operator')
        check_connection(body)
        if not body.port.strip():
            raise HTTPException(400, 'Port required.')
        if hub.state.connection.disconnecting or hub.broker.connection_lock.locked() or not hub.broker.queue.empty():
            raise HTTPException(409, 'Wait for queued/in-flight operations before changing connection.')
        try:
            selected = await asyncio.to_thread(lambda: select_identity(body.port.strip(), list_serial_ports(), hub.bench_config().values()))
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(409, str(exc))
        async with hub.broker.connection_lock:
            identity(request, 'operator')
            check_connection(body)
            hub.selected_uid = hub.store.metadata('central-uid') if hub.store.metadata('central-identity') == selected.encode() else None
            hub.selected_identity = selected
            hub.transport.resolve_port = hub.resolve_selected
            hub.transport.watch_rx = bool(hub.selected_uid)
            hub.broker.accepting = True
            await hub.transport.connect(body.port.strip())
        store.audit(session['name'], 'connect', {'port': body.port.strip()})
        return await hub.snapshot()
    @app.post('/api/disconnect')
    async def disconnect(request: Request, body: ConnectionTarget | None = None):
        session = identity(request, 'operator')
        check_connection(body)
        await hub.request_disconnect()
        store.audit(session['name'], 'disconnect-requested')
        return JSONResponse(await hub.snapshot(), status_code=202)
    def submit(text, request, context=None):
        session = identity(request, 'operator')
        try:
            return JSONResponse({'operation': hub.broker.submit(text, session['name'], request.cookies[COOKIE], context)}, status_code=202)
        except PermissionError as exc:
            raise HTTPException(403, str(exc))
        except CommandError as exc:
            raise HTTPException(400, str(exc))
        except RuntimeError as exc:
            raise HTTPException(409, str(exc))
    @app.post('/api/command')
    async def command(body: CommandRequest, request: Request):
        context = body.controller_context
        if context is None and body.command.strip().upper().startswith("SET+PRMS="):
            context = body.protection_context  # Existing PRMS clients already bind their review.
        return submit(body.command, request, context)
    @app.post('/api/b-node')
    async def b_node(body: BNodeActionRequest, request: Request):
        try:
            text = b_node_command(body.action).text
        except CommandError as exc:
            raise HTTPException(400, str(exc))
        return submit(text, request, body.controller_context)
    @app.get('/api/operations/{operation_id}')
    async def operation(operation_id: str, request: Request):
        identity(request)
        op = hub.broker.operations.get(operation_id)
        if not op:
            raise HTTPException(404, 'Operation expired or unknown.')
        return {'operation': {k: v for k, v in op.items() if not k.startswith('_')}}
    @app.post('/api/reconcile')
    async def reconcile(request: Request):
        session = identity(request, 'operator')
        if not hub.broker.accepting or not hub.state.connection.connected or not hub.state.connection.verified or hub.state.connection.disconnecting:
            raise HTTPException(409, 'Connect to Central before reading recovery state.')
        if hub.broker.current or not hub.broker.queue.empty():
            raise HTTPException(409, 'Wait for current operations.')
        hub.broker.observed.clear()
        return {'operations': [hub.broker.submit('GET+' + key, session['name'], request.cookies[COOKIE]) for key in hub.state.profile.reconcile_keys]}
    @app.post('/api/acknowledge')
    async def acknowledge(request: Request, body: ControllerTarget | None = None):
        session = identity(request, 'operator')
        try:
            hub.broker.check_target(body.controller_context if body else None)
            hub.broker.acknowledge(session['name'])
        except RuntimeError as exc:
            raise HTTPException(409, str(exc))
        await hub.broadcast()
        return {'writes_paused': False}

    @app.websocket('/ws')
    async def websocket_state(ws: WebSocket):
        token = ws.cookies.get(COOKIE)
        session = store.session(token)
        if ws.headers.get('authorization') or not settings.check_peer(ws.scope, ws.headers) or ws.headers.get('origin') != settings.origin or not session or not session['name']:
            await ws.close(code=4403)
            return
        await ws.accept()
        queue = asyncio.Queue(maxsize=1)
        hub.clients[ws] = queue
        queue.put_nowait(await hub.snapshot())
        async def sender():
            while True:
                current = store.session(token)
                if not current or not current['name'] or current['role'] != session['role']:
                    await ws.close(code=4401)
                    return
                try:
                    snapshot = await asyncio.wait_for(queue.get(), 1)
                except TimeoutError:
                    continue
                current = store.session(token)
                if not current or not current['name'] or current['role'] != session['role']:
                    await ws.close(code=4401)
                    return
                await asyncio.wait_for(ws.send_json(snapshot), 1)
        async def receiver():
            while True:
                await ws.receive_text()  # No command path over WebSocket.
        tasks = [asyncio.create_task(sender()), asyncio.create_task(receiver())]
        try:
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        except TimeoutError:
            try:
                await asyncio.wait_for(ws.close(code=4408), 1)
            except (TimeoutError, RuntimeError, WebSocketDisconnect):
                pass
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            hub.clients.pop(ws, None)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
    return app

app = create_app()
hub = app.state.hub
