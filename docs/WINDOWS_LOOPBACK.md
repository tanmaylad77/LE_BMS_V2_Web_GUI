# Windows loopback dashboard

For the standalone desktop app and automatic logon task, follow the
[Windows app installer](WINDOWS_APP.md). The commands below run a foreground
server for manual installations. Use one startup method per state directory.

Run the commands below from the GUI checkout in PowerShell, using the same
Windows user for account management and the dashboard. A normal user with
access to the selected COM port is sufficient. Python 3.13 x64 is the target
runtime. The Windows-only pywin32 dependency creates and checks native file ACLs.

```powershell
py -3.13 -m venv .venv-web
$python = '.\.venv-web\Scripts\python.exe'
& $python -m pip install -r requirements.txt
$env:LE_BMS_MODE = 'local'
$env:LE_BMS_PUBLIC_URL = 'http://127.0.0.1:8000'
$env:LE_BMS_DATA_DIR = Join-Path $env:LOCALAPPDATA 'le-bms-web'
& $python -m server.manage create-admin owner
& $python -m uvicorn server.main:app --host 127.0.0.1 --port 8000 --workers 1 --no-proxy-headers
```

Create the account once and enter its passphrase at the local prompts. Subsequent
launches use the same directory and skip `create-admin`. Open
`http://127.0.0.1:8000` in a browser on the Windows computer. To view it over
an existing SSH connection, use `ssh -N -L 127.0.0.1:8000:127.0.0.1:8000 user@host`
on the client, then open the same loopback URL there. This keeps the HTTP Host,
Origin, session cookie and WebSocket origin consistent.

Use a new dedicated directory on a local fixed disk with Windows ACL support.
The CLI creates the directory and persistent files with explicit ownership and
a protected ACL for the account and Local System. SQLite sidecars inherit the
private directory permissions. Startup checks ownership, effective grants,
reparse points and file link counts. If an existing directory fails validation,
inspect its owner and permissions before using it. Choose a new directory for a
fresh installation. Existing accounts and device selections belong to their
original directory. The lock permits one server process per state directory
and releases when the process exits.

## Windows acceptance checks

From the configured environment, run the host suite before opening the port.

```powershell
& $python -m pip install pytest httpx
& $python -m pytest -q tests/test_platform_storage.py tests/test_discovery.py
& $python -m pytest -q
& $python -m serial.tools.list_ports -v
```

The platform tests exercise contention between separate processes, reacquisition
after release, broad ACL rejection, directory junction rejection and hard-link
rejection. POSIX-only cases skip on Windows. Node.js 18+ enables frontend tests.
Port enumeration reads metadata. For a native Central, check USB VID:PID
`303A:1001` and a unique device serial. A COM number can change. A generated
composite-interface instance ID containing `&` is ineligible. Non-serial bench
instrument presence on Windows may show **unknown**.

With the service running, verify the following from another PowerShell console.

```powershell
(Invoke-WebRequest -UseBasicParsing http://127.0.0.1:8000/).StatusCode
curl.exe -s -o NUL -w "%{http_code}" http://127.0.0.1:8000/api/state
```

The page should return 200 and unauthenticated state should return 401. Log in
and scan. After selecting the intended COM candidate, check the verified model
and telemetry. If verification fails, use the connection status for diagnosis.
On experimental V1, commissioning may still be pending and current unavailable.

On Windows the dashboard requests inactive DTR and RTS before opening the port.
For a reconnect check, compare the boot IDs from the verified `OK+IDEN` replies
before and after reconnect. A stable boot ID and continuing telemetry establish
continuity across that reconnect. A new boot ID or `OK+BOOT` pauses writes and
requires operator review. The driver may briefly change control lines during
open independently of the requested settings. [pySerial open semantics](https://pyserial.readthedocs.io/en/latest/pyserial_api.html#serial.Serial.open)

## Validation on 9 December 2026

An isolated Windows hardware check at revision `2b8712b` verified an experimental
V1 Central by nonce handshake. After the operator reviewed six confirmed state
reads and acknowledged the write pause, the dashboard disconnected and
reconnected. The controller returned the same boot ID, telemetry resumed and
writes remained unpaused. The test issued no controller settings writes.

All 16 cell voltages were fresh. Central reported 1,884 Ah pack capacity and
zero charge and discharge current limits. The dashboard identified 10°C as the
configured Victron temperature. The Cerbo was disconnected during the test.
Authenticated HTTP and WebSocket checks passed, including rejection of anonymous
state access, a request that failed CSRF validation and an unsupported V1
command. Visual browser inspection was unavailable.

The host suite passed 203 tests on Windows with 4 POSIX-specific skips, and
198 tests on macOS with 9 Windows-specific skips.
