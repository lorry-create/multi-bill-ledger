const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { test } = require("node:test");
const ts = require("typescript");
const { parse } = require("vue/compiler-sfc");

const source = readFileSync(
  require.resolve("../src/pages/SyncCenter.vue"),
  "utf8",
);
const { outputText } = ts.transpileModule(
  parse(source).descriptor.scriptSetup.content,
  {
    compilerOptions: {
      target: ts.ScriptTarget.ES2022,
      module: ts.ModuleKind.CommonJS,
    },
  },
);

function mountSyncCenter(connectorResponse) {
  const timers = new Map();
  let timerId = 0;
  let requestCount = 0;
  let unmount;
  const api = {
    listSyncConnectors: () => {
      requestCount++;
      return connectorResponse;
    },
    listSyncRuns: async () => {
      requestCount++;
      return { items: [] };
    },
    listSyncTokens: async () => {
      requestCount++;
      return { items: [] };
    },
    getLocalAgentStatus: async () => {
      requestCount++;
      return null;
    },
  };
  const dependencies = {
    vue: {
      ...require("vue"),
      onMounted: () => {},
      onBeforeUnmount: (callback) => {
        unmount = callback;
      },
    },
    "../api/sync": api,
    "../session": { errorText: (error) => error.message },
  };
  const window = {
    setTimeout: (callback) => {
      timers.set(++timerId, callback);
      return timerId;
    },
    clearTimeout: (id) => timers.delete(id),
  };
  const page = new Function(
    "require",
    "exports",
    "window",
    `${outputText}\nreturn { loadAll };`,
  )((name) => dependencies[name] ?? {}, {}, window);
  return {
    ...page,
    timers,
    unmount: () => unmount(),
    requestCount: () => requestCount,
  };
}

for (const failed of [false, true]) {
  test(`离开同步页后，${failed ? "失败" : "成功"}的在途请求不会恢复轮询`, async () => {
    let resolve;
    let reject;
    const response = new Promise((onResolve, onReject) => {
      resolve = onResolve;
      reject = onReject;
    });
    const page = mountSyncCenter(response);
    const request = page.loadAll();
    assert.equal(page.requestCount(), 4);

    page.unmount();
    if (failed) reject(new Error("网络连接中断"));
    else resolve({ items: [], agent_online: false, agent_last_seen_at: null });
    await request;
    assert.equal(page.timers.size, 0);

    await page.loadAll();
    assert.equal(page.requestCount(), 4);
  });
}

test("同步页在使用时持续轮询，离开后清理已安排的轮询", async () => {
  const page = mountSyncCenter(
    Promise.resolve({
      items: [],
      agent_online: false,
      agent_last_seen_at: null,
    }),
  );
  await page.loadAll();
  assert.equal(page.timers.size, 1);
  page.unmount();
  assert.equal(page.timers.size, 0);
});
