# Dashboard / Debug review — 9 October 2026

Software fixes and deterministic regression checks are complete in the working
checkout. The coordinator completed simulated browser acceptance and deployed the fixes
to the existing tailnet service. Regression testing did not open physical serial
ports or issue hardware commands. Existing accounts were preserved; no firmware
was flashed and the existing working tree was not committed or pushed.

## Reproduced issues and changes

| Issue | Resulting behaviour |
| --- | --- |
| RTC/capture partial renders could re-enable Viewer or quarantined write controls | Partial renders finish by applying the same role, connection, busy and quarantine policy as a full render. Backend authorization remains authoritative. |
| Previous-connection BCAP status could enable Start | Start requires recent complete idle status received during the current connection, with no later controller error. |
| An old HTTP 401 could clear a new login | Session epochs are checked before processing error responses, including after reading their body. Operation polling also checks before displaying results. |
| Old actions could display feedback or clear another session's busy state | Queue/action completions check session or connection epochs. Logout/disconnect reset local queues and busy flags; logout clears action feedback and raw command input. Old native writes still finish under backend ownership. |
| Startup failures occurred before event bindings | Login, logout and Debug controls are bound before network calls. State/port failures stay visible, retry controls remain usable and Viewer restrictions apply immediately. |
| Scan rejection was unhandled and disappeared on updates | Scans coalesce while pending and show persistent errors; outdated session responses are discarded. |
| Initial selector targeted the first unrelated port; manual text silently overrode dropdown changes | Initial selection follows the actual connected port. Disconnected scans show an explicit empty choice. Intentional edits survive snapshots; changing the dropdown clears the manual override. |
| Clear log restored all historical rows on the next snapshot | A local clear baseline suppresses the cleared history across updates and ring rollover while retaining newly received rows. The backend diagnostic log is preserved. |
| Recovery errors disappeared and duplicate recovery requests overlapped | Read/review and acknowledgement share a busy guard. Terminal failures and HTTP errors remain visible across snapshots. |
| Recovery reads after Disconnect raised HTTP 500 | Disconnected/suspended recovery returns HTTP 409 without queuing operations. |
| Acknowledgement accepted arbitrarily old observations | All six current-generation observations must be no older than 60 seconds by monotonic receipt time, with an active connection and idle broker. Repeat the reads if review takes longer. Missing or stale evidence preserves quarantine. |

RTC pending wording now says “waiting for broker outcome”; periodic telemetry
still cannot prove that a time write caused the observed clock state. Raw-command
completion clears only the submitted text, preserving a command typed meanwhile.
The frontend asset version is **16**.

## Verification

- **120 Python tests passed**, including the frontend test wrappers and simulated
  transport/PTY regressions. The coordinator independently repeated this full
  suite with the same result. One existing Starlette/httpx deprecation warning.
- **47 direct Node tests passed**, including 14 new dashboard regressions covering
  session replacement, partial permissions, startup/scan failures, port selection,
  persistent clear log, old action completion, raw input and recovery errors.
- JavaScript syntax and `git diff --check` passed.
- Coordinator-reported browser checks against an isolated fake-serial server
  passed for empty/default and manual/dropdown port selection, persistent log
  clearing, RTC read/uncertain SET quarantine, disabled RTC/capture writes after
  partial renders, persistent failed acknowledgement and successful recovery
  reads/acknowledgement. Silent-port quarantine/disconnect reached Disconnected
  and disabled writes/recovery. Logout cleared old messages; Viewer login kept
  commands and connection controls disabled. No browser warnings/errors were
  reported. The temporary simulated server was stopped; no physical hardware
  evidence is claimed.
- The first five new frontend regressions failed against the pre-fix code and
  passed after the changes. Two added backend regressions cover disconnected
  recovery and stale acknowledgement evidence.

These results establish software behaviour under mocks and virtual ports, not
physical B-node commissioning, calibrated current, RTC persistence or interrupted
hardware writes. Existing hardware evidence remains in
the locally retained 8 October commissioning report.

## Deployment verification

The coordinator gracefully restarted the existing backend with the unchanged
LAN-mode canonical origin, private account store, loopback listener and Tailscale
Serve configuration. HTTPS, asset version 16, anonymous API denial, existing
Admin login, authenticated WebSocket snapshots and logout passed. A fresh browser
login opened Debug with an empty port choice and disabled disconnected controls;
no browser warning/error logs were recorded. The restart closed the previous
Central connection. It was left disconnected, with no configuration writes or
physical reconnect performed. Verification sessions and temporary simulated
accounts/server/state were removed. No separate remote client or Raspberry Pi
validation is claimed.

Implementation remains uncommitted over GUI baseline
`dc6287f0f79b647aa8a6b3df6d6601dbdca0b3af`. Firmware/dependency revisions were
unchanged by this repair. Deployed source SHA-256 values:

- `server/static/app.js`: `1f4054491e1fdf402508a84070d08db179a18acfead9947e64b7731eb372ab43`
- `server/static/index.html`: `659eb446cc25fca22c224a1ca885cf88c6c8187c05ef9e18ea7a72355786ea31`
- `server/main.py`: `878adac9792fdb69c8b617e4a3ff486743fda1162f9a27a93d0f9eb2c456ec6b`
- `bms_gui_backend/broker.py`: `e09911850df7462de47ae3e9c33c8baf0fb8f5dee662ade0fbe9a9680349f282`
