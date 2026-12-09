// Paste into a Node-RED Function node with one output, after the HTTP request.
// Bearer tokens belong in HTTP node credentials, never msg.headers or this code.
const data = msg.payload?.derived?.integration;
const age = Date.now() - Date.parse(data?.observed_at);
const ready = msg.statusCode === 200 && data?.schema_version === 1 &&
  data.connected_verified === true && age >= 0 && age <= 3000;
const base = String(env.get('HA_BASE_URL') || '').replace(/\/$/, '');
if (!/^https:\/\/[a-zA-Z0-9.-]+(?::[0-9]+)?$/.test(base)) {
  node.error('Configure HTTPS HA_BASE_URL without credentials or a path.');
  return null;
}
const alive = metric => ready && Date.parse(metric?.valid_until) > Date.now();
const numeric = (metric, field, qualities) => alive(metric) &&
  qualities.includes(metric.quality) && Number.isFinite(metric[field]) ? metric[field] : 'unavailable';
const metrics = [
  ['current', numeric(data?.current, 'value_a', ['fresh']), 'A', data?.current?.quality],
  ['voltage', numeric(data?.voltage, 'value_v', ['fresh']), 'V', data?.voltage?.quality],
  ['soc_estimate', numeric(data?.soc, 'value_percent', ['runtime_estimate', 'trusted_cumulative', 'untrusted']), '%', data?.soc?.quality],
  ['soc_quality', ready && alive(data?.soc) ? data.soc.quality : 'unavailable', null, data?.soc?.quality],
];
// Construct new messages: original headers, cookies, errors and raw telemetry do not propagate.
return [metrics.map(([name, value, unit, quality]) => ({
  method: 'POST',
  url: `${base}/api/states/sensor.bms_${name}`,
  headers: { 'Content-Type': 'application/json' },
  payload: { state: value, attributes: {
    friendly_name: `BMS ${name.replaceAll('_', ' ')}`,
    ...(unit ? { unit_of_measurement: unit } : {}),
    quality: value === 'unavailable' ? 'unavailable' : quality,
    current_source: ready ? data.current_source : 'unavailable',
    commissioned: ready ? data.commissioned : null,
    observed_at: ready ? data.observed_at : null,
    valid_until: ready ? (name.startsWith('soc_') ? data.soc?.valid_until : data[name]?.valid_until) : null,
  } },
}))];
