const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { test } = require("node:test");
const ts = require("typescript");

const source = readFileSync(require.resolve("../src/utils/statementChart.ts"), "utf8");
const charts = {};
const compiled = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
});
new Function("exports", compiled.outputText)(charts);

test("收支走势无流水时只显示零刻度，纵轴分母仍大于零", () => {
  assert.deepEqual(charts.trendScale(0), { ceiling: 1, ticks: [0] });
});

test("小额和大额收支共用等距整数分刻度，最高柱不被截断", () => {
  for (const peak of [1, 2, 3, 5, 11, 99, 101, 402, 850000, 999999999, 4000000000]) {
    const { ceiling, ticks } = charts.trendScale(peak);
    assert.ok(ceiling >= peak && ticks.length >= 2 && ticks.length <= 5);
    assert.equal(ticks[0], ceiling);
    assert.equal(ticks.at(-1), 0);
    ticks.slice(1).forEach((value, i) => {
      assert.ok(Number.isInteger(value));
      assert.equal(ticks[i] - value, ticks[0] - ticks[1]);
    });
  }
});

test("单一类别绘制完整内外环，小比例和跨半圆类别保留独立弧段", () => {
  const full = charts.ringPath(0, 100);
  assert.equal(full.match(/Z/g).length, 2);
  for (const percent of [0.001, 25, 50, 51, 80, 99.999]) {
    const path = charts.ringPath(100 - percent, percent);
    assert.equal(path.match(/A/g).length, 2);
    assert.doesNotMatch(path, /NaN|Infinity/);
    assert.match(path, /Z$/);
  }
});
