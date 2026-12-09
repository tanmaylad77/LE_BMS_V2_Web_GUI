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
