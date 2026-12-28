const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const { runInNewContext } = require("node:vm");

function script(path) {
  return readFileSync(join(__dirname, "../karton/dashboard/static", path), "utf8");
}

test("graph focus requires a sustained hover over a node or edge", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const context = { setTimeout, clearTimeout };
  runInNewContext(script("vendor/echarts.min.js"), context);
  const chart = context.echarts.init(null, null, {
    renderer: "svg",
    ssr: true,
    width: 800,
    height: 600,
  });
  t.after(() => chart.dispose());
  chart.resize = () => {}; // Keep the headless renderer's fixed dimensions.

  const graph = {
    nodes: [{ id: "a" }, { id: "b" }, { id: "c" }],
    links: [{ source: "a", target: "b" }],
  };
  const dom = {
    addEventListener() {},
    getAttribute() {},
    querySelector: () => dom,
  };
  runInNewContext(script("graph/graph.js"), {
    window: {},
    document: { getElementById: () => dom, querySelector: () => dom },
    echarts: { init: () => chart, dataTool: { gexf: { parse: () => graph } } },
    fetch: async () => ({ text: () => "" }),
    setTimeout,
    clearTimeout,
  });
  await new Promise(setImmediate);

  const zr = chart.getZr();
  const series = chart.getModel().getSeriesByIndex(0);
  const item = (type, index) =>
    series.getData(type).getItemGraphicEl(index).childAt(0);
  const node = item("node", 1);
  const edge = item("edge", 0);
  const neighbor = item("node", 0);
  const unrelated = item("node", 2);

  function checkFocus(target) {
    zr.animation.trigger("frame");
    for (const el of [node, edge, neighbor, unrelated]) {
      assert.equal(el.currentStates.includes("emphasis"), el === target);
      assert.equal(el.currentStates.includes("blur"), !!target && el === unrelated);
    }
  }

  for (const target of [node, edge]) {
    zr.trigger("mouseover", { target });
    t.mock.timers.tick(100);
    checkFocus();
    zr.trigger("mouseout", { target });
    t.mock.timers.tick(200);
    checkFocus();

    zr.trigger("mouseover", { target });
    t.mock.timers.tick(200);
    checkFocus(target);
    zr.trigger("mouseout", { target });
    checkFocus();
  }

  zr.trigger("mouseover", { target: node });
  t.mock.timers.tick(100);
  zr.trigger("mouseout", { target: node });
  zr.trigger("mouseover", { target: edge });
  t.mock.timers.tick(100);
  checkFocus();
  zr.trigger("globalout", {});
  t.mock.timers.tick(200);
  checkFocus();
});
