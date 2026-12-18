# Loup Energy battery management dashboard

Local dashboard for explicitly verified Central V1/V2 profiles at 115200 baud. V2 uses B-node voltage/temperature and cumulative-current nodes. Experimental V1 uses onboard BMIC voltage, legacy raw-shunt host integration and external temperature monitoring. Unknown models remain unverified. V1 is not pack-qualified merely because the dashboard can display it.

The **Settings** page shows controller protection limits, pack geometry, current direction and state of charge. On supported firmware, operators can select voltage or state-of-charge taper, review current limits up to 300 A charge and 400 A discharge, and enter cell capacity in 0.1 Ah steps. A local-owner provisioned superuser can also change both hard cell-voltage cutoffs on firmware advertising `txn_hprm`. [Settings guide](docs/SETTINGS.md)

Documentation: [index](docs/INDEX.md), [access and command handling](docs/ACCESS_AND_COMMANDS.md). Detailed commissioning evidence is retained locally, outside public Git history.

The Pack badge shows **Charging**, **Discharging** or **Idle** when the controller’s status agrees with fresh pack current. It shows **Unavailable** on loss of verification, a current fault, a stale reading or a disagreement between reports.

The Pack badge uses a static colour and text label. The 16 px SoC bar shows the reported fill percentage. A highlight travels across the filled area to the right while charging and to the left while discharging. It runs in Remote Desktop when both the direction and SoC are fresh and trusted, and stops at idle or when either reading loses validity. After login the dashboard fades from transparent to fully visible over one second using opacity alone. A later tab enters from the right and an earlier tab enters from the left, travelling 16 px over 160 ms. Selecting the current tab leaves the page in place. Both transitions run in Remote Desktop sessions, including when Windows requests reduced motion.

The Dashboard cell voltage chart spans 2.9–3.7 V in 0.1 V steps. An arrow at either edge marks an out-of-range reading, and the caption gives its cell number and measured voltage.

The Dashboard shunt plot uses a fixed ±400 A scale with `soc_ramp` firmware and ±300 A on earlier controllers. Each fresh stream report briefly highlights the live channels, including equal-valued readings. Reduced-motion preferences suppress the pulse. A cap marks each measured value, dashed marks indicate held readings, and **n/a** identifies unavailable channels. Values beyond the scale retain their numeric labels at the chart edge.

In **Debug → Serial Log**, scroll up to pause following new entries. **Jump to latest** or scrolling to the bottom resumes following. The paused pane keeps its visible history of up to 100 records while the live buffer continues to collect the newest 100.

## How the dashboard connects

The Windows desktop app opens an Edge window onto the local dashboard. One
Python process serves the pages with FastAPI, owns the controller’s serial
connection, and streams telemetry to signed-in clients over a WebSocket.
Closing the window leaves that process running. When an operator saves a
setting, the browser sends an authenticated HTTP request. The backend command
broker checks permissions and controller state, sends the serial command,
and checks the controller’s reply. For protection settings it also reads back
the complete configuration before reporting success. The controller firmware
enforces the pack’s operating limits. [Access and command handling](docs/ACCESS_AND_COMMANDS.md)

### Read Central RX from another program

The optional **LE_BMS_COM** mirror delivers raw verified Central RX over local TCP, a macOS/Linux PTY, or an existing Windows com0com pair. The dashboard keeps the physical USB port. Local TCP supports multiple readers and needs no driver. [Setup and read-only smoke test](docs/SERIAL_MIRROR.md)

## Setup

On Windows, install the **Loup Energy** desktop app and its per-user dashboard task with the [Windows app installer](docs/WINDOWS_APP.md).

Use Python **3.10 or newer** (validated here with Python 3.12). macOS's system
Python 3.9 cannot import the serial transport's type aliases.

The repositories are flat siblings under `LE_SOFTWARE`, for example
`../LE_BMS_A_V2_Central` and `../LE_BMS_CAN_Protocol` from this repository.
Run these commands from `LE_BMS_V2_Web_GUI`:

```bash
python3.12 -m venv .venv-web
source .venv-web/bin/activate
python -m pip install -r requirements.txt
```

The secured backend uses a single process on Linux/Pi, macOS and Windows.
For native Windows setup, private ACLs and COM discovery, follow the
[Windows loopback guide](docs/WINDOWS_LOOPBACK.md).
A different installed Python version >=3.10 can be substituted. `setup_macos.sh` is a legacy ZIP installer; the checkout
setup above avoids its old archive and umbrella-directory assumptions.

## Run

```bash
python -m server.manage create-admin owner
python -m uvicorn server.main:app --host 127.0.0.1 --port 8000 --workers 1 --no-proxy-headers
```

Open:

```text
http://127.0.0.1:8000
```

Log in with the locally created account. Passwords are prompted by the CLI;
private accounts/sessions/audit live outside this checkout in
`~/.local/state/le-bms-web` on POSIX or `%LOCALAPPDATA%\le-bms-web` on Windows. Viewer access is read-only. Operators, admins and superusers may
change the serial connection and issue allowlisted commands. See
[account recovery and TLS LAN deployment](docs/ACCESS_AND_COMMANDS.md).

Scan and select the Central USB candidate (303A:1001, unique serial). A path is
resolved from that stable identity before every open/reconnect. A nonce handshake
must verify Central before commands or polling are enabled. Unknown ports and
known bench instruments cannot be selected/probed; legacy/silent candidates stay
unverified and read-only. Successful selection is stored privately and may resume
after service restart; Disconnect disables automatic resume. Scan also shows
read-only USB presence for the bench instruments. See
[discovery and correlated writes](docs/DISCOVERY_TRANSACTIONS_2026-10-11.md).

## Supported logical Central commands

The manual command field allows B-node ordering and the commissioned capacity/SoC
commands from the separately maintained Central serial contract:

```text
SET+BCAP=1
SET+BCAP=0
SET+BCLR=1
GET+BCAP
GET+BORD
GET+BDBG
GET+CAPA
GET+PSOC
GET+RCAP
GET+CDBG
GET+RTCT
GET+RTCS
GET+SOUR
GET+SDIR
GET+PCFG
GET+PC10
GET+CA10
GET+PRMS
SET+PRMS=<profile>:<expected revision>:<ordinary settings in schema order>
SET+HPRM=<profile>:<expected revision>:<hard cutoffs and ordinary settings in schema order>
SET+SDIR=<0 normal or 1 reversed>
SET+PCFG=<cellAh>:16:<parallel>
SET+PC10=<cellTenthsAh>:16:<parallel>
SET+RTCT=<UTC Unix seconds>
SET+CAPA=<1..10000 with pack_capacity_10000, otherwise 1..2000>
SET+PSOC=<0..10000>
```

The command writer appends `\r\n`, matching the firmware serial parser.
`CAPA` settings are integer Ah. `PSOC` settings are integer hundredths of a
percent; the dedicated SoC form accepts percent (0..100, step 0.01) and converts
to the wire units. Invalid ranges, fractional wire values, and embedded commands
are rejected before serial writes. All commands share one backend broker.
The action list reports pending, confirmed, rejected or uncertain results;
transport handoff alone is not success. With negotiated firmware capabilities, RTC/capacity/SoC writes use boot-scoped
transaction IDs and coherent correlated acknowledgements. Plain periodic values
cannot complete them. Confirmed capacity/SoC includes immediate verified RAM/NVS
readback; confirmed RTC includes register/readback verification. Partial or unknown
outcomes pause SETs until explicit review and acknowledgement; no blind retry
occurs. B-node commands retain their existing legacy acknowledgements.
All setting and capture writes carry the reviewed controller context. A reconnect or reboot requires a fresh decision. See [command API context fields](docs/ACCESS_AND_COMMANDS.md#binding-an-operator-request-to-its-controller).
Anchoring SoC sets its trusted state in the controller when actually applied.

## Profile-aware configuration and integration

[The V1 implementation report](docs/V1_GUI_2026-12-09.md) describes negotiated
features, source quality and host checks. Unsupported V1 RTC/capture operations
are hidden and rejected; startup/recovery require only supported observations.
Debug identifies the V1 current source as a legacy shunt. A measurement-only
reader can report fresh current with charge integration disabled. V1 firmware
that advertises `legacy_counting` and `txn_psoc` also supports an explicit SoC
anchor. A continuous anchored count appears as **Runtime estimate** while the
controller may still inhibit both operating limits. Real temperature channels stay unavailable/external. A negotiated
Victron 10°C default is separately labelled configured/unmeasured.

Pack configuration uses integer cell Ah, 16 series and parallel count; only
parallel multiplies Ah (314 × 6 = 1884 Ah). The **Currently:** boxes in Settings show the controller’s latest capacity, state of charge and shunt direction. Geometry and direction are sent to
Central through correlated transactions. Successful application clears baselines
and SoC trust; it does not complete commissioning. Old V2 firmware retains its
existing controls when new setting capabilities are absent.

Node-RED should stop opening the Central serial port and instead use the
[authenticated read-only state bridge](docs/NODE_RED_INTEGRATION.md).
No serial splitter or MQTT service is needed. The example forwards nullable,
versioned integration data to Home Assistant, not browser-held values.

Bench USB expectations are optional private metadata, not hardcoded identities.
Create a private JSON mapping of supported instrument names to USB serials and
load it with `python -m server.manage bench-usb /private/path/bench.json`.
Debug lists configured instruments. Scans read USB metadata.
Local commissioning evidence is preserved but excluded from public commits.

## Displayed Telemetry

The parser handles the Central V2 `OK+KEY=value` fields:

```text
BOOT INFO ISHN CFRESH IINS IFRESH VPCK IPCK WPCK VCLV VCHV VCLN VCHN
PSOC PSOH RCAP SVAL ICLK TCHT TCLT TCHN TCLN
DCLA CCLA VLCK TLCK STAT VCEL VFRESH TEMP BCAP BORD BDBG CDBG CAPA RTCT RTCS
```

Important scaling:

- `VPCK`, `IPCK`: firmware centi-units, displayed as V/A.
- `PSOC`: firmware hundredths of a percent, displayed as percent.
- `RCAP`: firmware centi-Ah, displayed as Ah.
- `VCLV`, `VCHV`: firmware mV, displayed as V.
- `VCEL`: shown as 16 raw mV values.
- `ISHN`: firmware centi-amps, displayed as amps.
- `IINS`: firmware mA, displayed as amps independently of `ISHN`.
- `CAPA` on the serial wire uses whole Ah. On precise controllers the backend reads `CA10` and `PC10` in integer tenths and exposes capacity in Ah; `TEMP`: tenths of a degree C, normalized to C.

**Dashboard** plots the 16 cell voltages and eight shunt channels. A filled marker shows a live reading, including zero or a small current. An outlined marker and “held” label identify the last valid value. A cross marks a channel without a valid reading. The chart also provides an accessible description of each channel and held age. V2 has a selector for cumulative and instantaneous current. Each stream uses its own firmware freshness flags. Debug shows the selected channel and its zero-based CAN address.

The browser allows three seconds between current value/flag receipts. Explicit invalid flags, lockout and settings faults immediately remove live status. Held plot values clear when the connection, session or measurement revision changes. Pack voltage requires all 16 live cells and agreement with their rounded sum. Current and power use the battery sign convention: charging is positive and discharging is negative. Both use the three-second display window, and power also requires valid pack voltage. A stale lock report is unavailable. The read-only integration API retains its two-second measurement deadline. Controller thresholds and write gates are unchanged.

A 35-second live V1 capture contained 19 distinct shunt receipt times. Of 18 intervals, 14 exceeded two seconds. The median was 2.064 s and the maximum was 2.085 s. The selected shunt freshness flags stayed healthy throughout.

The Pack **Average temperature** tile averages the measured heatmap channels (0–15 per node), including valid zero readings. On V2 protection firmware the controller must publish its all-channel thermal summary in the same cycle as the temperature array. The reading expires after 15 seconds or when thermal summaries stop. Profiles without that validity signal show **Unavailable**. For external-temperature controllers the tile shows the configured temperature advertised by the controller.

**Temperature** displays the heatmap on profiles reporting measured temperatures. The external-temperature V1 profile displays the configured Victron temperature from its advertised capability.

Master enable reports controller permission. The charge and discharge limit tiles independently show the two reported limits, including a valid zero. A voltage lock can restrict one direction while master enable remains on. The current readiness report describes whether the controller can enable now. On supported V1 controllers, **RECOVERING** indicates a CAN hold with zero limits. **Disable Operation** cancels automatic recovery.

The voltage chart and both extrema rows expire together three seconds after the latest cell values or their freshness flags, when present. They use one-based cell identifiers, C1 through C16. The summary and rows select the same fresh readings and show voltages to the nearest millivolt. `VFRESH` excludes stale cells from the chart and extrema. Missing, malformed,
zero, and out-of-range cell values are unavailable. Firmware without `VFRESH`
can still display valid nonzero `VCEL` values; once the flag is present, an
invalid or missing flag slot is stale. Malformed current values become
unavailable, malformed lockout/trust flags show unknown, and raw serial lines
remain in the log for diagnosis.

`GET+CDBG` produces structured debug text with pipe-separated arrays, including
`frames`, `accepted`, `rejected`, `session`, `current`, `sessionchg`, `instant`,
and `instant_frames`, plus scalar counters. The current debug panel displays
these parsed fields without applying the normalized current-channel scaling.

Temperature packets must contain exactly **384 integer values** (current
Central layout: 16 node addresses × 24 slots) or **256 integer values** (legacy
compact layout: 16 × 16). The heatmap displays channels 0..15 of each node;
the current layout's remaining eight slots per node are not displayed. The
backend converts tenths of a degree C once; the browser receives degrees C.
Malformed counts or tokens are logged as warnings and retain the last valid
temperature array and its original receipt timestamp.

The serial reader buffers byte fragments until LF, including across its 0.2 s
read timeout. A timeout does not publish an incomplete telemetry line. The
buffer is cleared on disconnect/reconnect. Lines exceeding 8192 bytes are
discarded with a warning, and reading resumes after the next LF.

## RTC commissioning and restore status

The RTC panel labels all timestamps **UTC**. `GET+RTCT` returns UTC Unix seconds,
or `0` for an invalid clock. `GET+RTCS` returns the structured status:

```text
OK+RTCS=present=1,valid=1,lost=0,reason=ok,saved=<epoch-or-0>,age=<seconds-or--1>,maxage=86400,restore=<reason-token>
```

The panel shows clock presence/validity/lost-clock state, the last saved SoC
timestamp, its controller-reported age, maximum restore age, and restore reason.
It requires both telemetry fields received within six seconds of the current
serial connection. Stale, disconnected, or malformed data is unavailable;
missing/lost-clock reasons and `ER+RTCT` errors are visible beside the controls.
Regular Central telemetry provides these fields every two seconds.

**Set RTC from this computer** explicitly sends `SET+RTCT=<seconds>` using the
computer's UTC clock. It never runs automatically on connection. Check the
computer time first. The backend accepts only decimal integer epochs from
2020-01-01 00:00:00 UTC through 2099-12-31 23:59:59 UTC, rejecting signs,
fractions, exponents, junk, and embedded commands. Matching periodic RTC
telemetry never completes the write. Negotiated correlated RTC acknowledgement
confirms checked clock readback (including requested+1 second), with battery
retention untested. Missing capability disables the write; uncertain outcomes
pause further writes for explicit reconciliation.
**Read RTC status** sends the two read-only queries through the broker.

Setting the RTC does not anchor SoC. Central keeps numeric restored estimates
but treats clock faults, missing/future timestamps, or saved records older than
its 24-hour restore policy as untrusted. It does not infer offline current or
self-discharge. The displayed restore reason comes from Central; the GUI does
not replace that decision with its own age calculation.

## B-node Telemetry Formats

Current firmware behavior from `../LE_BMS_A_V2_Central/lib/CS_BMS/src/CS_BMS.cpp`:

```text
OK+BCAP=active,captured_count,live_count
OK+BCAP=captured_count,last_dropped_address
OK+BCAP=START
OK+BCAP=STOP
OK+BORD=addr_or_dash,... sixteen entries total
OK+BDBG=live:addr|addr,temp=n,volt=n,vvalid=n,vunk=n,vinv=n
```

Automatic capture polling reads `GET+BCAP`, `GET+BDBG`, and `GET+BORD` through
one server queue while connected, roughly every three seconds. Browser clients
consume the shared state; opening more tabs does not add automatic query loops.
Only Operators/Admins may request additional reads or actions. Reconnect/BOOT
clears prior telemetry and refreshes current state. Action success comes from the
broker's command-specific reply matching; snapshots update state without claiming
causal action success. Status/progress/event responses merge instead of erasing
active state or counts.

With the updated Central/B contract, Start requires all 16 addresses live and
idle capture. Reset one node at a time in physical order. Detection waits
2500 ms of silence; B startup silence is 4000 ms. Wait for the captured count
to advance after recovery and for all 16 nodes to be live before the next reset.
The displayed `BORD` is the **saved** order throughout capture. Stop saves only
after all 16 nodes have been captured and recovered; incomplete, ambiguous, or
failed persistence preserves the previous map. An ambiguous capture must be
restarted once all nodes are live. Clear explicitly removes the saved map.
Temperature columns remain in address order.

## Backend Layout

```text
bms_gui_backend/
  serial_transport.py   serial port scan/connect/reconnect/read/write
  telemetry_parser.py   OK+/ER+/WARN line parser
  state.py              current Central V2 state and derived cell/B-node views
  commands.py           allowed command normalization
  broker.py             shared queue, reply evidence and quarantine
  profiles.py           Central V2 capability/profile metadata
server/
  main.py               authenticated FastAPI REST and WebSocket server
  security.py           private account/session/audit store
  manage.py             local account bootstrap and recovery CLI
  static/               plain HTML/CSS/JS dashboard
```

## Quick Checks Without Hardware

With the virtual environment active:

```bash
python -m pip install pytest httpx
python -m pytest
```

Frontend behavior tests execute the dashboard JavaScript using Node.js >=18.
Put `node` on PATH or set `NODE_BINARY` to its executable path. Without Node,
pytest reports that behavior check as skipped. To run it directly:

```bash
node --test tests/frontend_current.test.cjs
node --test tests/frontend_temperature.test.cjs
node --test tests/frontend_rtc.test.cjs
node --test tests/frontend_security.test.cjs
node --check server/static/app.js
```

Checks cover command wire writes and rejection, serial normalization, stale
cell extrema, malformed telemetry JSON serialization, and chart/table current
freshness through timeout and disconnect. They use mocked transport and DOM;
physical serial/CAN hardware requires separate validation. The disconnected
coordinator browser check and current phase results are recorded in
[the host Debug review](docs/DEBUG_REVIEW_2026-10-09.md).

POSIX virtual-port regressions use actual pyserial with a 350 ms pause after
the first 128 of 384 temperature values, plus disconnect/reconnect. Frontend
tests execute drawing, hover indexing, and update pulses for all 16 columns,
including 24-slot node blocks with eight reserved zero slots. These establish
the fragmented-line failure mode and its fix, but do not establish the cause
of earlier hardware tests without knowing the GUI version and captured traffic.
