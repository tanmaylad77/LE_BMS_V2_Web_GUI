from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import queue
import threading
from unittest.mock import Mock
import pytest
from tools import windows_dashboard as dashboard


def test_native_app_identity_and_icon():
    url = dashboard.origin(8000)
    # Registered ID reported by Edge for this manifest on loopback.
    assert dashboard.app_id(url) == 'mngloiodpbedloingimookgdhhkgcblo'
    assert dashboard.app_id(dashboard.origin(8001)) != dashboard.app_id(url)
    with pytest.raises(ValueError):
        dashboard.origin(0)
    icon = dashboard.REPO / 'server/static/icons/loup-energy.ico'
    data = icon.read_bytes()
    assert data[:4] == b'\x00\x00\x01\x00'
    entries = int.from_bytes(data[4:6], 'little')
    assert {data[6+16*i] or 256 for i in range(entries)} >= {16, 32, 48, 256}


@contextmanager
def listener(manifest, state_status):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            is_manifest = self.path == '/static/manifest.json'
            assert is_manifest or self.path == '/api/state'
            self.send_response(200 if is_manifest else state_status)
            self.end_headers()
            if is_manifest:
                self.wfile.write(json.dumps(manifest).encode())

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .01})
        thread.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            thread.join()


def test_ready_backend_is_reused_and_wrong_service_refused(monkeypatch):
    run = Mock()
    monkeypatch.setattr(dashboard.subprocess, 'run', run)
    manifest = {'name': 'Loup Energy', 'id': '/', 'display': 'standalone'}
    with listener(manifest, 401) as port:
        assert dashboard.ensure_dashboard(port, 'demo') == dashboard.origin(port)
    with listener(manifest, 200) as port, pytest.raises(ValueError, match='accessible without login'):
        dashboard.ensure_dashboard(port, 'demo')
    with listener({}, 401) as port, pytest.raises(ValueError, match='Unexpected dashboard'):
        dashboard.ensure_dashboard(port, 'demo')
    assert not run.called


def test_timeout_is_not_evidence_to_start_a_second_backend(monkeypatch):
    opener = Mock()
    opener.open.side_effect = dashboard.URLError(TimeoutError('timeout'))
    monkeypatch.setattr(dashboard, 'build_opener', Mock(return_value=opener))
    run = Mock()
    monkeypatch.setattr(dashboard.subprocess, 'run', run)
    with pytest.raises(dashboard.URLError):
        dashboard.ensure_dashboard(8000, 'demo')
    assert not run.called


def test_closed_port_starts_registered_task_once(monkeypatch):
    monkeypatch.setattr(dashboard, 'dashboard_ready', Mock(side_effect=[False, False, True]))
    run = Mock()
    monkeypatch.setattr(dashboard.subprocess, 'run', run)
    monkeypatch.setattr(dashboard.subprocess, 'CREATE_NO_WINDOW', 0, raising=False)
    monkeypatch.setattr(dashboard.time, 'sleep', lambda seconds: None)
    assert dashboard.ensure_dashboard(8002, 'Custom task') == dashboard.origin(8002)
    assert run.call_count == 1
    assert run.call_args.args[0] == ['schtasks.exe', '/Run', '/TN', 'Custom task']


@pytest.mark.parametrize('existing', [True, False])
def test_register_checks_then_installs_only_if_missing(existing):
    url = dashboard.origin(8000)
    call = Mock(side_effect=([{}] if existing else [
        dashboard.ProtocolError('Unknown web-app manifest id ' + url), {}, {}]) + [{}, {'targetId': 'target'}])
    dashboard.register_app(call, url)
    methods = [args[0] for args, _ in call.call_args_list]
    assert methods.count('PWA.install') == (0 if existing else 1)
    assert methods[-2:] == ['PWA.changeAppUserSettings', 'PWA.launch']
    assert all(args[1]['manifestId'] == url for args, _ in call.call_args_list)


def test_registration_error_never_silently_creates_url_shortcut():
    call = Mock(side_effect=dashboard.ProtocolError('method unavailable'))
    with pytest.raises(dashboard.ProtocolError):
        dashboard.register_app(call, dashboard.origin(8000))
    assert call.call_count == 1
    with pytest.raises(RuntimeError, match='could not launch'):
        dashboard.register_app(Mock(return_value={}), dashboard.origin(8000))


def test_retire_only_identified_url_into_backup(tmp_path):
    url = dashboard.origin(8000)
    old = tmp_path / 'Old dashboard.url'
    old.write_text('[InternetShortcut]\nURL=http://example.test/', encoding='utf-8')
    with pytest.raises(ValueError, match='another address'):
        dashboard.retire_url(old, tmp_path, url)
    assert old.exists()
    old.write_text('[InternetShortcut]\nURL=' + url, encoding='utf-16')
    original = old.read_bytes()
    dashboard.retire_url(old, tmp_path, url)
    assert old.with_suffix('.url.bak').read_bytes() == original
    assert not old.exists()
    dashboard.retire_url(old, tmp_path, url)
    old.write_bytes(original)
    with pytest.raises(FileExistsError):
        dashboard.retire_url(old, tmp_path, url)
    assert old.exists()


def test_pipe_reader_handles_fragmented_messages_and_closure(tmp_path):
    data = b'{"event":"test"}\0' + json.dumps({'id': 1, 'text': 'a' * 70000}).encode() + b'\0'
    file = tmp_path / 'pipe'
    file.write_bytes(data)
    received = queue.Queue()
    dashboard.read_responses(file.open('rb'), received)
    assert received.get_nowait() == {'event': 'test'}
    assert len(received.get_nowait()['text']) == 70000
    assert isinstance(received.get_nowait(), EOFError)
