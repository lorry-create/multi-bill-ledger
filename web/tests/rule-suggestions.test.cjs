const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { test } = require("node:test");
const ts = require("typescript");
const vue = require("vue");
const { parse } = require("vue/compiler-sfc");
const { renderToString } = require("vue/server-renderer");

function source(path) {
  return parse(readFileSync(require.resolve(path), "utf8")).descriptor;
}

function transpile(script) {
  return ts.transpileModule(script, {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS },
  }).outputText;
}

async function render(template, state, names = []) {
  const app = vue.createSSRApp({ template, setup: () => state });
  app.directive("reveal", {});
  for (const name of names) app.component(name, () => null);
  return renderToString(app);
}

class ApiError extends Error {
  constructor(status, message, details = {}) {
    super(message);
    this.status = status;
    this.payload = { error: { message, details } };
  }
}

const dialog = source("../src/components/RuleSuggestionsDialog.vue");
const compiledDialog = transpile(dialog.scriptSetup.content);
const scanResult = {
  mode: "local", ai_status: "not_requested", candidate_limit_reached: true,
  expires_at: "2099-12-20T00:00:00Z",
  scope: { status: "confirmed", scanned_count: 5000, limit: 5000, truncated: true },
  exclusions: { aggregator_transactions: 22, aggregator_merchants: 3, existing_rule_merchants: 1 },
  items: [
    { source: "bank", merchant_normalized: "瑞幸咖啡", candidate_token: "coffee-token", suggested_category: "dining",
      origin: "local_dictionary", evidence_count: 4, match_count: 5, reason: "商户名命中「瑞幸」" },
    { source: "bank", merchant_normalized: "市区地铁", candidate_token: "metro-token", suggested_category: "transport",
      origin: "local_dictionary", evidence_count: 1, match_count: 1, reason: "商户名命中「地铁」" },
  ],
};

function setupDialog({ scan, apply, refresh, retry } = {}) {
  const events = [], lifecycle = {}, calls = [];
  const auth = vue.reactive({ session: { user: { id: "owner" } } });
  const modules = {
    vue: { ...vue, onMounted: (fn) => { lifecycle.mount = fn; }, onBeforeUnmount: (fn) => { lifecycle.unmount = fn; } },
    "../api": { ApiError, api: {
      scanRuleSuggestions: (...args) => {
        calls.push(["scan", ...args]);
        return scan ? scan(...args) : Promise.resolve(structuredClone(scanResult));
      },
      applyRuleSuggestions: (...args) => {
        calls.push(["apply", ...args]);
        return apply(...args);
      },
    } },
    "../format": { categories: { dining: "餐饮", transport: "交通", shopping: "购物", pending: "待确认" }, sources: { bank: "银行卡" } },
    "../session": { auth, errorText: (e) => e.message, withCsrfRetry: retry ?? ((send) => send("fixture-csrf")) },
  };
  const state = new Function("require", "exports", "defineProps", "defineEmits", "window",
    compiledDialog + `\nreturn { scan, apply, close, reloadRules, result, candidates, receipt, receiptText, receiptLabels,
    scanError, applyError, loading, saving, refreshFailed, refreshingRules, selected, allSelected, canEdit,
    toggleAll, invalidSnapshot, firstCreated, dialog, heading, resolvedCategories, sources: format_1.sources, emit };`,
  )((name) => modules[name] ?? {}, {}, () => ({ refreshRules: refresh ?? (async () => true) }),
    () => (...args) => events.push(args), { confirm: () => true, clearTimeout() {}, setTimeout: () => 1 });
  return { state, lifecycle, calls, events, auth, render: () => render(dialog.template.content, state, ["X", "PlatformLogo"]) };
}

test("候选仅在打开时扫描，展示本地来源、渠道和截断提示，默认零选择", async () => {
  const ui = setupDialog();
  assert.deepEqual(ui.calls, []);
  ui.lifecycle.mount();
  await Promise.resolve();
  assert.deepEqual(ui.calls, [["scan", { body: { mode: "local" } }, "fixture-csrf"]]);
  assert.equal(ui.state.selected.value.length, 0);
  const html = await ui.render();
  assert.match(html, /已跳过 22 笔支付渠道流水/);
  assert.match(html, /本次仅扫描最近入账的 5000 笔/);
  assert.match(html, /本次最多展示 100 条/);
  assert.match(html, /本地识别/);
  assert.match(html, /其中 4 笔支持此建议/);
  assert.doesNotMatch(html, /尝试脱敏 AI|AI 脱敏推荐|待确认<\/option>/);
  assert.match(html, /disabled>采纳所选规则（0）/);
});

test("只提交核对过且选中的类别，防止双击，列表失败可单独刷新", async () => {
  let resolveApply, refreshes = 0;
  const ui = setupDialog({
    apply: () => new Promise((resolve) => { resolveApply = resolve; }),
    refresh: async () => ++refreshes > 1,
  });
  await ui.state.scan();
  ui.state.toggleAll();
  assert.equal(ui.state.allSelected.value, true);
  ui.state.candidates.value[1].selected = false;
  ui.state.candidates.value[0].category = "shopping";
  const pending = ui.state.apply();
  await ui.state.apply();
  ui.state.close();
  assert.deepEqual(ui.events, []);
  assert.deepEqual(ui.calls.filter(([operation]) => operation === "apply"), [["apply", {
    body: { items: [{ candidate_token: "coffee-token", category: "shopping" }] },
  }, "fixture-csrf"]]);
  resolveApply({ created_count: 1, already_exists_count: 0, duplicate_request_count: 0,
    items: [{ index: 0, outcome: "created", rule_id: "new-rule" }] });
  await pending;
  assert.equal(ui.state.firstCreated.value, "new-rule");
  assert.match(await ui.render(), /规则已保存，列表暂未刷新/);
  await ui.state.reloadRules();
  assert.equal(ui.state.refreshFailed.value, false);
  assert.match(await ui.render(), /已新增 1 条/);
  await ui.state.apply();
  assert.equal(ui.calls.filter(([operation]) => operation === "apply").length, 1);
});

test("校验错误定位到提交行，过期错误禁用当前快照并保留核对选择", async () => {
  let attempt = 0;
  const ui = setupDialog({ apply: async () => {
    if (attempt++ === 0) throw new ApiError(422, "请核对类别", { fields: [{ field: "items[0].category", message: "类别无效" }] });
    throw new ApiError(409, "规则建议已过期，请重新生成");
  } });
  await ui.state.scan();
  ui.state.candidates.value[1].selected = true;
  await ui.state.apply();
  assert.equal(ui.state.candidates.value[1].error, "类别无效");
  assert.equal(ui.state.candidates.value[0].error, "");
  assert.equal(ui.state.selected.value.length, 1);
  await ui.state.apply();
  assert.equal(ui.state.canEdit.value, false);
  assert.match(await ui.render(), /规则建议已过期/);
  await ui.state.scan();
  assert.equal(ui.state.selected.value.length, 0);
  assert.equal(ui.state.canEdit.value, true);
});

test("关闭后的迟到扫描和换账号后的 CSRF 重试均不生效", async () => {
  let finish;
  const closed = setupDialog({ scan: () => new Promise((resolve) => { finish = resolve; }) });
  const scan = closed.state.scan();
  closed.lifecycle.unmount();
  finish(scanResult);
  await scan;
  assert.equal(closed.state.candidates.value.length, 0);

  let afterRestore = false;
  const switched = setupDialog({ retry: (send) => {
    if (afterRestore) switched.auth.session = { user: { id: "new-owner" } };
    return send("fixture-csrf");
  } });
  await switched.state.scan();
  switched.state.toggleAll();
  afterRestore = true;
  await switched.state.apply();
  assert.equal(switched.calls.filter(([operation]) => operation === "apply").length, 0);
});

test("空扫描提示先确认入账，分类规则模拟模式保留手工入口", async () => {
  const ui = setupDialog({ scan: async () => ({ ...scanResult, scope: { scanned_count: 0 }, exclusions: {}, items: [], expires_at: null }) });
  await ui.state.scan();
  assert.match(await ui.render(), /请先核对并确认导入/);
  const rules = source("../src/pages/Rules.vue");
  for (const isDemo of [true, false]) {
    const html = await render(rules.template.content, {
      isDemo, rules: [], loading: false, error: "", showCreate: false, showSuggestions: false,
    }, ["Plus", "Sparkles", "RouterLink", "RuleSuggestionsDialog", "PlatformLogo", "ArrowRight", "X"]);
    assert.match(html, /新增规则/);
    assert.equal(html.includes("智能生成规则建议"), !isDemo);
  }
});

test("批次提示按同类同文和唯一行号折叠，逐条保留其他提示", async () => {
  const { scriptSetup, template } = source("../src/pages/ImportConfirm.vue");
  const ast = ts.createSourceFile("ImportConfirm.ts", scriptSetup.content, ts.ScriptTarget.ES2022, true);
  const declaration = ast.statements.find((node) => ts.isVariableStatement(node)
    && node.declarationList.declarations.some((item) => item.name.getText(ast) === "batchIssueGroups"));
  assert.ok(declaration);
  const warning = "本地规则未命中，待人工确认。";
  const issues = Array.from({ length: 34 }, (_, index) => ({
    code: "CATEGORY_UNCERTAIN", field: "category", row_id: `row-${index + 1}`, message: warning,
  }));
  const rows = issues.map(({ row_id }) => ({ row: { row_id } }));
  issues.push({ ...issues[0] }, { ...issues[0], message: "另一条类别建议" },
    { ...issues[0], field: "amount_fen", message: "仍须核对金额" },
    { ...issues[0], row_id: null, message: "批次级提示" });
  const batch = vue.ref({ issues: Object.freeze(issues) });
  const groups = new Function("computed", "rows", "batch", transpile(declaration.getText(ast)) + "\nreturn batchIssueGroups;")(
    vue.computed, vue.ref(rows), batch,
  );
  assert.equal(groups.value.length, 4);
  assert.equal(groups.value[0].rowIds.size, 34);
  assert.equal(groups.value[0].rowNumbers.at(-1), 34);
  assert.equal(batch.value.issues.length, 38);
  const markup = template.content.match(/<div class="issue-list"[\s\S]*?<\/div>/)[0];
  const html = await render(markup, { batchIssueGroups: groups });
  assert.match(html, /<details><summary>本地规则未命中，待人工确认。 共 34 笔/);
  assert.match(html, /<p>仍须核对金额<\/p>/);
  assert.match(html, /<p>批次级提示<\/p>/);
  assert.doesNotMatch(html, /<details[^>]+open/);
});
