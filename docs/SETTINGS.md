# Controller settings

Open **Settings** on a verified controller to view its protection limits. The fields use volts per cell (three decimal places), amperes and whole degrees Celsius. The **Pack Capacity Setting** panel groups geometry and capacity. **State of charge** groups SoC and shunt direction. **MASTER ENABLE** shows the current operating status and one operator action. A fresh DISABLED status offers **Enable Operation** when the controller is ready. If Enable is blocked, Settings shows the current reported cause, including a pack configuration mismatch. A trusted 0% SoC is a valid reading. An ENABLED or unavailable status offers **Disable Operation** on a supported, verified connection. On a V1 controller with automatic CAN recovery, **RECOVERING** means both limits are held at zero while the controller checks the link. **Disable Operation** cancels recovery and leaves operation off until an operator enables it. Pending recovery closes the review dialog and keeps unsent edits. Readbacks remain available. Settings shows a brief command result. **Debug → Actions** contains recent command outcomes and the write recovery controls.

| Setting | V1 | V2 |
| --- | --- | --- |
| Low and high cell voltage taper/recovery thresholds | Editable | Editable |
| Normal and taper current, separately for charge and discharge | Editable | Editable |
| Low and high temperature recovery, separately for charge and discharge | External monitoring | Editable |
| Hard cell-voltage cutoffs | Superuser with `txn_hprm` | Superuser with `txn_hprm` |
| Critical current and applicable temperature cutoffs | Fixed by firmware | Fixed by firmware |

The Cell voltage panel pairs each hard cutoff on the left with its taper threshold
on the right. The low pair appears first, followed by the high pair. On narrow
screens the fields stack in that order, each with its BMS readback. With the superuser role and the negotiated capability, enter hard cutoffs from 2.500 through 3.650 V in 0.001 V steps. Both taper thresholds must lie strictly between the cutoffs and increase from low to high. The 16S window must contain at least one pack voltage representable in 0.1 V steps. Other roles see read-only cutoffs. Each **Currently** box shows the applied value and turns amber when stale.

These fields correspond to the original desktop parameter editor. The GUI reads the controller before populating values. Older verified firmware supports individual parameter reads through **Read from BMS**, with editing unavailable. Editable protection settings require `txn_prms` and the matching `prms_v1` or `prms_v2` schema. Viewers can inspect the shared cached readings. [Original desktop parameters](https://github.com/tanmaylad77/CentralUnit_ConfigTool/blob/eeeb45b33e004f523fffb8f5bb2a61fcbe6f0be9/bms_stateclass.py)

Keep interface copy concise and operator-facing. Label controls and report outcomes directly. Explain actionable errors and immediate consequences of an action in the interface. Keep tutorials, policy background and engineering notes in the guide.

## Choosing a taper mode

Controllers advertising `soc_ramp` support up to 300 A charge and 400 A discharge. Changing firmware preserves the saved limits. Factory defaults remain 200 A and 250 A. Select **Cell voltage** for voltage taper or **State of charge** for SoC taper. The SoC preview shows 0–100% horizontally. Its two dots set a normal current vertically and a threshold horizontally in 0.01% steps. The discharge threshold must be above 0% and below the charge threshold, which must be below 100%.

At the default 10% and 90% thresholds, discharge tapers from normal at 10% to zero at 0%, and charge tapers from normal at 90% to zero at 100%. Each direction rounds down to whole amperes. If Central reports untrusted SoC it uses the stored voltage taper currents. Those currents remain editable in SoC mode and each must stay below its normal current. Both modes retain the hard voltage cutoffs, latch recovery, temperature checks and operating permission. Changes take effect through the existing review and verified Set workflow.

## Voltage-only preview

The plot beside **Protection limits** updates as you edit. The vertical scale is 0–400 A on dual-mode firmware and 0–300 A on earlier firmware. It shows permitted-direction current against per-cell voltage, with the discharge taper below the normal band and the charge taper above it. The voltage axis normally spans 2.9–3.7 V. It extends down to include a lower applied or proposed cutoff. Red vertical lines mark the firmware’s reported low and high hard cutoffs within that range. A proposed hard cutoff adds a dashed marker. The legend shows applied and draft values separately. A dashed curve and diagonal hatching identify discharge. A solid curve and dotted taper region identify charge. The normal band has a plain fill. Charge uses the highest cell and discharge uses the lowest. Each taper follows Central’s integer-millivolt and whole-amp calculation, including the step to normal current at recovery. After a cutoff the affected direction stays inhibited until recovery. Actual operating limits also depend on firmware gates and temperature where measured.

On a verified, editable controller, drag a normal-current dot vertically to change
amperes. A taper dot adjusts its recovery voltage horizontally and its taper current
vertically. Both the graph and input fields show the same draft. Tab to a dot and
use the arrow keys for steps of 1 A or 1 mV, or hold Shift for steps of ten.
Hard cutoffs can be edited only through the numeric fields. **Discard edits** restores the BMS readings.
**Review changes** and **Set on device** remain separate operator actions.

Invalid or incomplete proposals clear the curves. Editing the preview sends no command. A source comparison against Central’s compiled voltage policy covered 23,436 direction/voltage comparisons across 18 parameter sets, including adjacent thresholds and zero taper current.

Under **Pack Capacity Setting**, each geometry input has its own BMS readback. Firmware advertising `txn_pc10` accepts tenths of an Ah. For example, 314.1 Ah × 6P is 1,884.6 Ah. The transaction carries 3141:16:6 and its verified pack readback carries 18846 tenths of an Ah. The dashboard displays Ah throughout. Older firmware uses whole-Ah inputs.
New geometry accepts 16 series, 1–24 parallel and 1–2,000 Ah per cell. The
total is cell Ah × parallel. A verified controller advertising
`pack_capacity_10000` accepts up to 10,000 Ah, including 314 Ah × 24 = 7,536 Ah.
Earlier controllers accept up to 2,000 Ah. Existing 25–64-parallel records
within that earlier capacity limit remain readable. Current V1 operating firmware accepts verified, coherent 16S geometry, including 226 Ah × 6P = 1,356 Ah. Older operating builds can report a geometry blocker after a capacity change.
The **Currently:** box in **Pack Capacity Setting** shows the latest capacity reported by the BMS in Ah. Editing
the geometry leaves this readback visible. The **Currently:** box beneath Shunt direction shows
the reported **Normal** or **Reversed** setting beside the operator’s selection.
The backend polls for supported geometry and direction readings every three
seconds and shares them with viewers and operators. Each pending read finishes
before another poll for the same setting starts. Known expired readings show
**Stale** in amber. A pending or unverified write cannot produce a green match.
**Read from BMS** fetches the current geometry and preserves edits. Controllers
with the older capacity-only interface retain **Read capacity**.

The **State of charge** header shows the latest BMS percentage to two decimal places.
Green means the estimate is trusted and its supporting readings are fresh. After six
seconds a retained reading shows **Stale** in amber. Editing the anchor leaves the
readback visible. A confirmed anchor waits for the next BMS measurement, which can
already differ from the anchor as the pack charges or discharges.

## Read, review and set protection limits

1. **Read from BMS** refreshes the boxed device readings beneath the editable values. **Last Synced** shows the BMS read time. A green **Currently** box means the entered value matches a fresh verified reading. Amber **Stale** boxes identify readings at least 60 seconds old. An unsent input stays red beside an amber stale readback. An unresolved write keeps its red diagnostic and shows the age status in text. Unavailable values cannot show a match. The device value is what the controller reports from RAM. A storage fault is shown separately.
2. Edit the desired values. A red field and **Unsent** or **Invalid edit** label identify a draft. Reads and telemetry refreshes preserve the draft. **Discard edits** copies the displayed device values back into the inputs.
3. Select **Review changes** to read the device again and compare each current value with its proposed replacement. Review opens a modal dialog and sends only reads. It works while operation is enabled. Close or press Escape to return to the draft. Opening Review again reads the controller again. Editing a field or receiving a different settings revision requires another review.
4. To apply the reviewed values, use **Disable Operation** on controllers that support it. Wait for fresh inhibited permission and both zero current limits observed after the controller acknowledges Disable. Select **Set on device** in the review dialog. The dialog shows the pending status until the broker returns a result. Enabling operation afterward is a separate operator action.

The broker binds Set to the reviewed controller connection and expected settings revision. It checks operator access and safety conditions before handing off the write. Confirmation requires the correlated acknowledgement with verified RAM and NVS scopes, then a separate full matching settings readback at the new revision. On firmware with `txn_hprm`, repairing a protection storage fault requires a superuser to review and set the complete configuration, including both cutoffs. Ordinary saves preserve both device cutoffs. A failed or uncertain write leaves the draft visible. An uncertain write also pauses further writes for recovery in Debug.

**Last action** uses the broker submission time in the browser’s local time zone. A confirmed Set identifies its verified revision. If a later read fails or another operator changes the settings, the device readback and status show that separately. Changing controller, reconnecting or logging out clears the draft and feedback. The shared header uses **Battery Management System** for both controller families. Debug shows the verified model and firmware.

For authenticated command API clients, send the opaque `command_control.controller_context` from the snapshot used to review the proposal as `controller_context` beside `command`. Every controller SET requires this binding. Existing PRMS clients can also use the previous `protection_context` field for PRMS. A missing or outdated context returns HTTP 409. Start a new review on the current controller. A confirmed response includes `operation.verified_settings` from the checked device readback. A deliberately submitted full set with unchanged values advances the revision after successful verification.

The V1 operating build and V2 with a stored protection record start inhibited on reboot. V2 with no record retains its earlier boot behavior. Protection-limit writes leave shunt direction and estimated SoC intact. Changing pack geometry or shunt direction can invalidate the SoC estimate. If the controller reports it as untrusted, use **Anchor SoC** with a known starting value on profiles that support anchoring. The protection editor covers the desktop protection parameters. Operating mode selection, contactor control and balancing configuration are outside this editor. [Central protection settings contract](../../LE_BMS_A_V2_Central/docs/PROTECTION_SETTINGS.md)

## Host validation

The Mac host suite exercises V1 and V2 schema negotiation, range/order validation, stale revisions, authorization, inhibition, storage faults, and mandatory full readback. Mocked-DOM frontend tests exercise signed V2 temperatures, V1 field visibility, the read-only legacy display, revision changes during review, and explicit storage-fault repair. The suite passed 259 tests with nine Windows-only skips. The separate Node run passed all 72 frontend tests. No live-system or browser visual validation was performed for this GUI revision on the Mac.

## Windows deployment and live V1 validation, 9 December 2026

The Windows suite passed 264 tests with four POSIX-only skips. The deployed service served `index.html`, `app.js` and `styles.css` with hashes matching GUI commit `d3975aa`. An anonymous state request returned HTTP 401.

The authenticated production broker read and saved the following settings on V1 Central firmware `df4aed2`. The low and high cell thresholds stayed at 3.150 V and 3.400 V throughout.

| Controller revision | Normal charge / discharge | Taper charge / discharge | Verified result |
| --- | --- | --- | --- |
| 0 | 200 / 250 A | 150 / 200 A | Initial complete controller readback |
| 1 | 199 / 249 A | 149 / 199 A | Inhibited save confirmed in RAM and NVS, followed by complete readback. A controller-only reset produced a new boot ID, identical settings and inhibited permission. |
| 2 | 200 / 250 A | 150 / 200 A | Approved limits restored and read back |

The broker rejected invalid current and voltage values, noncanonical payloads, a wrong-profile proposal and a stale revision-0 save. After restoration, the provisional SoC estimate resumed at 80.03%. Operation was explicitly enabled after a fresh zero-limit CAN batch.

Across 55 samples in 60 seconds, the reported charge and discharge limits held at 200 A and 250 A. All 16 cell readings and the selected shunt stayed fresh. Pack telemetry showed 53.33 V and +0.35 A, the CAN error count stayed at zero, and the authenticated WebSocket agreed with the API. Browser visual inspection, physical V2 thermal tests, voltage trips, load changes and a whole-pack power cycle remain unverified in this run.

## Hard-cutoff release validation, 11 December 2026

GUI `b0db447` and Central `8f95e59` were deployed together. Validation passed
339 host tests, 126 frontend tests, eleven native Windows browser checks and
fourteen live integration checks. Native browser inspection covered admin
read-only cutoffs, superuser editing, invalid values, boundary-value Review,
unchanged device readbacks and desktop/mobile layout. Live HTTP requests
confirmed that admin cannot submit HPRM and that out-of-range superuser values
are rejected before serial transmission.

The changed 1356 Ah pack at trusted 0% SoC now offers Enable when the controller
reports ready. Operation was left manually disabled. Existing protection and
geometry settings were retained. Browser proposals were discarded without
writing live cutoffs; changed-cutoff writes and persistence were tested against
production firmware methods on the host. Deployment evidence and captures are
retained privately on the coordinating Mac.

## Roll back graph editing

To remove the draggable and keyboard controls from the release, revert commit
`94f7cfc` with `git revert 94f7cfc` and deploy the resulting dashboard assets.
The preceding checkpoint, `26023fe`, includes automatic geometry polling, stale
readback colors, MASTER ENABLE, the hard cutoff lines and the fixed cell voltage
axis. Those features and the normal input-based Settings editor remain available.
The reverse patch was checked against the deployed graph-editing revision. The
live installation continues to use the draggable controls.
