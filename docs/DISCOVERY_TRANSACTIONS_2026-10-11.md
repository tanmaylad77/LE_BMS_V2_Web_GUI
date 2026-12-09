# Stable Central discovery and correlated writes — 11 October 2026

Backend/UI implementation and host regressions are complete. **156 Python tests
and 55 direct frontend tests passed**; JavaScript syntax and whitespace checks
passed. One existing Starlette/httpx TestClient deprecation warning remains.
Production assets: **JS v19 / CSS v10**. No physical serial/instrument access,
firmware flash, production account changes or service restart was performed by
this implementation task. The coordinator owns deployment and live evidence in
`LIVE_DISCOVERY_2026-10-11.md` / `evidence/2026-10-11-discovery/`.

## Discovery and reconnect

The supported candidate is native ESP32-S3 USB VID:PID **303A:1001**, with a
nonempty unique serial. Bluetooth/debug-console, unknown adapters and known bench
instruments cannot be selected or probed. A USB candidate is not controller proof.

Connect resolves exactly one matching VID/PID/serial before opening. The same
identity resolves again before each reconnect, and is checked after native open
before any handshake. Changed paths are accepted only for that identity; reused
paths, missing devices and duplicate identities block opening/verification.
Native opens, writes/flushes and close retain their existing cancellation-safe
ownership. Disconnect cancels verification and stops retries but waits for native
I/O before closing; repeated requests share one cleanup task.

Each opening/BOOT sends a fresh nonce-bearing `GET+IDEN` before commands/polls.
The reply must echo the nonce and identify Central model, UID, protocol, boot,
firmware, capabilities and ledger high-water ID. The eFuse UID must match a
MAC-shaped native USB serial and any previously pinned UID. Old nonce/model/UID
responses never enable commands. A silent/legacy candidate remains **unverified /
read-only**, with passive telemetry only and a visible error; Disconnect works.
This is protocol/device responsiveness verification, not cryptographic identity.

Only successful verification pins VID/PID/serial, UID and boot in the existing
private SQLite metadata outside this repository/OneDrive. Enabled selection is
resumed after service restart; unplug/replug re-resolves and verifies it again.
Explicit Disconnect disables automatic resume. A changed boot requires state
review and acknowledgement before new writes; no old write is resubmitted.
Per-attempt handshake futures prevent an old cancelled native write from clearing
a replacement BOOT verification attempt.

## Correlated configuration writes

The authoritative additive wire contract is
Central’s separately maintained `SERIAL_TRANSACTIONS_2026-10-11.md`.
The API still accepts logical `SET+RTCT`, `SET+CAPA`, `SET+PSOC`. Only negotiated
per-key capabilities enable these writes. The single broker assigns the next
nonzero uint64 ID above the handshake high-water mark and sends `SET+TXN1` with
the verified boot. Exhaustion rejects without transport. No blind retries occur.

Replies must match boot, ID, key and complete coherent scopes. Periodic
CAPA/PSOC/RTCT values and plain legacy ACKs cannot complete the transaction.
RTC applied readback may equal requested UTC seconds or requested+1. Only the
coherent defensive RAM-readback failure may report a different bounded actual
value; it stays uncertain and quarantined.

- **Applied:** confirmed verified RAM + immediate NVS readback for capacity/SoC,
  or verified RTC registers/readback for time. UI reports each scope explicitly.
- **Partial:** RAM verified, NVS unverified; uncertain and writes remain paused.
- **Rejected:** correlated no-write result; current state is not assumed applied.
- **Uncertain, timeout, partial/failed native handoff, disconnect or BOOT:** preserve
  durable quarantine. A stale boot/ID/key/value or incoherent reply is ignored.
  Apparent ACK scopes are discarded if handoff fails or generation changes.

NVS readback is not power-loss/reboot retention proof; RTC readback is not battery
retention proof. SoC anchor success is separate from later restore trust.
Recovery still requires the six fresh observations, idle verified connection and
explicit operator acknowledgement. B-node Start/Stop/Clear remain available on
verified Central through existing legacy acknowledgements. These do not acquire
transaction IDs; Clear's NVS persistence remains unchecked. Capture limitations
are visible beside its controls.

## Read-only bench inventory

Scan shows DPS150, Analog Discovery 3 and MPLAB SNAP as detected/missing/unknown
from USB serial metadata. macOS uses read-only `ioreg` IOUSB plist enumeration;
Linux reads USB sysfs serial files. No instrument SDK, device handle or command
is used. Partial/error enumeration preserves known detections and marks remaining
absence unknown. USB location/path is diagnostic metadata, not stable identity.

## Host verification coverage

New regressions cover identity path changes/reuse/ambiguity, known instruments
blocked before native open, read-only USB tree parsing, partial inventory errors,
nonce/model/UID/boot/ledger validation, missing capabilities and ID exhaustion,
old/nonmatching replies, periodic telemetry rejection, RTC +1 readback,
partial/uncertain persistence, native handoff completion, BOOT replacement races,
private pin/resume state and preserved verified B-node actions. Frontend checks
keep unverified controls disabled with Disconnect available and test capability
restrictions. Earlier cancellation/PTY, session, security, current persistence and
layout behaviour remains covered.

## Integration text follow-up

After the coordinator's physical/browser integration check, the Info strip now
uses verified Central/firmware/UID when boot-only INFO is absent. Disconnected
and unverified links show their actual state. The capture note now describes
controller acknowledgements and Clear's unchecked storage persistence, without
unrelated RTC/protocol terminology. These are frontend text/fallback edits only.
All **56 frontend tests**, including the new fallback regression, plus syntax and
whitespace checks passed. The prior full Python baseline remains 156 passed;
it was not unnecessarily repeated for this frontend-only follow-up. Production
source is stable for the coordinator's final browser reload.
