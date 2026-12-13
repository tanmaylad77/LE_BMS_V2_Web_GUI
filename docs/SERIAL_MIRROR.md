# LE_BMS_COM serial RX mirror

Use this mirror when another local program needs the Central serial stream while the dashboard owns USB. Programs that need validated, timestamped measurements can use the [authenticated read-only integration API](NODE_RED_INTEGRATION.md).

## Enable a local endpoint

Run the commands with the dashboard's Python runtime and the same private `LE_BMS_DATA_DIR` as the service. The mirror is off by default. Each configuration command replaces the entire selection. Restart the dashboard service to apply it. Inspect with `python -m server.manage rx-mirror`, or disable all outputs with `python -m server.manage rx-mirror --off`.

| Host | Configuration | Consumer opens |
| --- | --- | --- |
| Windows, Linux or macOS | `python -m server.manage rx-mirror --tcp` | Raw TCP at `127.0.0.1:8766` |
| Linux or macOS | `python -m server.manage rx-mirror --pty --tcp` | `LE_BMS_COM` in the private state directory, plus loopback TCP |
| Windows with a verified virtual pair | `python -m server.manage rx-mirror --com-pair COM20 COM21 --tcp` | `COM21`, plus loopback TCP |

The COM numbers above are examples. The first belongs to the backend, the second to the consumer. Use `--tcp PORT` to choose another local port. Configure a TCP client in raw mode, with no Telnet negotiation. Up to eight local readers can subscribe independently. This optional loopback socket has no login, so any process with access to the host's loopback interface can read the raw stream. Keep it local. The existing HTTP access controls still apply to the dashboard and its command API.

The macOS/Linux service creates the `LE_BMS_COM` symlink under its private directory on verification, pointing to a raw PTY restricted to its OS user. Open the link as a raw serial reader at 115200, 8N1. One consumer at a time should read the PTY or Windows COM endpoint. Use TCP for fan-out.

## Windows COM requirements

Use an already installed, OS-approved **com0com** pair in the Windows **Ports** class with two distinct COM numbers. Configure the backend end's DSR pin as `dsr=ropen` to indicate when the consumer has the opposite end open. This lets the backend discard incoming telemetry while that port has no consumer. Use standard 115200 8N1 with flow control and baud emulation off. For integrity prefer overrun emulation off on the receiving end: driver-level overrun emulation can silently discard bytes independently of the backend. The dashboard verifies both PnP identities, their pair number and native COM mappings before opening the backend's virtual device. A physical USB adapter, mismatched pair, unknown driver or ambiguous mapping fails closed. An unavailable pair leaves loopback TCP usable. The service never installs a driver or changes Windows signing settings. [Official driver configuration](https://com0com.sourceforge.net/com0com/ReadMe.txt)

For a new Windows installation, install an approved signed package from the
[original project](https://sourceforge.net/projects/com0com/files/com0com/3.0.0.0/).
From its installation directory, create the pair with the following setup command,
then use `setupc.exe list` to obtain its assigned COM numbers:

```powershell
.\setupc.exe --silent --wait 15 install "PortName=COM#,EmuOverrun=no,dsr=ropen" "PortName=COM#,EmuOverrun=no,dsr=ropen"
.\setupc.exe list
```

Both endpoints must show healthy status in Device Manager. If the bus is
installed but its children lack a driver, an administrator can install the
included Ports-class package with `pnputil /add-driver .\comport.inf /install`.
The package publisher must be accepted through the normal Windows trust process.
Do not enable test signing or disable integrity checks. Windows versions differ
in which signed driver packages they accept; TCP remains available without one.

`LE_BMS_COM` is the mirror's logical name. A Windows program that accepts only numbered serial ports must use the configured consumer COM number. A program that supports sockets can use loopback TCP without any virtual COM driver.

## Stream and fault behavior

The backend forwards received bytes after nonce, model and USB identity verification, before text decoding, trimming or telemetry parsing. This preserves CRLF/LF, blank lines, controller replies, malformed bytes and oversized records. A read already in flight at verification is excluded. The original handshake, outbound commands and backend-generated warnings are excluded. A reader may join mid-record. Line parsers should synchronize on LF. TCP client input closes that reader; serial consumer input is discarded.

A BOOT, disconnect, verification loss or service stop ends the generation: the backend aborts existing TCP readers, withdraws the PTY and discards queued COM output. Reconnect to receive the next verified stream. Bytes already delivered into a consumer or OS receive buffer cannot be recalled. A COM consumer that stays open across a disconnect should discard any partial record and flush its input before consuming the new session. Close and reopen for a clean boundary; TCP and PTY clients receive a connection boundary directly. No historical log is replayed.

Each TCP transport has a 64 KiB application write-buffer budget; exceeding it closes that reader. PTY output uses nonblocking writes. An absent reader receives no stored history. A slow reader or partial PTY write hangs up that PTY; reopen the same link once recreated. A dedicated Windows worker uses a bounded 64 KiB queue and 100 ms write timeout. A driver error, short write or overrun stops that serial output until the next verified connection. Serial output failure does not stop TCP, Central polling or dashboard commands. Check `rx_mirror` in the authenticated dashboard `GET /api/state` for configured output availability, reader count, errors and dropped bytes. An unconfigured mirror adds no status field. Driver success reports local delivery only; this is a best-effort observational stream.

## Read-only smoke test

With Central verified, run one of these in the repository. The check waits up to ten seconds for two complete Central records, prints counts and exits. Close an existing single serial reader before testing that endpoint.

```sh
python tools/check_rx_mirror.py --tcp 8766
python tools/check_rx_mirror.py --pty
python tools/check_rx_mirror.py --com-pair COM20 COM21
```

## Validation, 13 December 2026

Implementation `ee5c938` passed 352 Python and 126 frontend tests on macOS,
including real local PTYs and sockets. Native Windows regression checks passed
20 tests with two POSIX tests skipped. Linux uses the same POSIX implementation;
a native Linux runtime was not exercised in this release.

On the Windows deployment, a signed com0com pair delivered live Central data
while the dashboard retained physical USB ownership. One serial consumer and two
TCP consumers received the same 1675 bytes concurrently. TCP consumer input
closed only that reader, other readers continued, serial input was discarded,
and reopening the serial reader returned live records. A backend-only restart
preserved the controller's firmware, enabled operation, trusted SoC and settings.
No controller SET, firmware flash or reset was performed for this feature.

Machine-specific port assignments, installer verification and deployment captures
are kept on the coordinating Mac, outside the public repository.
