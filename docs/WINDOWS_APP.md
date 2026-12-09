# Install the Loup Energy Windows app

The installed app opens the dashboard in a standalone Edge window. A per-user
scheduled task runs the loopback server and owns the serial port. Closing the
window leaves the server running. Open **Loup Energy** from the Desktop or Start
menu to return to it.

## New machine

Use the Windows account that will operate the dashboard. Install Git, x64
Python 3.13 with the Python launcher, and current Microsoft Edge. Run these
commands in an interactive PowerShell window. Choose a writable clone location
outside the runtime and private state directories.

```powershell
$repo = Join-Path $env:USERPROFILE 'source\LE_BMS_V2_Web_GUI'
git clone https://github.com/tanmaylad77/LE_BMS_V2_Web_GUI.git "$repo"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$repo\tools\Setup-WindowsDashboard.ps1"
```

The execution policy option applies to this PowerShell process. Organization-managed
execution policies can take precedence.

Setup prompts for a username and passphrase only when the selected state store
has no accounts. It installs runtime dependencies in a dedicated virtual
environment, registers a limited interactive task at user logon, starts it if
needed, installs the app into a dedicated Edge profile, and creates both
shortcuts. Launch **Loup Energy** and sign in. Python 3.13.17 x64 and the
runtime versions in the [Windows constraints](../tools/windows-constraints.txt)
are the reference environment. The setup script accepts `-PythonExe` pointing
to a Python executable when `py -3.13` is unavailable.

| Option | Default or purpose |
| --- | --- |
| `-RepoPath` | Checkout containing the setup script |
| `-RuntimePath` | `%LOCALAPPDATA%\LE-BMS\runtimes\dashboard` |
| `-StatePath` | `%LOCALAPPDATA%\LE-BMS\web-state` |
| `-Port` | `8000` on `127.0.0.1`; the port forms part of the app identity |
| `-TaskName` | `LE BMS Dashboard`, in the current user's scheduled tasks |
| `-BackendOnly` | Set up and check the server without installing the app |
| `-ReplaceUrl` | Exact old Desktop `.url` to rename to `.url.bak` after installation |
| `-AdoptExistingTask` | Migrate the recognized earlier task as described below |

The state directory requires a local fixed disk with Windows ACL support. Keep
the same state directory and Windows user for existing accounts, audit history,
and device selection. For private state checks and account management see the
[Windows loopback guide](WINDOWS_LOOPBACK.md).

## Existing installation

Close the **Loup Energy** app window before running the installer. Other Edge
profiles can stay open. In a clean checkout, use `git pull --ff-only`, then rerun
setup with the same paths and port. Setup reuses working dependencies and
accounts, checks the app registration, and preserves a running backend. Static
assets take effect when the app reloads. Changes to Python server code require
a planned backend restart.

For the earlier on-demand task that runs
`%LOCALAPPDATA%\LE-BMS\launch_dashboard.py`, use the same checkout, runtime and
default state directory. Specify the exact old Internet shortcut if replacing it.

```powershell
$desktop = [Environment]::GetFolderPath('DesktopDirectory')
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$repo\tools\Setup-WindowsDashboard.ps1" -AdoptExistingTask -ReplaceUrl (Join-Path $desktop 'Loup Energy.url')
```

Migration changes the task's **next** launch to the repository launcher and
adds the per-user logon trigger. Setup checks the task's existing user, action,
working directory and single-instance policy first. The old launcher file is
preserved. A shortcut to a different origin or a conflicting app shortcut is
reported for inspection. Existing backups are preserved.

If Task Scheduler denies an update to a task originally registered with an
administrator token, open PowerShell **as administrator under the same Windows
account**. Run setup once with `-AdoptExistingTask -BackendOnly` and the same
paths. Then close the elevated window and run the desktop setup command above
in the ordinary interactive session. The dashboard task continues to run with
limited privileges.

## Launch and verify

The Desktop and Start entries call the dashboard runtime, check for the
expected manifest and anonymous HTTP 401, and start the registered task only
if the port refuses the connection. Edge then opens the installed app by its
registered ID. The browser profile lives in
`%LOCALAPPDATA%\LE-BMS\edge-profile`. A login in this profile is independent
of a login in another browser profile. The installer communicates with its own
temporary Edge process using inherited pipes. Normal launch requires no
debugging channel.

Verify that the window title is **Loup Energy**, the address bar and browser
tabs are absent, and reopening the app shows current connection status. The
server still authenticates every protected request. A disconnected app cannot
queue settings changes for later delivery. The manifest adds no service worker,
offline telemetry store or background synchronization. Microsoft Edge supports
installation without a service worker. [Microsoft Edge PWA guide](https://learn.microsoft.com/en-us/microsoft-edge/progressive-web-apps-chromium/get-started)

For launch diagnostics, run the following in PowerShell using your selected
runtime and checkout. Supply the same `--port` and `--task` when using custom values.

```powershell
$python = Join-Path $env:LOCALAPPDATA 'LE-BMS\runtimes\dashboard\Scripts\python.exe'
& $python "$repo\tools\windows_dashboard.py" ensure
Get-ScheduledTaskInfo -TaskName 'LE BMS Dashboard'
& $python "$repo\tools\windows_dashboard.py" open
```

If Edge reports that its PWA commands are unavailable, update Edge or install
interactively. Start Edge with the dedicated user-data directory and the
dashboard loopback URL, select **App available** in its address bar, and choose
**Install**. Use the installed app entry in Edge's Apps menu. [Edge installation instructions](https://learn.microsoft.com/en-us/microsoft-edge/progressive-web-apps/ux)

## Windows installation validation, 9 December 2026

At revision `9a07953`, PowerShell 5.1 resolved the checkout from a direct
`-File` invocation. A fresh virtual environment and isolated state directory
started a second loopback dashboard on a separate port with no selected controller.
Setup configured the logon trigger. The check started the isolated task on
demand. Startup after a Windows sign-out or reboot remains untested.
The production task migration preserved the running server and serial connection.
Repeating setup from the ordinary user session succeeded and produced Desktop
and Start menu entries with the Loup Energy icon.

Edge installed the app using inherited pipes. The app window reported
standalone display mode and showed the login, Dashboard and Settings pages.
Closing and reopening Edge restored the authenticated session and live telemetry.
A simulated client WebSocket loss cleared private readings and showed the
disconnection. The installed app had zero registered service workers and zero
Cache Storage entries.

The macOS suite passed 276 tests with 9 Windows-only skips. All 89 frontend
tests passed. Windows passed 280 tests with 4 POSIX-only skips at `24bce8d`,
then all 9 launcher tests at `9a07953`.

Opening the Desktop shortcut through Windows Shell launched the registered
**Loup Energy** window in the user session with debugging disabled. The app
remained open for testing. All 12 read-only checks passed over 25 authenticated
snapshots in 22.48 seconds. Eight served assets matched their committed hashes.
All 16 cells and the selected shunt stayed fresh. The controller retained
protection revision 7, its 180 A charge taper and active 200 A charge / 250 A
discharge limits. CAN error counts stayed steady and writes remained available.
Deployment required no server restart, firmware flash or controller settings write.
