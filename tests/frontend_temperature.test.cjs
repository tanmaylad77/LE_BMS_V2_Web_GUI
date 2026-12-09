const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function heatmap() {
  const ctx = new Proxy({}, { get: (obj, key) => obj[key] || (() => {}) });
  const canvas = {
    width: 1120, height: 520,
    getBoundingClientRect: () => ({ width: 1120, height: 520, left: 0, top: 0 }),
    getContext: () => ctx,
  };
  const context = vm.createContext({
    canvas, observed: [], performance: { now: () => 100 },
    localStorage: { getItem: () => null },
    document: { body: {}, getElementById: () => canvas },
    getComputedStyle: () => ({ getPropertyValue: () => '#ffffff' }),
    requestAnimationFrame: () => 1,
  });
  const source = fs.readFileSync(path.join(__dirname, '../server/static/app.js'), 'utf8');
  vm.runInContext(source.slice(0, source.lastIndexOf('boot().catch')), context);
  vm.runInContext(`
    const originalReading = tempReadingState;
    tempReadingState = (value) => { observed.push(value); return originalReading(value); };
  `, context);
  return context;
}

for (const stride of [16, 24]) {
  test(`all 16 columns and sensors draw and hover correctly with stride ${stride}`, () => {
    const context = heatmap();
    context.temps = Array.from({ length: 16 * stride }, (_, i) => {
      const node = Math.floor(i / stride), sensor = i % stride;
      return sensor < 16 ? 20 + node + sensor / 100 : 0;
    });
    vm.runInContext('drawHeatmap(canvas, normalizeTemperatureSeries(temps))', context);
    assert.equal(context.observed.length, 256);
    for (let node = 0; node < 16; node++) {
      for (let sensor = 0; sensor < 16; sensor++) {
        const expected = 20 + node + sensor / 100;
        assert.equal(context.observed[node * 16 + (15 - sensor)], expected);
        context.nodeIndex = node;
        context.sensorIndex = sensor;
        vm.runInContext(`
          var m = heatmapModel(canvas, temps);
          hover = heatmapPointFromEvent(canvas, {
            clientX: m.pad.left + (nodeIndex + 0.5) * m.cellW,
            clientY: m.pad.top + (15 - sensorIndex + 0.5) * m.cellH,
          }, temps);
        `, context);
        assert.equal(context.hover.stack, node);
        assert.equal(context.hover.sensor, sensor);
        assert.equal(context.hover.sourceIndex, node * stride + sensor);
        assert.equal(context.hover.value, expected);
      }
    }
    vm.runInContext('markHeatmapFreshness("2026-10-06T00:00:00Z", temps); flashes = Array.from(state.tempFlashAt.keys())', context);
    assert.equal(context.flashes.length, 256);
    assert.ok(context.flashes.includes(15 * stride + 15));
    if (stride === 24) assert.ok(!context.flashes.includes(23));
  });
}

test('partial layouts display unavailable cells without guessing stride', () => {
  for (const count of [128, 192, 383, 385]) {
    const context = heatmap();
    context.temps = Array(count).fill(20.1);
    vm.runInContext(`
      normalized = normalizeTemperatureSeries(temps);
      stride = heatmapModel(canvas, temps).sourceStride;
      drawHeatmap(canvas, normalized);
    `, context);
    assert.equal(context.normalized.length, 0);
    assert.equal(context.stride, null);
    assert.equal(context.observed.length, 256);
    assert.ok(context.observed.every(value => value === null));
  }
});

test('degrees C are never rescaled because another channel is extreme', () => {
  const context = heatmap();
  context.temps = Array(384).fill(20.1);
  context.temps[24] = -500;
  vm.runInContext('normalized = normalizeTemperatureSeries(temps)', context);
  assert.equal(context.normalized[0], 20.1);
  assert.equal(context.normalized[24], -500);
});
