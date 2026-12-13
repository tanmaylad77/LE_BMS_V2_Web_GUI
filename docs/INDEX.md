# Web GUI documentation

- [Protection settings, readback and desktop parameter coverage](SETTINGS.md)
- [Loup Energy dashboard, live V1 shunt and browser validation](DASHBOARD_VALIDATION_2026-12-09.md)
- [9 December 2026 V1/V2 profiles, settings and host validation](V1_GUI_2026-12-09.md)
- [LE_BMS_COM raw serial RX mirror](SERIAL_MIRROR.md)
- [Node-RED / Home Assistant read-only bridge](NODE_RED_INTEGRATION.md)
- [Install or update the Loup Energy Windows desktop app](WINDOWS_APP.md)
- [Windows loopback setup and acceptance checks](WINDOWS_LOOPBACK.md)
- [README and local setup](../README.md)
- [11 October 2026 stable discovery and correlated writes](DISCOVERY_TRANSACTIONS_2026-10-11.md)
- [Access, deployment and command handling](ACCESS_AND_COMMANDS.md)
- [9 October 2026 Dashboard and Debug layout](LAYOUT_REVIEW_2026-10-09.md)
- [9 October 2026 persistent current display](CURRENT_DISPLAY_2026-10-09.md)
- [9 October 2026 dashboard and Debug review](DEBUG_REVIEW_2026-10-09.md)
Firmware contracts are maintained separately in the Central repository.

This repository owns browser/backend behavior. Central owns the serial protocol;
CAN wire definitions remain in `LE_BMS_CAN_Protocol`.

Detailed commissioning, private deployment and raw hardware evidence are retained
locally and excluded from the public repository. Public reports below describe
implementation and host validation without machine-specific identities.
