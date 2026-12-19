const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { test } = require("node:test");
const ts = require("typescript");
const vue = require("vue");
const { parse } = require("vue/compiler-sfc");
const { renderToString } = require("vue/server-renderer");
const { createMemoryHistory, createRouter } = require("vue-router");

const source = readFileSync(require.resolve("../src/components/OfficialApiSyncPanel.vue"), "utf8");
const { descriptor } = parse(source);
const { outputText } = ts.transpileModule(descriptor.scriptSetup.content, {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS },
});

async function panel(sync) {
  const item = { provider: "stripe_api", source: "bank", configured: true };
  const mocks = {
    vue: { ...vue, onMounted: () => {} },
    "../api/accounts": { listAccounts: async () => ({ items: [] }) },
    "../api/officialApiSync": {
      listOfficialApiConnections: async () => ({ items: [item] }),
      syncOfficialApiBills: sync,
    },
    "../motion": { notify: () => {} },
    "../session": { withCsrfRetry: (send) => send("fixture"), errorText: (e) => e.message },
  };
  const state = new Function("require", "exports", "defineEmits",
    outputText + "\nreturn { loadConnections, handleSync, loading, items, accounts, error, forms, " +
    "syncing, receipts, testingProvider, savingProvider, selectedMonth, selectedAccountId, " +
    "testResults, expandedConfig, feasibilityNote };"
  )((name) => mocks[name] ?? {}, {}, () => () => {});
  await state.loadConnections();
  const render = async () => {
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: "/import/:id", component: {} }],
    });
    const app = vue.createSSRApp({ template: descriptor.template.content, setup: () => state });
    app.use(router);
    app.directive("reveal", {});
    for (const icon of ["PlatformLogo", "CheckCircle2", "CloudDownload", "ExternalLink",
      "KeyRound", "LoaderCircle", "PlugZap", "Settings2"]) app.component(icon, () => null);
    return renderToString(app);
  };
  return { render, click: () => state.handleSync(item) };
}

const receipt = { status: "needs_review", batch_id: "batch-17", needs_review_count: 2, sample_records: [] };

test("待核对回执直达本次批次，重试失败不再展示过期入口", async () => {
  let attempts = 0;
  const ui = await panel(async () => {
    if (attempts++) throw new Error("网络中断");
    return receipt;
  });
  await Promise.all([ui.click(), ui.click()]);
  assert.equal(attempts, 1);
  assert.match(await ui.render(), /href="\/import\/batch-17"[^>]*>[^<]*去核对 2 笔/);
  await ui.click();
  const html = await ui.render();
  assert.match(html, /网络中断/);
  assert.doesNotMatch(html, /\/import\/batch-17/);
});

test("已完成、无新增或没有批次编号时不展示核对链接", async () => {
  for (const response of [
    { ...receipt, status: "completed", needs_review_count: 0 },
    { ...receipt, status: "completed", batch_id: null, needs_review_count: 0 },
    { ...receipt, batch_id: null },
  ]) {
    const ui = await panel(async () => response);
    await ui.click();
    const html = await ui.render();
    assert.doesNotMatch(html, /href="\/import\//);
    if (response.status === "needs_review") assert.match(html, /未返回批次编号/);
  }
});
