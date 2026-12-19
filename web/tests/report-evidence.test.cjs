// node --test web/tests/report-evidence.test.cjs
const assert = require("node:assert/strict");
const { test } = require("node:test");
const { readFileSync } = require("node:fs");
const ts = require("typescript");
const vue = require("vue");
const { parse, compileScript } = require("vue/compiler-sfc");
const { renderToString } = require("vue/server-renderer");
const { createMemoryHistory, createRouter } = require("vue-router");

const yuan = (fen) => "¥" + (fen / 100).toFixed(2);
const sources = { bank: "银行卡", wechat: "微信支付", alipay: "支付宝" };
const flows = { expense: "支出", refund: "退款", transfer: "转账" };
const categories = { pending: "待确认", dining: "餐饮", shopping: "购物" };
const relationLabels = { r1_same_expense: "R1 同笔消费", r4_refund_dedupe: "R4 跨来源退款", r3_internal_transfer: "R3 内部转账/还款" };
const tick = () => new Promise((resolve) => setImmediate(resolve));
const load = new Map();

function setup(file, props, injected = {}, globals = {}) {
  if (file === "components/NetExpenseEvidence") props = { unavailableReason: undefined, ...props };
  if (!load.has(file)) {
    const source = readFileSync(require.resolve("../src/" + file + ".vue"), "utf8");
    const { descriptor } = parse(source);
    const { content } = compileScript(descriptor, { id: "m2-test" });
    load.set(file, {
      code: ts.transpileModule(content, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText,
      template: descriptor.template.content,
    });
  }
  const { template, code } = load.get(file);
  const exports = {};
  const modules = {
    vue: { ...vue, onMounted() {}, onUnmounted() {} },
    "../format": { yuan, sources, flows, categories },
    "../api/reconciliation": { relationLabels },
    ...injected,
  };
  new Function("require", "exports", ...Object.keys(globals), code)(
    (id) => modules[id] ?? {}, exports, ...Object.values(globals));
  const state = exports.default.setup(props ?? {}, { expose() {} });
  const render = async () => {
    const app = vue.createSSRApp({ template, setup: () => ({ ...props, ...state }) });
    app.use(createRouter({ history: createMemoryHistory(), routes: ["/reconciliation", "/rules"].map((path) => ({ path, component: {} })) }));
    return renderToString(app);
  };
  return { state, render };
}
const month = "2026-11";
const side = (flow_type, disposition, delta_fen) =>
  ({ source: "wechat", date: month + "-05", flow_type, disposition, delta_fen, amount_fen: 12000 });
const fixture = {
  raw_net_expense_fen: 23000, adjustment_fen: -10000, final_net_expense_fen: 13000,
  adjustments: [
    { link_id: "synthetic-r1", relation_type: "r1_same_expense", adjustment_fen: -12000,
      primary: side("expense", "retained", 0), secondary: side("expense", "excluded", -12000) },
    { link_id: "synthetic-r4", relation_type: "r4_refund_dedupe", adjustment_fen: 2000,
      primary: side("refund", "retained", 0), secondary: side("refund", "excluded", 2000) },
    { link_id: "synthetic-r3", relation_type: "r3_internal_transfer", adjustment_fen: 0,
      primary: side("transfer", "excluded", 0), secondary: { disposition: "outside_month", delta_fen: 0 } },
  ],
};

test("card uses the server's three totals, signed adjustments and the existing same-month check route", async () => {
  const outside = { ...fixture.adjustments[2].secondary, date: "2026-12-01", amount_fen: 987654321 };
  const evidence = { ...fixture, adjustments: [
    ...fixture.adjustments.slice(0, 2), { ...fixture.adjustments[2], secondary: outside },
  ] };
  const ui = setup("components/NetExpenseEvidence", { month, finalFen: 13000, evidence, unavailableReason: undefined });
  const html = await ui.render();
  assert.match(html, /¥230\.00[\s\S]*−¥100\.00[\s\S]*¥130\.00/);
  assert.match(html, /−¥120\.00/);
  assert.match(html, /\+¥20\.00/);
  assert.match(html, /其他账期 · 不计入本月/);
  assert.doesNotMatch(html, /2026-12-01|9876543\.21/);
  assert.match(html, /\/reconciliation\?month=2026-11&amp;status=confirmed&amp;link=synthetic-r4/);
  assert.match(html, /不是新消费，不代表省下/);
});

test("legacy report, explicit unavailable, malformed evidence and a valid zero do not fabricate a total", async () => {
  const mount = (evidence, reason, finalFen = 13000) => setup("components/NetExpenseEvidence",
    { month, evidence, finalFen, unavailableReason: reason }).render();
  assert.doesNotMatch(await mount(undefined), /净支出|¥/);
  const unavailable = await mount(null, "excluded_data_unreadable");
  assert.match(unavailable, /已排除的记录中有数据无法读取/);
  assert.doesNotMatch(unavailable, /¥0\.00|对账修正前净支出/);
  assert.doesNotMatch(await mount({ ...fixture, final_net_expense_fen: 12999 }), /¥/);
  assert.doesNotMatch(await mount({ ...fixture, adjustments: [{ ...fixture.adjustments[0], secondary: null }] }), /¥/);
  const zero = await mount({ raw_net_expense_fen: 0, adjustment_fen: 0, final_net_expense_fen: 0, adjustments: [] }, undefined, 0);
  assert.match(zero, /暂无已确认的对账调整/);
  assert.match(zero, /¥0\.00/);
});

test("changing report month ignores late UI results without any frontend reconciliation aggregate request", async () => {
  const calls = [];
  const router = vue.reactive({ path: "/report", query: { month } });
  class Observer { disconnect() {} }
  const result = (m) => ({ month: m, totals: { income_fen: 0, gross_expense_fen: 1, refund_fen: 0 },
    expense_by_category: [], budgets: [], daily_trend: [] });
  const { state } = setup("pages/Report", {}, {
    "vue-router": { useRouter: () => ({}), useRoute: () => router },
    "../api": { api: { getMonthlyReport(args) {
      return new Promise((resolve, reject) => calls.push({ month: args.query.month, resolve, reject }));
    } } },
    "../api/reconciliation": { listReconciliations() { assert.fail("month fetched separate full reconciliation data"); } },
    "../session": { errorText: () => "无法读取" },
  }, { IntersectionObserver: Observer });
  router.query.month = "2026-12";
  await tick();
  assert.deepEqual(calls.map((c) => c.month), ["2026-11", "2026-12"]);
  calls[1].resolve(result("2026-12"));
  await tick();
  calls[0].resolve(result("2026-11"));
  await tick();
  assert.equal(state.report.value.month, "2026-12");
  router.query.month = "2026-10";
  await tick();
  calls[2].reject(new Error("fixture incomplete"));
  await tick();
  assert.equal(state.report.value, null);
  assert.equal(state.error.value, "无法读取");
});

test("a failed income page leaves the official report available and retries just the breakdown", async () => {
  const route = vue.reactive({ path: "/report", query: { month } });
  let reportReads = 0;
  let incomeReads = 0;
  let failSecondPage;
  const inputs = [
    { category: "salary", merchant: "合成公司", description: "工资", amount_fen: 7000 },
    { category: "other", merchant: "合成副业", description: "副业收入", amount_fen: 2500 },
  ];
  const response = { month, totals: { income_fen: 9500, gross_expense_fen: 0, refund_fen: 0 },
    expense_by_category: [], budgets: [], daily_trend: [] };
  const { state } = setup("pages/Report", {}, {
    "vue-router": { useRouter: () => ({}), useRoute: () => route },
    "../api": { api: {
      async getMonthlyReport() { reportReads++; return response; },
      async listTransactions({query}) {
        assert.equal(query.flow_type, "income");
        assert.equal(query.exclude_reconciled, true);
        incomeReads++;
        if (incomeReads === 1) return {items: [inputs[0]], total: 101};
        if (incomeReads === 2) return new Promise((_, reject) => { failSecondPage = reject; });
        return {items: inputs, total: 2};
      },
    } },
    "../session": { errorText: () => "明细不可用" },
  }, { IntersectionObserver: class {} });
  await tick();
  assert.equal(state.report.value.totals.income_fen, 9500);
  assert.equal(state.loading.value, false);
  assert.equal(state.incomeLoading.value, true);
  failSecondPage(new Error("synthetic secondary failure"));
  await tick();
  assert.equal(state.error.value, "");
  assert.equal(state.incomeError.value, "unavailable");
  assert.deepEqual(state.incomeParts.value, []);
  await state.loadIncomeDetails();
  assert.equal(reportReads, 1);
  assert.equal(state.incomeError.value, "");
  assert.deepEqual(state.incomeParts.value.map((part) => part.amount_fen), [7000, 2500]);
});

test("a zero-amount report is kept when the optional confirmed activity probe fails", async () => {
  const route = vue.reactive({ path: "/report", query: { month } });
  const response = { month, totals: { income_fen: 0, gross_expense_fen: 0, refund_fen: 0 },
    expense_by_category: [], budgets: [], daily_trend: [] };
  const { state } = setup("pages/Report", {}, {
    "vue-router": { useRouter: () => ({}), useRoute: () => route },
    "../api": { api: {
      getMonthlyReport: async () => response,
      listTransactions: async () => { throw new Error("synthetic secondary failure"); },
    } },
    "../session": { errorText: () => "明细不可用" },
  }, { IntersectionObserver: class {} });
  await tick();
  assert.equal(state.report.value.month, month);
  assert.equal(state.confirmedActivity.value, null);
  assert.equal(state.activityError.value, true);
  assert.equal(state.error.value, "");
});

test("rule receipt claims success only for saved and reuses the actual stoppable rule ID", async () => {
  const render = (result) => setup("components/RuleSaveReceipt",
    { result, source: "wechat", category: "shopping" }).render();
  const ok = await render({ status: "saved", rule_id: "fixture-rule" });
  assert.match(ok, /已记住分类[\s\S]*微信支付[\s\S]*购物[\s\S]*不改历史账单/);
  assert.match(ok, /\/rules\?rule=fixture-rule/);
  const skipped = await render({ status: "skipped", reason: "merchant_unusable" });
  assert.match(skipped, /未保存规则/);
  assert.doesNotMatch(skipped, /已记住分类/);
  assert.match(await render(null), /未返回规则回执/);
});

test("an explicit excluded-only issue and zero formal total still render the report", async () => {
  const route = vue.reactive({ path: "/report", query: { month } });
  const response = { month, totals: { income_fen: 0, gross_expense_fen: 0, refund_fen: 0, net_expense_fen: 0 },
    budgets: [], daily_trend: [], expense_by_category: [], net_expense_evidence: null,
    net_expense_evidence_unavailable_reason: "excluded_data_unreadable" };
  const { state } = setup("pages/Report", {}, {
    "vue-router": { useRouter: () => ({}), useRoute: () => route },
    "../api": { api: { getMonthlyReport: async () => response,
      listTransactions() { assert.fail("must not load plaintext items to decide whether excluded evidence exists"); } } },
    "../session": { errorText: (e) => e.message },
  }, { IntersectionObserver: class {} });
  await tick();
  assert.equal(state.confirmedActivity.value, true);
  assert.equal(state.report.value.totals.net_expense_fen, 0);
  assert.equal(state.report.value.net_expense_evidence, null);
});


test("waterfall plots the server-signed changes and explains their different causes", async () => {
  const ui = setup("components/NetExpenseEvidence", { month, finalFen: 13000, evidence: fixture });
  const steps = ui.state.bridge.value.rows;
  assert.deepEqual(steps.map(({ from, to, amount, direction }) => [from, to, amount, direction]), [
    [0, 23000, 23000, "total"], [23000, 11000, -12000, "down"], [11000, 13000, 2000, "up"],
    [13000, 13000, 0, "flat"], [0, 13000, 13000, "total"],
  ]);
  const html = await ui.render();
  assert.match(html, /净支出纠偏瀑布/);
  assert.match(html, /移除重复消费，统计少计 ¥120\.00（不是省钱）/);
  assert.match(html, /移除重复抵扣，净支出调增 ¥20\.00（不是新消费）/);
  assert.match(html, /本次不改变净支出/);
  assert.match(html, /<button[^>]*aria-controls="net-evidence-pair-1"[^>]*aria-expanded="false"/);
});

test("waterfall stage opens and focuses exactly its evidence; closing restores the all-groups view", async () => {
  const calls = [];
  const ui = setup("components/NetExpenseEvidence", { month, finalFen: 13000, evidence: fixture }, {}, {
    document: { getElementById: (id) => {
      calls.push(id);
      return { focus: () => calls.push("focus"), scrollIntoView: () => calls.push("scroll") };
    } },
  });
  ui.state.evidenceDetails.value = { open: false };
  await ui.state.openStep(fixture.adjustments[1], 1);
  assert.deepEqual(calls, ["net-evidence-pair-1", "focus", "scroll"]);
  assert.equal(ui.state.evidenceDetails.value.open, true);
  assert.equal(ui.state.selected.value, "synthetic-r4");
  let html = await ui.render();
  assert.match(html, /<button[^>]*aria-current="step"[^>]*aria-controls="net-evidence-pair-1"[^>]*aria-expanded="true"/);
  assert.match(html, /<li[^>]*id="net-evidence-pair-1"[^>]*class="highlighted"/);
  ui.state.evidenceDetails.value.open = false;
  ui.state.onEvidenceToggle();
  assert.equal(ui.state.selected.value, null);
  html = await ui.render();
  assert.doesNotMatch(html, /aria-current="step"|aria-expanded="true"/);
});

test("main 167→87 case has no +20 refund adjustment, and a negative final uses the same axis", async () => {
  const expense = { ...fixture.adjustments[0], adjustment_fen: -8000, secondary: side("expense", "excluded", -8000) };
  const evidence = { raw_net_expense_fen: 16700, adjustment_fen: -8000, final_net_expense_fen: 8700,
    adjustments: [expense] };
  const main = setup("components/NetExpenseEvidence", { month, finalFen: 8700, evidence });
  const html = await main.render();
  assert.match(html, /¥167\.00[\s\S]*−¥80\.00[\s\S]*¥87\.00/);
  assert.doesNotMatch(html, /\+¥20\.00|不是新消费/);

  const negative = { raw_net_expense_fen: -3500, adjustment_fen: 2000, final_net_expense_fen: -1500,
    adjustments: [fixture.adjustments[1]] };
  const n = setup("components/NetExpenseEvidence", { month, finalFen: -1500, evidence: negative }).state.bridge.value;
  assert.equal(n.valueZero, "100.00000%");
  assert.equal(n.rows[0].left, "0.00000%");
  assert.equal(n.rows[0].right, "100.00000%");
  assert.equal(n.rows[2].to, -1500);
  assert.equal(n.rows[1].direction, "up");
});

test("a nonclosing series, repeated link, unsafe intermediate or mismatched sides never draws a waterfall", async () => {
  const max = Number.MAX_SAFE_INTEGER;
  const item = (i, n) => ({ ...fixture.adjustments[0], link_id: "test-" + i, adjustment_fen: n, secondary: side("expense", "excluded", n) });
  const cases = [
    { ...fixture, adjustment_fen: -10001 },
    { ...fixture, final_net_expense_fen: 12999 },
    { ...fixture, adjustments: [...fixture.adjustments, { ...fixture.adjustments[2] }] },
    { ...fixture, adjustments: [{ ...fixture.adjustments[0], secondary: side("expense", "excluded", -11999) }, ...fixture.adjustments.slice(1)] },
    { raw_net_expense_fen: max, adjustment_fen: 0, final_net_expense_fen: max, adjustments: [item(0, 1), item(1, -1)] },
    { raw_net_expense_fen: max + 1, adjustment_fen: 0, final_net_expense_fen: max + 1, adjustments: [] },
  ];
  for (const evidence of cases) {
    const ui = setup("components/NetExpenseEvidence", { month, finalFen: evidence.final_net_expense_fen, evidence });
    assert.equal(ui.state.bridge.value, null);
    const html = await ui.render();
    assert.match(html, /请以本月月报的净支出为准/);
    assert.doesNotMatch(html, /class="bridge"|class="evidence-totals"|¥/);
  }
});

test("a long series uses a collapsible ordered step list without graphical scaling", async () => {
  const adjustments = Array.from({ length: 10 }, (_, i) => ({ ...fixture.adjustments[2], link_id: "long-" + i }));
  const evidence = { raw_net_expense_fen: 0, adjustment_fen: 0, final_net_expense_fen: 0, adjustments };
  const ui = setup("components/NetExpenseEvidence", { month, finalFen: 0, evidence });
  assert.equal(ui.state.bridge.value.textOnly, true);
  const html = await ui.render();
  assert.match(html, /查看全部 10 个调整台阶/);
  assert.match(html, /class="(?=[^"]*bridge-steps)(?=[^"]*text-only)[^"]*"/);
  assert.doesNotMatch(html, /class="bridge-rail"/);
});
