"""Per-user Windows dashboard task and installed Edge app launcher."""
from __future__ import annotations

import argparse
from contextlib import contextmanager, ExitStack, suppress
import hashlib
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler, Request

REPO = Path(__file__).resolve().parents[1]
TASK = 'LE BMS Dashboard'


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def origin(port):
    if not 1 <= port <= 65535:
        raise ValueError('Choose a port between 1 and 65535.')
    return f'http://127.0.0.1:{port}/'


def dashboard_ready(url):
    """Distinguish absent listener from a wrong application on this port."""
    # Winsock can take more than two seconds to return WSAECONNREFUSED.
    # A real timeout is ambiguous and must not trigger another server start.
    opener = build_opener(ProxyHandler({}), NoRedirect())
    try:
        with opener.open(Request(url + 'static/manifest.json'), timeout=5) as res:
            manifest = json.loads(res.read(32768))
        if (manifest.get('name'), manifest.get('id'), manifest.get('display')) != ('Loup Energy', '/', 'standalone'):
            raise ValueError('Unexpected dashboard manifest.')
        try:
            with opener.open(url + 'api/state', timeout=5):
                raise ValueError('Dashboard state is accessible without login.')
        except HTTPError as error:
            if error.code != 401:
                raise ValueError('Unexpected dashboard authentication response.') from error
            error.close()
        return True
    except HTTPError as error:
        error.close()
        raise ValueError('The dashboard manifest is unavailable at this port.') from error
    except URLError as error:
        if isinstance(error.reason, ConnectionRefusedError):
            return False
        raise


def ensure_dashboard(port, task):
    url = origin(port)
    if not dashboard_ready(url):
        # The registered task enforces IgnoreNew and owns the sole server process.
        subprocess.run(['schtasks.exe', '/Run', '/TN', task], check=True,
                       capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            time.sleep(.5)
            if dashboard_ready(url):
                break
        else:
            raise RuntimeError('Dashboard did not start. Check the scheduled task and state directory.')
    return url


def serve(port, state_dir):
    os.environ.update(LE_BMS_PUBLIC_URL=origin(port).rstrip('/'), LE_BMS_MODE='local',
                      LE_BMS_DATA_DIR=str(state_dir))
    os.chdir(REPO)
    sys.path.insert(0, str(REPO))
    import uvicorn
    uvicorn.run('server.main:app', host='127.0.0.1', port=port, workers=1,
                proxy_headers=False, access_log=False)


def edge_path():
    for variable in ('ProgramFiles(x86)', 'ProgramFiles', 'LOCALAPPDATA'):
        if location := os.environ.get(variable):
            browser = Path(location) / 'Microsoft/Edge/Application/msedge.exe'
            if browser.is_file():
                return browser
    raise FileNotFoundError('Install Microsoft Edge before installing the desktop app.')


class ProtocolError(RuntimeError):
    pass


def read_responses(stream, responses):
    buffer = bytearray()
    try:
        with stream:
            while chunk := os.read(stream.fileno(), 65536):
                buffer.extend(chunk)
                while (end := buffer.find(0)) >= 0:
                    if end:
                        responses.put(json.loads(buffer[:end]))
                    del buffer[:end + 1]
    except (OSError, ValueError) as error:
        responses.put(error)
    finally:
        responses.put(EOFError('Close all Loup Energy app windows before installing again.'))


@contextmanager
def browser_pipe(browser, profile):
    import msvcrt
    with ExitStack() as stack:
        # Only Chromium's two local child handles are inherited. No listening port.
        read_fd, write_fd = os.pipe()
        reader_fd, writer_fd = os.pipe()
        output = stack.enter_context(os.fdopen(write_fd, 'wb', buffering=0))
        pipe_input = os.fdopen(reader_fd, 'rb', buffering=0)
        try:
            with os.fdopen(read_fd, 'rb'), os.fdopen(writer_fd, 'wb'):
                handles = [msvcrt.get_osfhandle(fd) for fd in (read_fd, writer_fd)]
                for handle in handles:
                    os.set_handle_inheritable(handle, True)
                startup = subprocess.STARTUPINFO()
                startup.lpAttributeList = {'handle_list': handles}
                process = subprocess.Popen([
                    browser, f'--user-data-dir={profile}', '--profile-directory=Default',
                    '--no-first-run', '--no-default-browser-check', '--remote-debugging-pipe',
                    f'--remote-debugging-io-pipes={handles[0]},{handles[1]}', 'about:blank'],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    startupinfo=startup, close_fds=True)
        except BaseException:
            pipe_input.close()
            raise
        responses = queue.Queue()
        reader = threading.Thread(target=read_responses, args=(pipe_input, responses), daemon=True)
        reader.start()
        sequence = 0

        def call(method, params=None):
            nonlocal sequence
            sequence += 1
            output.write(json.dumps({'id': sequence, 'method': method, 'params': params or {}}).encode() + b'\0')
            deadline = time.monotonic() + 30
            while True:
                try:
                    response = responses.get(timeout=max(0, deadline - time.monotonic()))
                except queue.Empty:
                    raise TimeoutError(f'Edge did not answer {method}.') from None
                if isinstance(response, BaseException):
                    raise response
                if response.get('id') == sequence:
                    if 'error' in response:
                        raise ProtocolError(f"{method}: {response['error'].get('message')}")
                    return response['result']

        try:
            yield call
        finally:
            if process.poll() is None:
                with suppress(OSError, EOFError, RuntimeError):
                    call('Browser.close')
            output.close()
            try:
                process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                process.terminate()  # Only the dedicated child launched above.
                process.wait(timeout=8)
            reader.join(timeout=2)


def register_app(call, url):
    params = {'manifestId': url}
    try:
        call('PWA.getOsAppState', params)
    except ProtocolError as error:
        if 'unknown web-app manifest id' not in str(error).lower():
            raise
        call('PWA.install', {**params, 'installUrlOrBundleUrl': url})
        call('PWA.getOsAppState', params)
    call('PWA.changeAppUserSettings', {**params, 'displayMode': 'standalone'})
    if not call('PWA.launch', params).get('targetId'):
        raise RuntimeError('Edge could not launch the installed app.')


def app_id(url):
    # Chromium GenerateAppIdFromManifestId / crx_file::id_util::GenerateId.
    digest = hashlib.sha256(hashlib.sha256(url.encode()).digest()).hexdigest()[:32]
    return digest.translate(str.maketrans('0123456789abcdef', 'abcdefghijklmnop'))


def check_registration(profile, url):
    resources = profile / 'Default' / 'Web Applications' / 'Manifest Resources' / app_id(url)
    if not resources.is_dir():
        raise FileNotFoundError('Install the Loup Energy app for this Edge profile first.')


def install_shortcut(folder, port, task):
    from win32com.client import Dispatch
    shell = Dispatch('WScript.Shell')
    path = folder / 'Loup Energy.lnk'
    icon = REPO / 'server' / 'static' / 'icons' / 'loup-energy.ico'
    target = Path(sys.executable).with_name('pythonw.exe')
    arguments = subprocess.list2cmdline([str(Path(__file__).resolve()), 'open', '--port', str(port),
                                        '--task', task])
    if path.exists():
        existing = shell.CreateShortcut(str(path))
        if Path(existing.TargetPath) != target or existing.Arguments != arguments:
            raise ValueError('An existing Loup Energy shortcut has another target. Move it aside to continue.')
        if existing.IconLocation.strip('"').rsplit(',', 1)[0].strip('"') == str(icon):
            return path
    with tempfile.TemporaryDirectory(dir=folder) as temp:
        staged = Path(temp) / path.name
        link = shell.CreateShortcut(str(staged))
        link.TargetPath = str(target)
        link.Arguments = arguments
        link.WorkingDirectory = str(REPO)
        link.Description = 'Open the installed Loup Energy app'
        link.IconLocation = str(icon) + ',0'
        link.Save()
        staged.replace(path)
    return path


def retire_url(path, desktop, url):
    import configparser
    if path.suffix.lower() != '.url' or path.resolve().parent != desktop.resolve() or path.is_symlink():
        raise ValueError('Choose the old Internet shortcut on the current user’s Desktop.')
    if not path.exists():
        return
    raw = path.read_bytes()
    encoding = 'utf-16' if raw.startswith((b'\xff\xfe', b'\xfe\xff')) else 'utf-8-sig'
    shortcut = configparser.ConfigParser(interpolation=None)
    shortcut.read_string(raw.decode(encoding))
    if shortcut.get('InternetShortcut', 'URL', fallback='') not in (url, url.rstrip('/')):
        raise ValueError('The old Internet shortcut points to another address.')
    backup = path.with_suffix('.url.bak')
    if backup.exists():
        raise FileExistsError('A shortcut backup already exists. Move it aside before continuing.')
    path.rename(backup)  # Windows rename also refuses a backup created concurrently.


def desktop_action(args):
    url = ensure_dashboard(args.port, args.task)
    browser = edge_path()
    profile = Path(os.environ['LOCALAPPDATA']) / 'LE-BMS' / 'edge-profile'
    if args.action == 'install-app':
        from win32com.shell import shell, shellcon
        desktop = Path(shell.SHGetFolderPath(0, shellcon.CSIDL_DESKTOPDIRECTORY, None, 0))
        with browser_pipe(browser, profile) as call:
            register_app(call, url)
        check_registration(profile, url)
        programs = Path(shell.SHGetFolderPath(0, shellcon.CSIDL_PROGRAMS, None, 0))
        install_shortcut(programs, args.port, args.task)
        shortcut = install_shortcut(desktop, args.port, args.task)
        if args.replace_url:
            retire_url(args.replace_url, desktop, url)
        print(f'Installed desktop app: {shortcut}')
    else:
        check_registration(profile, url)
        subprocess.Popen([browser, f'--user-data-dir={profile}', '--profile-directory=Default',
                          f'--app-id={app_id(url)}'], close_fds=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    for action in ('serve', 'ensure', 'install-app', 'open'):
        command = sub.add_parser(action)
        command.add_argument('--port', type=int, default=8000)
        if action == 'serve':
            command.add_argument('--state-dir', required=True, type=Path)
        else:
            command.add_argument('--task', default=TASK)
        if action == 'install-app':
            command.add_argument('--replace-url', type=Path)
    args = parser.parse_args()
    windowless = sys.stderr is None
    if windowless:
        sys.stdout = sys.stderr = open(os.devnull, 'w')
    try:
        if args.action == 'serve':
            serve(args.port, args.state_dir)
        elif args.action == 'ensure':
            ensure_dashboard(args.port, args.task)
        else:
            desktop_action(args)
    except Exception as error:
        if args.action == 'open' and windowless:
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, str(error), 'Loup Energy', 0x10)
        else:
            print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
