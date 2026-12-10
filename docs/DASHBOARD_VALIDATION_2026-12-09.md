# Loup Energy dashboard validation, 9 December 2026

## Windows and V1 hardware

The Windows dashboard at `849cf32` connected to the V1 measurement-only firmware
at `08b4317`. Flash verification passed. Central reported Shunt 4 (CAN address
3) fresh at 0.35 A, all 16 cell voltages fresh, and pack voltage of 53.33 V.
Authenticated HTTP and WebSocket responses carried the shunt reading. The other
seven channels remained unavailable. Charge and discharge limits both stayed
at 0 A and state of charge remained untrusted. The 10°C Victron temperature
was a configured value. The Cerbo was disconnected.

The live service served the Loup Energy page and SVG logo. Anonymous state
access was denied, account login succeeded, and all six profile-specific state
reads were confirmed. After disconnect and reconnect, the controller returned
the same verified boot ID and fresh shunt current resumed with writes unpaused.
The comparison used fresh identity replies retained from each connection.
The Windows host suite passed 203 tests with four platform-specific skips.

## Simulated browser checks on macOS

Headless Chrome rendered the Dashboard, Telemetry, and Debug tabs with V1 and
V2 fixtures at 1280 × 900 in dark mode and 390 × 900 in light mode. All twelve
views fit the viewport width. The supplied vector logo loaded and the checked
controls and panels had square corners. Desktop Debug placed connection and
settings side by side. Phone Debug stacked them in one column. The
measurement-only fixture displayed fresh shunt current and hid the unsupported
SoC anchor.

A separate loopback check used the FastAPI security middleware at `fac9d98`.
Chrome rendered the SVG white in dark mode and black in light mode, both as
a standalone document and as an image. The SVG response authorized its exact
style hash. The browser reported no CSP violations. The macOS suite passed
199 tests with nine Windows-specific skips. All 66 frontend tests passed.

The screenshots used simulated data on macOS. Live Windows checks exercised
the HTTP and WebSocket interfaces. Raw logs and screenshots are retained
locally outside public Git history.

## Dashboard charts and voltage-limit preview

GUI revision `666d12a` was deployed to Windows with a dashboard-only restart. The served HTML, JavaScript and CSS matched the committed SHA-256 hashes. An anonymous state request returned HTTP 401. The Windows suite passed 264 tests with four POSIX-only skips. On Mac, 259 host tests passed with nine Windows-only skips, and all 74 mocked-frontend tests passed. Eight structural checks confirmed chart and tab placement, removal of the status strip and shunt table, the adjacent Debug panels, valid element references and preservation of Pack settings. Across 23,436 comparisons, the voltage preview matched Central’s compiled integer-current policy for both directions.

All 14 read-only deployment checks passed. Across 50 authenticated WebSocket snapshots in 36 seconds, all 16 cells and Shunt 4 stayed fresh. Operating permission stayed enabled, charge and discharge limits held at 200 A and 250 A, and the CAN error count stayed at zero. The controller reported the same protection settings at revision 2 and the configured 10 °C Victron temperature. Writes remained available. The deployment involved no settings writes or firmware flash.

Replaying all 50 saved snapshots through the deployed render functions in the mocked DOM showed Shunt 4 live at +0.350 A, the other seven channels unavailable, a fresh current badge, pack current of 0.35 A and the configured 10 °C value. The replay used each snapshot’s server observation time.

The final rolling log had aged out the identity handshake. Checking the retained first post-restart WebSocket handshake confirmed the same controller and firmware boot identity. This corrected the observer’s initial boot comparison. Browser visual inspection was unavailable during this deployment.

## Cell numbering and responsive layout

Revision `489a0c5` passed 259 Mac host tests (nine Windows-only skips), all 76 frontend tests, and 264 Windows tests (four POSIX-only skips). The final stylesheet change in `4552782` passed a focused selector check. The deployed assets matched their committed hashes, and the broker kept its existing connection through the stylesheet update.

Native Chrome inspection used the deployed Windows dashboard in dark mode over an SSH forward.

| Viewport width | Observed result |
| --- | --- |
| 320 px | Settings showed both curves, the legend and voltage ranges without horizontal overflow. Debug stacked the serial controls and log, and long log lines wrapped. |
| 360 px | Dashboard showed two rows of two tabs, a compact pack summary and readable charts. The lowest-cell row and summary agreed on C13 at 3.323 V. |
| 1280 px | Dashboard, Settings and Debug panels aligned. All three Pack Settings headings used the same left alignment and text color. |
| 2560 px | The cell-voltage and shunt-current chart cards had equal heights. |

The browser console showed no JavaScript errors during inspection. The browser was returned to desktop mode with DevTools closed and Dashboard visible. The visual checks issued no controller writes, saves, disconnects or firmware actions.

After the initial dashboard-only restart, all 14 read-only acceptance checks passed across 49 authenticated WebSocket snapshots in 35.6 seconds. Controller and boot identity were preserved. All 16 cells and Shunt 4 stayed fresh, operating permission was enabled, and charge/discharge limits held at 200/250 A. The controller retained settings revision 2, reported zero CAN errors and advertised the configured 10 °C Victron temperature. Anonymous state access returned HTTP 401.

## Settings panels and Debug action history

Revision `fd5309e` passed 260 macOS tests (nine Windows-only skips), 265 Windows tests (four POSIX-only skips), all 81 frontend tests and all 12 structural checks. After a dashboard-only restart, the served HTML, JavaScript and CSS matched the committed hashes. Anonymous state access was denied.

All 14 read-only deployment checks passed across 49 authenticated WebSocket snapshots in 35.35 seconds. The controller kept its boot identity, protection revision 2 and saved limits. All 16 cells and the selected shunt stayed fresh. Operating permission stayed enabled with 200 A charge and 250 A discharge limits. The CAN error count stayed at zero. Temperature showed the configured 10 °C value.

Native Chrome showed Settings at 2560 px in light and dark themes, and Dashboard and Debug at desktop width in dark mode. Settings also passed inspection at 1280 px and 320 px. At 320 px the cell configuration and SoC panels stacked, and Debug history wrapped. Confirmed browser reads of capacity and SoC displayed “Got capacity” and “Got SoC” in Settings and in the corresponding Debug history rows. Dashboard and Temperature remained free of action history. The console recorded zero messages. The browser was restored to the desktop Dashboard in dark mode with DevTools closed.

This pass used the deployed V1 controller without settings writes or firmware flashing. Physical V2 and Cerbo-side checks were outside its scope.

## Protection editor readback and review

GUI revision `904c432` passed 266 macOS host tests (nine Windows-only skips), 86 frontend tests, 271 Windows tests (four POSIX-only skips) and all 16 structural checks. The deployed HTML, JavaScript and CSS matched the committed assets.

### Live V1 controller

In native Chrome, editing normal charge current from 200 A to 190 A marked the input red and **Unsent**, with **Device: 200 A** alongside it. **Read device** preserved the draft. **Review changes** displayed **200 → 190 A**. With operation enabled, **Set on device** remained disabled and displayed “Disable operation before setting limits.” **Discard edits** restored 200 A. Reading capacity displayed “Last action: Got capacity” with the original submission time of 20:46:45 on 9 December.

Settings labels, readbacks, review controls and the chart fit at desktop width and 320 px. The Dashboard showed the **Battery management** header and no action history. The browser console recorded zero messages. The browser was restored to the desktop Dashboard in dark mode.

All 14 read-only acceptance checks passed across 50 snapshots in 36.72 seconds. All 16 cells and the selected shunt stayed fresh. The controller retained its boot identity, protection revision 2 and 200 A charge / 250 A discharge limits. The CAN error count stayed at zero. This pass issued no physical Set, Disable or Enable commands and involved no controller reset or firmware flash. Central and protocol revisions were unchanged.

### Isolated simulator writes

Native Chrome exercised the production application, authentication and command broker with a synthetic serial controller. Setting normal charge current to 190 A produced a verified revision 3 readback and cleared the red draft. For a second Set of 180 A, the simulator deliberately returned 179 A. The broker reported an uncertain outcome and paused writes. The editor retained 180 A as a red **Unverified edit** beside **Device: 179 A**. An explicit **Read device** preserved the draft and the write pause.

## Dashboard readability and protection chart

Revision `5ed77d6` passed 266 macOS host tests (nine Windows-only skips) and all 86 frontend tests. The deployed static assets matched the committed files. The dashboard service and serial connection stayed active throughout deployment.

Native Chrome confirmed the **LOUP ENERGY** brand and **Battery Management System** subtitle at login and on the Dashboard. Dashboard and Settings fit the dark desktop viewport and the 320 px light viewport. Light desktop Settings and the 1280 px dark Dashboard also fit. Boxed device readings were legible. The solid charge curve, dashed discharge curve, dotted charge taper, hatched discharge taper and plain normal band were distinguishable in both themes. Hovering over Settings changed its background without underlining it.

On the live V1 controller, editing charge taper from 199 A to 190 A marked the draft red. **Read device** preserved the draft alongside the 199 A device reading. **Review changes** worked while operation was enabled, **Set on device** stayed disabled, and **Discard edits** restored 199 A. The console recorded zero messages. The browser was restored to the desktop Dashboard in dark mode with DevTools closed.

All 12 read-only acceptance checks passed across 25 snapshots in 22.22 seconds. The same controller retained every protection setting at revision 6. Operating permission stayed enabled with 200 A charge and 250 A discharge limits. All 16 cells and the selected shunt stayed fresh, and the CAN error count was unchanged. The checks issued no controller writes.

## Fixed chart scales and protection review dialog

**Host tests.** Revision `ea26a28` passed 266 macOS tests with nine Windows-only skips. All 89 frontend tests passed, including fixed axes, proportional near-zero shunt bars, equal-valued fresh reports, reduced motion and dismissal of a reviewed draft.

**Isolated simulator.** Native Chrome showed the ±300 A shunt scale on the dark desktop Dashboard and the patterned 0–300 A protection chart in light Settings. The login form and review dialog fit at 320 px. With operation enabled, the dialog displayed “Disable operation before setting limits.” beside the disabled Set button. After a simulated Disable, setting charge taper from 150 A to 140 A showed the pending state inside the dialog. Verified revision 3 cleared the draft. When a subsequent 190 A normal-charge request returned 189 A, the dialog closed, the editor retained 190 A as an unverified edit beside the 189 A device reading, and writes paused. Set remained disabled on reopening. The browser console recorded zero messages.

**Deployed V1, read-only.** All three served assets matched the committed hashes. The dashboard service and serial connection stayed active. On the dark desktop, Chrome showed the **Battery Management Portal** login subtitle, larger logo, spaced fields and subtle background. The Dashboard showed the 0.35 A shunt reading on the fixed ±300 A axis without a legend. Reviewing a charge-taper draft of 190 A against the device’s 199 A displayed the warning beside Set. Escape returned focus to Review. Discard restored 199 A. The browser was returned to the dark desktop Dashboard with DevTools closed.

All 12 live checks passed across 25 snapshots in 22.16 seconds. The same controller retained every protection setting at revision 6, including the 199 A charge taper. Operating permission stayed enabled with 200 A charge and 250 A discharge limits. All 16 cells and the selected shunt stayed fresh, the CAN error count stayed at zero and writes remained unpaused. The live checks issued no hardware writes.

## Password label, lock tiles and electric blue theme

Revision `c616e1e` passed 276 macOS host tests with 9 Windows-only skips and
all 89 frontend tests. An isolated headless Edge 158 window on Windows rendered
the Password label at 320 px, matching lock and limit tiles in both themes at
1440 px, and the Dashboard in both themes at 320 px without horizontal overflow.
The light Settings view rendered its graph and labels without script errors.
Both themes used the electric blue accent (#0066FF). The host rendered Arial,
the configured fallback for Helvetica.

All 12 read-only deployment checks passed over 25 snapshots in 22.28 seconds.
The three served assets matched the committed files. The same backend and
serial connection kept all 16 cell readings and the selected shunt fresh.
Protection revision 7 retained the 180 A charge taper, with operation enabled
at 200 A charge and 250 A discharge. CAN error counts stayed steady and
writes remained available. The operator’s existing window stayed open with
its drafts undisturbed.

## Bahnschrift typeface

At revision `e523daf`, all 89 frontend tests passed. On Windows, Edge 158
reported the installed Bahnschrift family and the Bahnschrift-Bold face.
Desktop inspection covered the dark Dashboard and light Settings page. The
Dashboard fit at 320 px and 1440 px in both themes, and Login fit at 320 px.
The lock and current-limit tiles stayed aligned. No JavaScript errors appeared.

All nine read-only deployment checks passed. The three served assets matched
the commit and anonymous state access returned HTTP 401. The serial session
stayed connected, all 16 cells and the selected shunt stayed fresh, and
protection revision 7 retained its 180 A charge taper and active 200 A charge
and 250 A discharge limits. The deployment kept the existing app window and
backend running and issued no controller settings writes.

## 10 December 2026 — Settings readbacks and display timing

Before revision `6a5f40e`, a Windows Edge trace recorded 44 renders with
missing SoC, 14 with unavailable limits and 7 with a controller-status warning.
The browser’s wall clock trailed the server’s observation timestamp by 1–9 ms.
With freshness measured on the snapshot clock, all 41 traced renders in 30 seconds
showed SoC and limits without the warning. The macOS suite passed 276 tests
with 9 Windows-specific skips, and all 95 frontend tests passed.

Windows Edge showed the green verified-port badge, operating controls at the
top of Settings, and nine matching protection and geometry readback boxes.
Reading and reviewing a 179 A draft preserved its 180 A BMS readback. Set stayed
disabled while operation was enabled, and Discard restored 180 A. Reading cell
configuration also preserved a 315 Ah draft beside the 314 Ah BMS value. The
preview used the available panel height and labelled every 0.1 V from 2.9 to
3.7 V. Checks at 1440 px and 320 px found no horizontal overflow or script errors.

All 12 read-only deployment checks passed across 25 snapshots in 22.48 seconds.
Three served assets matched the commit and anonymous state access returned 401.
The same backend and serial connection retained revision 7, the 180 A charge
taper and enabled 200 A charge / 250 A discharge limits. All 16 cells and
the selected shunt stayed fresh, CAN error counts held steady, and writes
remained available. Validation issued no controller settings writes.

## 10 December 2026 — Automatic geometry reads and draggable limit curves

At `26023fe`, all 14 deployment checks passed over 65 snapshots in 77.27 seconds.
The shared backend poll refreshed geometry 27 times. The longest interval was
3.18 seconds, and a 315 Ah draft survived refreshes beside the 314 Ah readback.
A simulated stale receipt rendered amber. Windows Edge displayed **MASTER ENABLE**
with status **ENABLED** and one **Disable Operation** button. The preview marked
the firmware cutoffs at 3.000 and 3.550 V, and the dashboard cell chart displayed
0.1 V ticks from 2.9 to 3.7 V. The planned backend restart preserved the controller
boot identity, trusted SoC and operating permission.

The separate UI commit `94f7cfc` passed 280 macOS host tests with nine Windows-only
skips and all 101 frontend tests. In native Edge, a mouse drag changed the charge
taper draft from 130 A at 3.400 V to 120 A at 3.410 V. The readback stayed at
130 A. Read preserved the draft, Review kept Set disabled while operation was
enabled, and Discard restored the readings. Typing 125 A moved the handle, and
arrow keys adjusted the draft to 124 A at 3.401 V. At 320 px a touch drag changed
the discharge taper draft from 200 A at 3.150 V to 190 A at 3.160 V. Desktop
and mobile renders showed all four handles without overflow or script errors.

The static update passed all 12 read-only checks across 25 snapshots in
22.45 seconds. The same backend and serial session retained protection revision
9, the 130 A charge taper and enabled 200 A charge / 250 A discharge limits.
All 16 cells and the selected shunt stayed fresh. CAN error counts held steady,
and anonymous state access returned 401. The tests issued no settings writes
or operating-permission changes.

## 10 December 2026 — 24P capacity, cutoff readbacks and serial history

GUI `d6c4efa` passed 294 macOS host tests with nine Windows-only skips and all
105 frontend tests. Native Windows Edge showed Courier New digits and Bahnschrift
headings. The 1440 px light and dark layouts and the 320 px layout fit without
horizontal overflow or JavaScript errors.

The low and high hard cutoffs showed 3.000 V and 3.550 V with green matching
readbacks. Keyboard input could not change either field. With operation enabled,
MASTER ENABLE showed green **ENABLED** and the red hint “To alter settings first
disable here”. A browser-only disabled-state check showed red **DISABLED** and
green “Edit settings below”. A 314 Ah × 24 draft previewed 7,536 Ah beside the
physical 6P readback. The older-capability check retained the 2,000 Ah ceiling.
Mouse, keyboard and touch edits worked on the graph. Read preserved edits,
Review kept Set disabled while operation was enabled, and Discard restored the
device readings. These browser checks issued no settings writes.

The live backend retained 100 serial records. A 1,000-record browser fixture
also retained 100, including distinct receipts with identical timestamps and
text. Rollover reused surviving rows, identical updates reused every row, and
hidden Debug produced no log DOM updates. Clear left zero rows until the next
receipt appeared once.

After verifying application and NVS backups, the deployment flashed Central
`6590daa` and restarted the GUI backend once. All 15 final checks passed. The
controller retained 16S6P at 1,884 Ah and protection revision 9 with a 130 A
charge taper. SoC was restored to 80.09% and operating limits to 200 A charge
and 250 A discharge. The 65-second observation recorded no CAN transmit errors.

### Numeric typography rollback

Dashboard readings, Settings inputs and chart labels again use the shared
Bahnschrift font stack. The Debug serial log uses its original Consolas-first
monospace stack. All 105 frontend tests passed, including cutoff readbacks, master
status, capacity negotiation, curve editing and log rollover.

### Compact settings, pack status and page motion — 10 December 2026

The four cell-voltage input/readback groups use a two-by-two grid. Native
Windows Edge verified that layout at 1440, 1024 and 768 px, and a single column
at 320 px. At 1440 px the Protection panel shrank from 721 to 499 px (31%).
The graph stretches beside the form on desktop and has a bounded 280 px height
when stacked. All four widths retained the locked hard cutoffs and four graph
handles, with no horizontal overflow or JavaScript errors.

The Pack status badge uses larger high-contrast text. Native Windows measured
23.92 px type and approximately 7:1 contrast for the tested charging/discharging
states in light and dark themes. Its small arrow moves down for charging and
up for discharging. Browser-only fixtures verified that idle, stale and
disconnected states stop the animation. These fixtures did not operate the pack.

Login reveals the dashboard with a 220 ms fade. Tab changes use a 160 ms fade
and 5 px vertical slide. Native animation events confirmed both effects and
that telemetry renders do not replay them. Reduced-motion preferences suppress
the arrow and both transitions. Logout clears telemetry and hides the dashboard
without waiting for an exit animation. The arrow (`48df99c`) and page transitions
(`13309bd`) have separate rollback commits; both reverse patches apply cleanly
with the subsequent graph fix present.

Native inspection found that the Unsent prefix could wrap and resize the chart
during a drag. Fix `f96a4d5` captures the gesture's coordinate transform and axis
dimensions at pointer-down. This prevents reflow from changing the draft's
amperes or millivolts mid-gesture. A regression test also checks that the next
gesture uses the new dimensions. All 107 frontend tests passed.

After deployment, native mouse input produced exactly 120 A at 3.410 V,
keyboard input produced 124 A at 3.401 V, and 320 px touch input produced
190 A at 3.160 V. Read retained the draft, Review kept Set disabled while
operation was enabled, and Discard restored the current readings. No browser
test wrote controller settings. All 15 read-only integration checks passed,
including matching served assets, unchanged geometry/protection, fresh cells
and shunt, trusted SoC, 200/250 A limits, and the 100-record serial ring. Static
deployment retained the existing backend process and serial connection.

### Login visibility and static pack badge — 10 December 2026

Revision `3cdf156` supersedes the preceding motion presentation. An isolated
native Edge inspection launched in the operator's active Windows Remote Desktop
session reported `prefers-reduced-motion: reduce`. Before this change, both
dashboard and page animation names were `none`, explaining why the transitions
were not visible in that session. The earlier native inspection ran outside the
interactive session and did not reproduce that preference.

The explicitly requested login fade now uses opacity alone for 1.5 seconds,
including under reduced motion. Native samples in the active Windows session
progressed from approximately 0 opacity through 0.46 at 706 ms to 1 at 1.5 s,
with no transform. Tab slides remain suppressed under reduced motion; the
no-preference check retained the existing tab animation. Windows preferences
were not changed.

Charging and discharging retain their larger coloured badges without an arrow
or animation in either motion mode. The low and high hard cutoffs now occupy
the left column, with their corresponding taper thresholds on the right.
Native 1440/768/320 px checks confirmed the field order, read-only cutoffs,
readbacks and absence of horizontal overflow or JavaScript errors. All 107
frontend tests passed. All 15 read-only live checks passed after static
deployment, with unchanged protection settings, geometry, operating limits,
backend process and serial session. No controller settings were written.

### Uniform pack readbacks and Remote Desktop transitions — 10 December 2026

Revision `979d29a` changes the header to **User: username**. Cell configuration
has a boxed **Current: 1884 Ah** readback in its heading, replacing the redundant
bottom draft-capacity label. Shunt direction uses a matching **Current: Normal**
or **Current: Reversed** box. Both values come from the BMS. Draft edits preserve
those reported values and show **Unsent**. Fresh matching values are green;
known stale values are amber. Pending or unresolved writes cannot imply a
confirmed match. Supported controllers now share automatic SDIR reads through
the existing backend polling loop.

The user's subsequent motion preference supersedes the previous reduced-motion
behaviour: the login fade lasts one second, and tab slides run even when the
Remote Desktop session requests reduced motion. The static Pack badge remains.
Native Edge in the active Windows session confirmed a 1.0 s login fade and a
0.16 s tab animation with a nonzero slide transform while reduced motion was
reported. The OS preference itself was not changed.

All 298 host tests and 109 frontend tests passed, with nine Windows-specific
host skips. Native 1440/768/320 px inspection confirmed the username, boxed
readbacks, removed duplicate label, and no horizontal overflow or script errors.
Browser-only draft, stale and disconnected fixtures retained actual BMS values
and showed the appropriate unsent, amber or unavailable states. No test submitted
a controller settings write.

Deployment restarted the installed backend task once to enable direction
polling. Sixty snapshots over 65.35 s contained 23 distinct direction receipts;
maximum direction and geometry ages were 2.97 s and 3.06 s. All eleven sustained
checks and fifteen final integration checks passed. The pack remained 16S6P,
1,884 Ah, Normal direction, protection revision 9 with a 130 A charge taper,
trusted SoC and enabled 200/250 A limits. Cell/shunt data stayed fresh and the
CAN transmit error count stayed at zero. No firmware change was made.

The subsequent UI refinement at `1381b7a` renames the panel **Pack Capacity
Setting** and uses **Currently:** for both capacity and direction. Tab entry
is horizontal: later tabs enter from the right, earlier tabs from the left,
over 16 px and 160 ms. Rapid navigation cancels the previous entry; selecting
the active tab or receiving telemetry does not replay it. All 110 frontend
tests passed. Native Windows checks at 1440/320 px, with reduced motion still
reported, verified both directions, rapid cancellation, zero vertical movement,
no horizontal overflow during animation, green readbacks and the one-second
login fade. All fifteen integration checks passed again. This static deployment
retained the existing backend process and serial session.

### Live SoC readback, directional bar and chart sizing — 10 December 2026

Revision `de417b7` adds the **Currently: x%** box to State of Charge. It shows
the reported BMS value, independently of the anchor input. Green requires a
fresh, verified, trusted and resolved value. A known value becomes amber after
the existing six-second live deadline, including when snapshots stop arriving.
Untrusted, disconnected, pending and unresolved states cannot claim green
confirmation. Anchor confirmation still requires the correlated RAM/NVS
acknowledgement and a newer measurement; subsequent integration need not match
the original anchor exactly. Settings numeric inputs use normal weight, boxed
readbacks use medium weight, and large protection inputs retain modest emphasis.

Revision `131799f` increases the Dashboard SoC track from 10 to 16 px. A clipped
highlight crosses the filled portion every two seconds, left to right while
charging and right to left while discharging. The fill continues to represent
actual SoC. Idle, stale, untrusted and disconnected states stop the animation;
telemetry updates do not restart it. The Pack badge remains static. Following
the user's Remote Desktop preference, the bar animates even when that session
reports reduced motion. Motion is confined to the `.soc-fill::after` animation;
setting that animation to `none` disables it without changing the fill or SoC
readback. A full revert of `131799f` after the temperature-tile change needs
the subsequent script version and temperature tests retained during resolution.

All 298 host tests and 113 frontend tests passed, with nine Windows-specific
host skips. Native Windows Edge inspection in the active Remote Desktop session
confirmed the green live SoC box, light/dark styling and 1440/768/320 px layouts
without horizontal overflow or JavaScript errors. Browser-only fixtures verified
timer-driven expiry, untrusted/paused/disconnected states and an unsubmitted
anchor draft. Native animation samples verified both bar directions, unchanged
animation identity across telemetry renders, stopped states and accurate 0/100%
fills. These fixtures did not change hardware current, trust or SoC.

Native resizing exposed SVG intrinsic-height feedback in the protection graph:
returning from 320 to 1440 px left the graph 545 px high. Revision `dd2f985`
adds size containment so the grid controls the graph. Repeated width changes
now restore its 220 px desktop height (280 px on stacked narrow layouts), with
no overflow. Native mouse, keyboard and 320 px touch regression checks passed:
120 A at 3.410 V, 124 A at 3.401 V and 190 A at 3.160 V respectively. Read retained
drafts, Review kept Set disabled during operation, and Discard restored BMS
values. No test submitted a controller setting write.

All fifteen read-only live integration checks passed after static deployment.
Served assets matched, the same backend process and serial session remained
active, and geometry, protection revision 9, direction and 200/250 A operating
limits were unchanged. SoC remained trusted, cells and the selected shunt stayed
fresh, and the serial history remained bounded to 100 records. No firmware
change or backend restart was required. Raw evidence remains privately on the Mac.

### Dashboard average temperature — 10 December 2026

Revision `001764d` replaces the Pack's Remaining Ah tile with **Average
temperature** in °C. The verified external-temperature profile displays its
advertised 10°C setting. This is a configured
value, not a sensor measurement, so it does not expire with measurement traffic.
Disconnecting or losing verification makes the tile unavailable.

For supported V2 protection firmware, the average includes finite, in-range
heatmap channels 0–15 per node, including legitimate zero readings. Reserved
slots are excluded. A temperature array must accompany the controller's
conditional all-channel thermal summary before it is accepted. Fresh TEMP alone
cannot validate retained readings. The average expires when thermal summaries
stop or the array exceeds fifteen seconds. Profiles without that validity
evidence show Unavailable. RCAP and its serial/integration contract are unchanged.

All 115 frontend tests and 298 host tests passed, with nine Windows-specific
host skips. Native Windows Edge displayed 10°C in light and dark modes at desktop
width and checked 1440/768/320 px layouts without overflow or script errors.
Disconnected and unverified browser fixtures displayed Unavailable. A V2 browser
fixture averaged −4, 0 and 10°C to 2.0°C while excluding reserved channels, then
became unavailable when its thermal summary expired. This was simulated evidence,
not a physical V2 temperature test. The initial fixture used receipt timestamps
later than its observation timestamp and was correctly rejected; aligning those
timestamps with the backend contract made the intended averaging check pass.

All fifteen read-only live checks passed after deployment. The static update
retained the backend process and serial session, unchanged BMS settings, trusted
SoC, fresh cells/shunt and enabled 200/250 A limits. No controller settings or
firmware were written. Notes and raw evidence remain privately on the Mac.

### Audit repairs and native Windows verification — 10 December 2026

Implementation `dbcbc7d176593d3259259b1aee440c9f994c5cd2` was deployed alongside
Central `a8c7664f9633cee103b3c683b0061610a0ce5c9a`. Controller mutations carry the
displayed context and are rechecked inside the serial write lock. Connection
changes and recovery acknowledgement also bind their displayed context. Queued
snapshots preserve their observations. SoC trust is independent of operating
permission, and Enable uses negotiated controller readiness. Measured discharge
current and power are negative. Missing/expired voltage and locks cannot appear
healthy. See [the API contract](ACCESS_AND_COMMANDS.md#binding-an-operator-request-to-its-controller).

All 317 host and 119 frontend tests passed, with nine Windows-specific host
skips on macOS. Native Windows Edge checks passed for live values, controller
binding in the request body, browser-only negative-current/power fixtures,
partial pack voltage rejection, expired measurements/locks/SoC and no script
errors. Dashboard, Settings and Debug had no overflow at 1440 and 320 px.
These fixtures submitted no controller setting writes.

The Debug regression passed actual wheel scrolling, frozen text and position
after more than 100 live arrivals, tab return, keyboard Jump to latest, resumed
following, manual bottom, Clear, and bounded 1440/768/320 px layouts. All 14 log
checks and nine audit browser checks passed.

The firmware deployment required a coordinated backend restart. All 17 final
live integration checks passed with matching served assets, verified firmware,
unchanged protection/geometry/direction, trusted SoC, fresh cells/current,
enabled bounded limits and zero controller-reported CAN transmit errors.
The normal Windows startup task was restored and remained running. Temporary
inspection resources and transfers were removed; private evidence remains on
the Mac. Receiver and physical V2 qualification are recorded separately by
Central and were not established by these GUI checks.
## Cerbo extrema and master-hold follow-up — 10 December 2026

GUI `bdaab7938eeb7caba9491e62ff073cb1da869eae` is deployed with Central
`e947a35998469dd8b86ac1c60511d403b314ec00`. The incident's zero limits were actual
controller readback. The GUI now distinguishes master permission from
directional limits, shows the fresh negotiated hold reason, clears stale cell
extrema, and permits an explicit capability-gated `GET+C2FL` diagnostic read.

All 320 host tests and 122 frontend tests passed; nine Windows-only host tests
were skipped on the Mac. Eleven native Windows browser checks passed for
retained CAN hold reason, independent charge/discharge limits, older-firmware
fallback, stale master/extrema data, and desktop/mobile layouts without errors
or overflow. These isolated browser fixtures made no controller writes.
Eighteen final live integration checks passed. The restarted backend verified
the new controller, preserved settings, and fresh enabled operation. Retained
CAN diagnostics were read successfully through the authenticated broker.

Private evidence stays on the Mac under
`~/.local/state/le-bms-remote/beelink/endpoint-extrema-20261210/`. Physical receiver
inspection and endpoint enforcement remain distinct from browser validation.

## Automatic CAN recovery controls — 10 December 2026

GUI `a7ba642c47eaa754cea7a62b1db6c69c2b89e02c` is deployed with Central
`6cf62a8fd13ee0505cb69640c7f605d7c1476781`. Negotiated `can2_auto_recover`
uses coherent fresh permission and source readback to show **RECOVERING**.
Setting writes and open protection reviews are blocked while recovery is pending
or unknown. **Disable Operation** cancels recovery even during write quarantine
or another pending settings action. Applied Disable invalidates old permission,
source and limit observations until fresh readback confirms cancellation. The
browser never automatically sends Enable; firmware owns recovery.

All 322 host tests and 124 frontend tests passed, with nine Windows-only host
tests skipped on macOS. Thirteen native Windows browser checks passed: live
values, displayed controller binding, pending recovery, zero limits, a valid
unsent protection draft, blocked geometry/direction/SoC writes, cancellation
during quarantine or another request, manual disable, unknown recovery, older
firmware, and 1440/320 px layouts without overflow or script errors. A first
legacy fixture used the wrong feature-property name; correcting the fixture to
`can2_auto_recover` established the intended older-firmware test. No product
change was needed. Browser fixtures submitted no hardware writes.

Nineteen final live integration checks passed with matching deployed assets,
unchanged settings, fresh cells/current, trusted SoC, zero CAN errors and enabled
bounded limits. A live manual-disable observation remained off beyond ten
seconds before deliberate re-enable. Actual CAN fault/reconnect testing remains
a physical follow-up, separate from host fault injection and browser fixtures.

Raw evidence remains privately on the Mac under
`~/.local/state/le-bms-remote/beelink/can-recovery-20261210/`. The normal dashboard
startup task remains enabled. Existing app windows need refreshing or reopening
to load the new controls.
