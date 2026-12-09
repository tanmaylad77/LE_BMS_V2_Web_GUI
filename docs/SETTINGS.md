# Controller settings

Open **Settings** on a verified controller to view its protection limits. The fields use volts per cell (three decimal places), amperes and whole degrees Celsius. The **Cell configuration** panel groups geometry and capacity. **State of charge** groups SoC and shunt direction. **Charge and discharge** holds the separate operating permission controls. Available controls follow controller capabilities. Settings shows a brief command result. **Debug → Actions** contains recent command outcomes and the write recovery controls.

| Setting | V1 | V2 |
| --- | --- | --- |
| Low and high cell voltage taper/recovery thresholds | Editable | Editable |
| Normal and taper current, separately for charge and discharge | Editable | Editable |
| Low and high temperature recovery, separately for charge and discharge | External monitoring | Editable |
| Critical voltage, current and applicable temperature cutoffs | Read-only | Read-only |

These fields correspond to the original desktop parameter editor. The GUI reads the controller before populating values. Older verified firmware supports individual parameter reads through **Read settings**, with editing unavailable. Editable protection settings require `txn_prms` and the matching `prms_v1` or `prms_v2` schema. Viewers can inspect the shared cached readings. [Original desktop parameters](https://github.com/tanmaylad77/CentralUnit_ConfigTool/blob/eeeb45b33e004f523fffb8f5bb2a61fcbe6f0be9/bms_stateclass.py)

Keep interface copy concise and operator-facing. Label controls and report outcomes directly. Explain actionable errors and immediate consequences of an action in the interface. Keep tutorials, policy background and engineering notes in the guide.

## Voltage-only preview

The plot beside **Protection limits** updates as you edit. It shows permitted-direction current against per-cell voltage, with the discharge taper below the normal band and the charge taper above it. Charge uses the highest cell and discharge uses the lowest. Each taper follows Central’s integer-millivolt and whole-amp calculation, including the step to normal current at recovery. After a cutoff the affected direction stays inhibited until recovery. Actual operating limits also depend on firmware gates and temperature where measured.

Invalid or incomplete proposals clear the curves. Editing the preview sends no command. A source comparison against Central’s compiled voltage policy covered 23,436 direction/voltage comparisons across 18 parameter sets, including adjacent thresholds and zero taper current.

## Review and save

1. Edit the desired fields and select **Review changes**. The service reads the controller again. The review lists each changed value in engineering units.
2. On a controller with operating permission, use **Disable operation** separately and check the charge and discharge limits are zero. Saving requires a verified operator or admin session, a fresh complete settings read, current zero-limit observations and, where applicable, inhibited permission.
3. Select **Save changes**. The service sends the complete proposal with its expected revision in a single correlated transaction. It checks the acknowledgement’s boot, transaction ID, new revision, and RAM/NVS scopes, then reads back and compares every setting. A stale revision requires another review. An unknown or inconsistent result pauses writes for reconciliation with PRMS and SOUR.
4. Review the saved values. **Enable operation** remains a separate deliberate action on supported controllers.

In the web editor, telemetry refreshes preserve dirty fields and replace untouched fields with the latest readings. A changed baseline invalidates the reviewed proposal. Changing controller, reconnecting or ending the session clears the draft. The UI normally saves changed values. If the controller reports a protection storage fault, the operator can review and resave the displayed valid set to repair its record. The authenticated command API also accepts a validated full set with unchanged values, which advances the revision after a successful write.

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
