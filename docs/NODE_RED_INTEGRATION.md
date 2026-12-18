# Node-RED and Home Assistant without serial contention

The BMS backend is the sole owner of the Central USB port. Remove or disable only
Node-RED's serial connection to Central; keep Node-RED and the dashboard running.
Node-RED reads the backend over HTTPS instead. No serial splitter, MQTT broker,
firmware polling loop or new instrument SDK is needed.

## Read-only credential

On the backend host, using its configured private state directory:

```bash
python -m server.manage create-reader nodered
python -m server.manage list-readers
# To revoke immediately:
python -m server.manage revoke-reader nodered
```

Creation prints a new token once. Store it in the Node-RED HTTP node's Bearer
credential field, separately from the flow export. The backend stores only its
SHA-256 digest. This credential permits **GET /api/state only**, with a compact
integration response; it cannot enumerate ports, log in, change settings, clear
quarantine or subscribe to WebSockets. Revocation/replacement does not require a
service restart. Browser cookies, roles, CSRF and HTTPS/Host/Origin checks retain
their existing behaviour. Machine tokens have no browser idle timeout; revoke
them when no longer needed. Never put tokens in URLs, flow code, Git, Debug
messages or logs. Use a different credential for Home Assistant.

The additive `derived.integration.capacity_ah` field contains the latest verified pack-capacity reading in Ah (for example, 1884.6). It becomes null after 60 seconds without an update or when disconnected. The read-only response retains schema version 1. Existing voltage, signed current, power and SoC fields keep their units.

## Import the concrete example

Import [node_red_readonly.json](../examples/node_red_readonly.json) in Node-RED.
Its mapping code is also available as [node_red_map.js](../examples/node_red_map.js).
The exported flow contains no credentials and uses only core Node-RED nodes.

1. Set `BMS_STATE_URL` to the backend's exact HTTPS state URL, for example
   `https://bms.example/api/state`. Set `HA_BASE_URL` to your Home Assistant HTTPS
   origin, for example `https://ha.example`. These are placeholders; keep TLS
   certificate verification enabled and synchronize host clocks.
2. Open **BMS HTTPS state**: keep GET and parsed JSON response; select Bearer
   authentication and enter the read-only BMS token in its credential field.
3. Open **Home Assistant**: use its separate Bearer credential authorized to
   update the intended state entities. The mapping supplies the POST URL/body.
4. Deploy. A one-second Inject reads cached backend state; it issues no extra
   serial GET commands. A Change node sets `msg.requestTimeout=3000` milliseconds. Errors and a
   five-second missing-response watchdog send unavailable states. The watchdog
   starts once on deployment and extends only when an HTTP response arrives,
   not on periodic poll signals. Debug only the sanitized mapping output/payload, never
   credentials, request headers or full incoming messages.

The mapping updates `sensor.bms_current`, `sensor.bms_voltage`,
`sensor.bms_soc_estimate` and `sensor.bms_soc_quality` through Home Assistant's
state API. They represent externally reported states, not BMS control entities or
registered-device discovery. If Node-RED itself stops, its watchdog cannot run:
use the reported `valid_until` attribute with a Home Assistant-side expiry or
availability monitor so the last numeric state cannot remain apparently live.
The example does not configure that installation-specific monitor.

## Nullable integration schema, version 1

Machine credentials receive `profile`, basic `connection` flags and
`derived.integration`; raw serial logs, private USB identities and full browser
telemetry are omitted. Browser sessions can also inspect the integration subset
inside their normal state response.

| Field | Meaning |
| --- | --- |
| `schema_version`, `observed_at`, `connected_verified` | Version 1, backend observation time and verified-link state. |
| `current.value_a`, `voltage.value_v`, `quality`, `valid_until` | Fresh finite value or JSON null/unavailable. Expiry covers every required value/flag receipt. |
| `power.value_w`, `quality`, `valid_until` | Whole watts from fresh pack voltage × signed pack current, truncated toward zero. Current and power are positive when charging and negative when discharging. Power expires with its first expiring input. |
| `channels[]` | Raw-shunt or cumulative current values, explicitly selected by `current_source`; each has quality/expiry. |
| `soc.value_percent`, `quality`, `trusted` | Numeric estimate with `untrusted`, `runtime_estimate`, `trusted_cumulative` or `unavailable` quality. For V1 counting firmware, a fresh `runtime_estimate` with `trusted=true` means the controller reports an anchored, continuous count. V2 cumulative trust follows a fresh SVAL and cumulative source. Disabling operation can preserve trust on either profile. Operating permission is reported separately by `commissioned`. |
| `commissioned`, `source_status_available`, `settings_fault` | Operating status. A selected V1 shunt may report fresh current with charge and discharge inhibited. A settings fault blocks live current/trusted SoC and is not cleared by transaction acknowledgement. Missing health is unknown. |
| `temperature` | V1 reports `external_monitor` and null value; no invented pack temperature. |
| `victron_temperature` | Separately negotiated default 10°C, `configured_default` and `measured=false`; never an actual temperature channel. |

The example rejects unknown schemas, unverified/disconnected states, expired
values and bad HTTP status. It preserves valid zero current; it never substitutes
zero for a missing value or forwards browser-held readings. SoC remains visibly
an estimate, with source/trust attributes. HTTP consumers must check expiry when
using a previously fetched response; a saved snapshot is not live data. This
interface does not establish calibration, hardware commissioning or pack safety.

Core node configuration and environment support follow the
[official Node-RED HTTP node](https://github.com/node-red/node-red/blob/master/packages/node_modules/%40node-red/nodes/core/network/21-httprequest.html),
[environment-variable documentation](https://nodered.org/docs/user-guide/environment-variables)
and [Function-node message rules](https://nodered.org/docs/user-guide/writing-functions).
The destination follows Home Assistant's
[REST state API](https://contributors.home-assistant.io/core/internals/rest-api/).
