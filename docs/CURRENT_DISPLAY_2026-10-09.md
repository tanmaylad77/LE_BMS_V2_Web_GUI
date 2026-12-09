# Persistent current display — 9 October 2026

The current chart now retains each channel's last good reading during telemetry
gaps. Held bars and table cells are muted and explicitly labelled **held**, with
receipt age in the table and **Held** in the panel age chip. Fresh data returns
the channel to its normal appearance. Never-observed channels stay unavailable.

## Cause and display contract

Central's `src/main.cpp` sets `kTelemetryIntervalMs = 2000`. The browser's existing
receipt guard is also two seconds. The coordinator measured live ISHN update
intervals of 2.065, 2.078, 1.855, 2.085, 2.076, 1.861 and 2.065 seconds, while both
freshness flags on shunt 2 stayed true throughout a 25-second observation. The
periodic age redraw could therefore remove a bar between valid periodic updates.

The two-second live receipt guard is unchanged. `currentReadings` still returns
unavailable for false flags, expired/invalid/future receipts, invalid values or
previous-connection data. `displayedCurrent` separately retains only readings
that previously passed those checks. Cumulative and instantaneous caches are
independent; instantaneous data cannot restore cumulative freshness. Zero is a
valid retained value. Held readings have no expiry while the same connection
remains open, and their displayed age keeps increasing; they are not live
measurements or safety inputs.

The cache clears on disconnect (including its pending state), connection identity
or broker generation changes, and logout. Full renders and age ticks use the same
current display function; the other charts do not overwrite the current age chip.
The frontend asset version is **17**. This change touches frontend source,
frontend regressions and documentation only; it needs no backend restart.

## Verification and live evidence

- **120 Python tests passed**, including Node wrappers; **53 direct frontend tests
  passed**. Six new tests cover hold/fresh transitions, increasing age, false
  flags, independent streams, invalid/unseen values, zero, connection/session
  isolation, actual muted canvas drawing and previous-connection receipts.
- Three new persistence tests failed before implementation and passed after it.
  The prior receipt-expiry test now verifies held display alongside strict live
  unavailability. Syntax and whitespace checks passed. The existing
  Starlette/httpx TestClient deprecation warning remains.
- The coordinator independently repeated the full suite with the same result.
- The coordinator reloaded the live HTTPS dashboard and confirmed asset v17,
  a fresh current bar/table and the held-reading note, without restarting the
  backend or dropping the serial connection. This confirms deployment/fresh
  rendering; simulated regressions establish the hold transitions.
- Separately, the coordinator performed live Read state/review/acknowledge after
  RTC uncertainty: BCAP/BORD/CAPA/PSOC/RCAP/RTCS all confirmed at approximately
  **16:12:38 UTC**; RTC was valid. Explicit acknowledgement removed quarantine,
  and follow-up WebSocket state showed `writes_paused=false`.

This implementation task did not open hardware ports, issue hardware commands,
change instruments/accounts or restart the service. Live evidence above was
reported by the coordinator. Neither persistence nor a visible current reading
establishes calibrated current accuracy or prior-write causality/durability.
