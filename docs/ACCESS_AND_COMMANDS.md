# Access and command handling

The backend runs as one process on Linux, macOS or Windows. One broker owns all browser
and service serial commands, with a bounded 32-operation queue. A filesystem lock
rejects another worker using the same state directory. Deploy exactly one worker
and one service instance for a physical serial device; different state directories
cannot enforce ownership of the same USB device.

## Stable discovery and protocol v2

Since 11 October, commands and automatic reads require a successful Central
nonce handshake on a unique supported USB identity. Selected identity is stored
privately, re-resolved before reconnect, and verified again; port paths are not
identity proof. Unknown/instrument paths cannot be probed. Silent/legacy devices
remain unverified and read-only. Explicit Disconnect disables automatic resume.
RTC/capacity/SoC writes require negotiated TXN1 capabilities and correlated
boot/ID/key/value/scopes. B-node actions retain legacy acknowledgement semantics.
See [the implementation and host validation record](DISCOVERY_TRANSACTIONS_2026-10-11.md).

## Local accounts

The default private state directory is `~/.local/state/le-bms-web` on POSIX or
`%LOCALAPPDATA%\le-bms-web` on Windows, outside this checkout and OneDrive. Override with `LE_BMS_DATA_DIR` consistently for the CLI and
service. Repository and cloud-storage destinations are rejected. On POSIX the directory mode is 0700 and SQLite mode is 0600.
Windows uses a protected ACL as described in the [loopback guide](WINDOWS_LOOPBACK.md). It holds accounts, hashed session tokens, CSRF nonces,
login attempts, bounded audit records and persistent write quarantine. Back it up
privately as service-user data; do not put it in project storage.

```bash
python -m server.manage create-admin owner
python -m server.manage create-user observer --role viewer
python -m server.manage create-user technician --role operator
python -m server.manage create-user maintainer --role superuser
python -m server.manage list
python -m server.manage role technician --role viewer
python -m server.manage disable technician
python -m server.manage enable technician
python -m server.manage passwd owner
```

Passwords are prompted and confirmed. The default length is 12–128 characters. In loopback mode an OS owner can add `--allow-short-local-password` to a single account creation or password reset to permit 8–11 characters. An account using that exception can authenticate only in local mode. Moving its state to LAN mode also invalidates its local-only sessions. Set a standard-length password to use that account in LAN mode. Password hashing uses salted PBKDF2-HMAC-SHA256, 600,000 iterations;
this stdlib choice avoids a new runtime dependency. Account changes revoke that
account's sessions. `passwd` is local-owner recovery and revokes **all** sessions.
Disabled accounts stay disabled until explicitly enabled. OS ownership of the
state directory controls access to this CLI; a browser Admin cookie grants no
local shell privileges.

| Role | Browser access |
| --- | --- |
| Viewer | Authenticated cached telemetry, serial port list, action results and live WebSocket snapshots. No serial commands, including GETs. |
| Operator | Viewer access plus connect/disconnect, allowlisted commands, capture/RTC/SoC/capacity controls and uncertainty reconciliation. |
| Admin | Operator access. Account administration uses the local CLI. |
| Superuser | Admin access plus correlated hard-cutoff writes on controllers advertising `txn_hprm`. The broker checks the live session role at submission, queue execution and serial handoff. |

Login rotates the anonymous session. Cookies are HttpOnly and SameSite=Strict,
and Secure in LAN mode. POST requests require an exact configured Origin, JSON,
and the session's CSRF header; login/logout have the same checks. Sessions expire
30 minutes after the last authorized POST or after eight hours total. Background
reads and WebSocket traffic do not prolong them. Expiry/logout/disable/recovery
revokes queued command authorization; already handed-off serial writes cannot
be recalled. Open WebSockets recheck their session at least every second and
close on revocation/role change. Each browser has a single bounded latest-snapshot
queue and a one-second send deadline, so a slow client cannot block serial intake.

Login throttling allows five attempts per five minutes by username **or** peer,
with a global 100-attempt window and at most two concurrent password checks.
Hash verification runs in worker threads. LAN proxy users intentionally share
the loopback peer limit; arbitrary forwarded client-IP headers are not trusted.
A browser disconnect requires login again; it does not disconnect the controller
or cancel an already authorized operation. The browser clears telemetry, chart
pixels, logs and queued requests on logout or lost/expired live access.

## Local startup and LAN deployment

The currently configured Mac uses Tailscale Serve with HTTPS. See the
locally retained deployment record for its URL,
restart/stop commands and verification scope. Use that HTTPS URL on the Mac and
remote clients; the local HTTP command below describes default local mode.

```bash
python -m uvicorn server.main:app --host 127.0.0.1 --port 8000 --workers 1 --no-proxy-headers
```

Default local access is exactly `http://127.0.0.1:8000`. Host aliases need a matching
`LE_BMS_PUBLIC_URL`; local mode accepts only loopback HTTP hosts and loopback
peers. Do not use reload or multiple workers with serial ownership.

LAN mode requires explicit HTTPS configuration and a local TLS reverse proxy:

```text
LE_BMS_MODE=lan
LE_BMS_PUBLIC_URL=https://bms.example.lan
LE_BMS_DATA_DIR=/var/lib/le-bms-web
```

Run the backend on loopback with `--no-proxy-headers` so the actual socket peer
remains available to the access check. LAN requests require a loopback peer, the
exact public Host, and `X-Forwarded-Proto: https`. The trusted local proxy must
terminate TLS, overwrite that header and preserve the canonical Host. This check
trusts the local proxy's configuration; it does not independently verify its
client-side certificate or network listener.

Example Caddy configuration, to be installed/configured by the deployment owner:

```caddyfile
bms.example.lan {
    tls internal
    reverse_proxy 127.0.0.1:8000 {
        header_up Host bms.example.lan
        header_up X-Forwarded-Proto https
    }
}
```

Provision DNS and trust the internal CA on each operator browser. Keep the
backend port inaccessible from the LAN; expose only the TLS proxy. Public URL,
HTTP Host and browser Origin must agree exactly, including any nondefault port.
An HTTP LAN URL or missing LAN public URL fails startup; missing proxy TLS header
fails requests. These original Pi/Caddy examples were not installed in phase 1;
the later Mac Tailscale Serve deployment is recorded separately above.

Example systemd service for a provisioned Pi; adjust paths and serial-access group:

```ini
[Unit]
Description=LE BMS web backend
After=network.target
[Service]
User=le-bms
Group=le-bms
SupplementaryGroups=dialout
WorkingDirectory=/opt/le-bms-web
Environment=LE_BMS_MODE=lan
Environment=LE_BMS_PUBLIC_URL=https://bms.example.lan
Environment=LE_BMS_DATA_DIR=/var/lib/le-bms-web
ExecStart=/opt/le-bms-web/.venv/bin/python -m uvicorn server.main:app --host 127.0.0.1 --port 8000 --workers 1 --no-proxy-headers
Restart=on-failure
UMask=0077
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ReadWritePaths=/var/lib/le-bms-web
[Install]
WantedBy=multi-user.target
```

Create the service user/private state directory and bootstrap accounts as that
user before starting. Keep the serial device usable by that user's group; do not
run the application as root. Raspberry Pi deployment and browser TLS trust have
not been physically tested in this phase.

## Truthful outcomes

HTTP command submission returns 202 with a **pending** operation ID. The browser
polls its result; HTTP submission and serial transport handoff are not success.
Outcomes are **confirmed**, **rejected** or **uncertain**, with specific evidence
and limitations. Recent results are bounded in memory; audit results are retained
in the private SQLite store (latest 10,000 records). No SET is automatically
retried or replayed after reconnect. Connect/port changes return 409 while work is
queued/in flight or a disconnect is finishing. **Disconnect always accepts an
Operator/Admin request (202)**, stops polling/submissions/reopening immediately,
rejects unsent queued work and invalidates pending attribution. A background task
retains ownership of any native write/flush/open until it finishes, then closes
the port and publishes disconnected state. Repeated Disconnect is idempotent;
caller cancellation cannot cancel its cleanup. The header shows **Not Connected** during disconnect and while offline. Debug
shows the serial status while native I/O finishes. A hung OS operation stays
pending until cleanup finishes. Disconnect does
not clear write quarantine. Reconnect enables safe reads; uncertain writes still
need explicit reconciliation. An open port remains unverified until a successful nonce handshake; the UI
then shows **Connected: [port]**. Connection errors remain visible across telemetry updates.
Browser freshness checks use the backend snapshot’s observation time plus elapsed
monotonic browser time. A Windows render trace found that the browser wall clock
could trail this timestamp by 1–9 ms, briefly hiding valid readings. Rerendering a
snapshot does not renew its expiry. Readings timestamped after their snapshot
remain unavailable. RTC **Set** continues to use the computer’s wall clock.

HTTP connection-action acknowledgements can arrive after newer WebSocket state.
The browser re-reads state after the action and rejects HTTP state snapshots when
another stream update arrived during the request; delayed acknowledgements cannot
restore an old connection state. This orders browser receipts, not firmware
transactions. Queue execution rechecks the current session and role.

| Evidence | Result |
| --- | --- |
| Valid complete same-key GET line received after handoff in the current generation | Confirmed **fresh observation**; unsolicited telemetry is indistinguishable from a query reply. No persistence claim. |
| Matching periodic CAPA, PSOC or RTCT value after SET | Does not complete the negotiated transaction; only a matching coherent TXN1 reply can establish its outcome. |
| Matching complete TXN1 applied/partial/rejected reply | Applied confirms its explicit RAM/RTC/NVS readback scopes; partial stays uncertain/quarantined; rejected identifies no operation write. Retention across power loss is untested. |
| Literal BCAP START, BCAP STOP, or BCLR=1 | Confirmed command-specific response. START changes capture only; STOP establishes checked complete-map commit; Clear is RAM-applied with unchecked NVS durability. Separate reads show current state. |
| Command-specific Start/Stop refusal or pre-write authorization/connection failure | Rejected, with reason. Async capture abort does not reject unrelated work. |
| Timeout, generic ER+CODE, partial/failed handoff, RTC write/readback failure, disconnect or BOOT during attempted work | Uncertain; no retry. Old snapshots never complete a command. |

The pending matcher is registered before transport handoff. Replies use complete
lines, connection generation and monotonic handoff/receipt ordering. A line cannot
also serve as a separate readback operation. Generation is checked again after
handoff/result: an apparent ACK followed by BOOT during a write cannot become
confirmed. Thread-backed serial writes/flushes retain ownership through repeated
cancellation until the OS operation finishes; a hung flush keeps the port locked
rather than allowing overlapping writes or close.

Every uncertain result, including a GET timeout, pauses writes across service restart.
On a verified operating controller, an authenticated operator can still request Disable while paused. Each SET pre-saves the marker before
handoff to cover process interruption. Operators use **Read state for review**
for the connected profile, inspect the fresh observations, then explicitly
**Acknowledge uncertainty and allow writes**. Missing/invalid/timed-out queries or
a generation change prevent acknowledgement. All required observations must have
monotonic receipt ages no greater than 60 seconds, with an active connection and
an idle broker; repeat the reads if review takes longer. This is informed operator review,
not proof of a prior unknown write: draining or fresh observations cannot replace
a missing correlated result or prove power-loss retention.

Connect/reconnect/BOOT clears old telemetry and verifies Central before querying
the negotiated reconciliation fields. A new controller boot requires reconciliation before writes.
Automatic B-node polling is shared on the server, every three seconds, through
the same queue; Viewers consume cached results without issuing serial GETs.
The frontend uses broker results for action messages; RTC/capture snapshots only
update displayed state and cannot independently confirm an action.

There is no exclusive per-operator commissioning lease yet. Operators share the
serialized command queue; coordinate who runs capture. Roles cannot prevent
direct USB/CAN access. Queryable capture drafts, a dedicated Cancel action and checked Clear durability remain deferred. Stop can commit a
complete capture and is not universal Cancel. See the
[Central command contract](../../LE_BMS_A_V2_Central/docs/WEB_COMMAND_HANDLING_2026-10-08.md).

## Binding an operator request to its controller

Keep the context from the authenticated state snapshot used for the decision. Send it in the JSON request body with the existing operator session and CSRF token.

| Endpoint | Context field | Source in the reviewed snapshot |
| --- | --- | --- |
| `POST /api/command` (all SETs), `POST /api/b-node` (capture start/stop/clear), `POST /api/acknowledge` | `controller_context` | `command_control.controller_context` |
| `POST /api/connect`, `POST /api/disconnect` | `connection_context` | `command_control.connection_context`, available even while disconnected |

For example, a Disable request contains `{"command":"SET+OPER=0","controller_context":"<reviewed value>"}`. Service restart, reconnect, controller replacement or a new boot invalidates the controller context. A missing or stale context returns HTTP 409 before queueing. A target change or operator revocation while queued produces a rejected operation before serial handoff. Review the new state before submitting again. Once bytes have been handed off, loss of confirmation can produce an uncertain outcome and pause writes.

## Charge and discharge permission

On a supported operating V1 or V2 with atomic protection settings and `txn_oper`, **Settings → Charge and discharge** shows the current permission. Operators and admins can enable or disable operation. Other profiles omit the controls. The service polls `GET+OPER` and, when advertised by `can2_diag`, `GET+C2DG` every three seconds. Both reads participate in recovery review. The dashboard expires their values after six seconds.

Enable requires a fresh inhibited readback and a matching source report with healthy settings, current, voltage and CAN status. With diagnostics available, the latest batch must also show successful transmission of inhibited limits. With `operate_readiness`, Enable also requires a fresh `SOUR.oready=1,oreason=ready` report. Earlier V1 operating firmware requires a fresh known 314 Ah, 16S6P, 1884 Ah configuration. The controller checks its own inputs at handoff and can reject the request. Boot and non-CAN trips on V1 require an explicit enable. A valid anchored SoC estimate can remain available while operation is inhibited.

Controllers advertising `operate_hold_reason` include `ohold` in their source report. With a verified, fresh disabled permission, Master Enable shows the recorded cause. A recovered input can make `oready=1,oreason=ready` while the original cause remains visible. A directional voltage cutoff can leave master permission enabled with `ohold=none` and only one current limit at zero. Earlier firmware shows master status without a cause.

A V1 controller advertising `can2_auto_recover` reports `SOUR.orecovery=pending|idle`. Pending recovery retains the previous enable request while effective `OPER=0` holds both limits at zero. The controller requires 11 consecutive successful zero-limit batches spanning at least 10 seconds, with gaps at most 1.5 seconds, and healthy inputs before resuming. The broker accepts reads and an explicit `SET+OPER=0` to cancel. It blocks other writes at submission and again before serial handoff while recovery is pending or its status is unknown. A fresh, consistent `OPER` and `SOUR` determine the displayed state. Earlier firmware requires an explicit enable after a CAN hold.

Disable remains available with stale readings, a failed batch or a pre-existing write pause, subject to the same operator, verified connection and negotiated transaction checks. A successful disable preserves an existing pause. A timeout pauses writes without retry. Operation permission is volatile. Only a matching boot, transaction ID, key, value and RAM acknowledgement confirms the write. Use the subsequent permission and limit readings for the current state.

In Debug, **CAN transmit** summarizes the local controller’s last batch. **CAN diagnostics** exposes its initialization, zero-limit batch eligibility, registers and error count. On firmware advertising `can2_last_failure`, enter `GET+C2FL` in **Debug → Serial command**. The reply in the serial log records the last failed transmit frame ID, controller uptime in milliseconds, and register/driver values at failure. `seen=0` means no recorded failure this boot. The service reads this record on request only. Verify received limits and charger/inverter response on the Cerbo during physical handover.

### Validation on 9 December 2026

For GUI commit `c454051`, the Mac suite passed 220 tests with nine Windows-only skips. All 68 frontend behavior tests passed. The Windows suite passed 225 tests with four POSIX-only skips.

With Central firmware `e7cd3fe`, the live Windows service negotiated `txn_oper` and `can2_diag`. The controller confirmed Disable with `ram=verified,rtc=na,nvs=na,value=0`. The broker preserved the existing write pause through Disable and cleared it after all eight recovery reads and explicit operator acknowledgement. Charge and discharge limits stayed at 0 A. The provisional 80.01% runtime SoC estimate resumed after the firmware reset.

Central reported successful local CAN transmission and observed receive traffic while the operator reported the Cerbo disconnected. `SOUR.can2` agreed with the batch diagnostic. The receiver’s identity and its interpretation of the limits still require readback at the Cerbo. Operation remained inhibited throughout this check.

**Debug → Serial log** shows the latest 100 receive and transmit records in receipt order. **Clear** clears this browser’s view. Subsequent identical messages appear as separate receipts. The command audit remains available independently.

### USB receive watchdog and incident history

A previously verified controller normally sends telemetry every two seconds. After 12 seconds without a single received byte on the open port, the backend invalidates that connection, closes the serial handle after any native write finishes, resolves the selected USB identity again and performs a fresh nonce handshake. TX traffic does not reset the receive timer. A timed-out identity check on a remembered device also triggers a reopen. Repeated failures back off from one second to at most 30 seconds. Manual Disconnect stops retries. A newly selected, unverified device has to pass its first identity check before this watchdog applies.

Reconnect resumes read-only polling. An interrupted command is never replayed. Review and acknowledgement of any write pause still use the existing operator workflow. Windows keeps DTR and RTS inactive on open and bounds its output-queue drain. Recovery can reopen a usable driver and device. Loss of USB power or an unresponsive controller can still require physical attention.

Use the service's Python runtime and private state directory to retrieve the connection history:

```sh
python -m server.manage serial-events
```

The private database retains the latest 2,048 connection events independently of regular polling. UTC records include port loss and its last received-line time, the first transport failure in a run and its phase, nonce-verified boot identity and the previous boot identity. If Central emits a startup report while the port is listening, the journal retains its reset reason, last firmware stage and uptime at that stage. A changed boot ID without that report establishes a restart but cannot establish its cause. Startup reports received before verification are identified as such.
