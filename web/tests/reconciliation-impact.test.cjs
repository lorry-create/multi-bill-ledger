// node --test web/tests/reconciliation-impact.test.cjs
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { test } = require("node:test");
const ts = require("typescript");
const vue = require("vue");
const { parse, compileScript, compileTemplate } = require("vue/compiler-sfc");
const { renderToString } = require("vue/server-renderer");

const r1 = "r1_same_expense";
const r4 = "r4_refund_dedupe";
const nov = "2026-11";
const dec = "2026-12";
const tick = async () => { await new Promise((resolve) => setImmediate(resolve)); await vue.nextTick(); };
const totals = (before_fen, delta_fen, after_fen) => ({before_fen, delta_fen, after_fen});
const amounts = (net_expense, income) => ({net_expense, income});
const r1Amounts = amounts(totals(16700, -8000, 8700), totals(0, 0, 0));

class ApiError extends Error {
  constructor(status, payload) {
    super(payload.error.message);
    this.status = status;
    this.payload = payload;
  }
}

const asset = vue.defineComponent({ render: () => vue.h("i") });
const iconModules = new Proxy({}, {get: () => asset});
const host = vue.createRenderer({
  createComment: () => ({}),
  insert() {}, remove() {},
});
const tsCache = new Map();
function evaluate(file, requireMap, globals = {}) {
  if (!tsCache.has(file)) {
    const code = readFileSync(require.resolve("../src/" + file), "utf8");
    const {descriptor} = file.endsWith(".vue") ? parse(code) : {};
    const script = descriptor ? compileScript(descriptor, {id: "impact-test"}).content : code;
    tsCache.set(file, {
      js: ts.transpileModule(script, {compilerOptions: {module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022}}).outputText,
      template: descriptor?.template.content,
    });
  }
  const exports = {};
  const {js, template} = tsCache.get(file);
  new Function("require", "exports", ...Object.keys(globals), js)(
    (id) => requireMap[id] ?? {}, exports, ...Object.values(globals),
  );
  return {module: exports, template};
}

function item(id, version = 1) {
  const txn = (id, source) => ({id, source, occurred_at: nov + "-12T09:00:00+08:00",
    amount_fen: 8000, time_precision: "datetime", category: "other", flow_type: "expense",
    merchant: "合成商户", currency: "CNY", month_index: nov});
  return {id, version, status: "pending", relation_type: r1, month_index: nov, affected_months: [nov, dec],
    confidence: 90, match_source: "rule", signals: [], rule_reason: "", excluded_txn_ids: [],
    primary_txn: txn(id + "-pay", "wechat"), secondary_txn: txn(id + "-bank", "bank")};
}

function appFixture() {
  const auth = vue.reactive({session: {user: {id: "owner"}}});
  const route = vue.reactive({query: {}});
  const first = item("synthetic-a"), second = item("synthetic-b");
  let currentItems = [first, second];
  const gets = [], decisions = [], timers = new Map(), focused = [];
  let timerId = 0;
  let finishMutation = () => new Response(JSON.stringify(first));
  let readList = () => new Response(JSON.stringify({
    items: currentItems, counts: {pending: currentItems.length, confirmed: 0, dismissed: 0, reverted: 0},
  }));
  const fetch = (url, options) => {
    const parsed = new URL(url, "http://example.test");
    if (parsed.pathname.endsWith("/impact")) {
      return new Promise((resolve, reject) => gets.push({
        url: parsed, options, resolve, reject,
        id: parsed.pathname.split("/")[3],
      }));
    }
    if (parsed.pathname.endsWith("/decision")) {
      decisions.push({url: parsed, options, body: JSON.parse(options.body)});
      return Promise.resolve(finishMutation(decisions.at(-1)));
    }
    return Promise.resolve(readList());
  };
  const sources = evaluate("format.ts", {}).module;
  const api = evaluate("api/reconciliation.ts", {"./index": {ApiError, isDemo: false}}, {fetch}).module;
  const preview = evaluate("components/ReconciliationImpactPreview.vue", {vue});
  const previewComponent = { ...preview.module.default, template: preview.template,
    setup: (props, context) => ({...props, ...preview.module.default.setup(props, context)}),
  };
  const {module, template} = evaluate("pages/Reconciliation.vue", {
    vue, "vue-router": {useRoute: () => route}, "@lucide/vue": iconModules,
    "../format": sources, "../components/PlatformLogo.vue": {default: asset, __esModule: true},
    "../components/ReconciliationImpactPreview.vue": {default: previewComponent, __esModule: true},
    "../components/ManualReconciliationForm.vue": {default: asset, __esModule: true},
    "../api": {ApiError}, "../api/reconciliation": api, "../motion": {notify() {}},
    "../session": {
      auth, withCsrfRetry: (cb) => cb("csrf-test"),
      errorText(e) {
        if (e.status === 401) auth.session = null;
        return "仅测试使用的错误文本";
      },
    },
  }, {
    setTimeout(cb, ms) { const id = ++timerId; timers.set(id, {cb, ms}); return id; },
    clearTimeout(id) { timers.delete(id); },
    document: {getElementById(id) {return {focus() {focused.push(id);}};}},
  });
  let state;
  const app = host.createApp({ setup() {
    state = module.default.setup({}, {expose() {}});
    return () => null;
  }});
  app.mount({});
  function respond(call, updates = {}) {
    call.resolve(new Response(JSON.stringify({
      link_id: call.id, month: call.url.searchParams.get("month"),
      version: Number(call.url.searchParams.get("expected_version")),
      relation_type: call.url.searchParams.get("relation_type"),
      preview_token: "synthetic-token", ...r1Amounts, ...updates,
    })));
  }
  async function render() {
    const compiled = compileTemplate({
      source: template, filename: "Reconciliation.vue", id: "impact-page-test", ssr: true,
      compilerOptions: {expressionPlugins: ["typescript"]},
    });
    assert.deepEqual(compiled.errors, []);
    const ssr = {};
    const js = ts.transpileModule(compiled.code, {compilerOptions: {module: ts.ModuleKind.CommonJS}}).outputText;
    new Function("require", "exports", js)(require, ssr);
    const app = vue.createSSRApp({
      ssrRender: ssr.ssrRender, setup: () => ({...state}),
      components: {RouterLink: asset, PlatformLogo: asset, ReconciliationImpactPreview: previewComponent,
        ManualReconciliationForm: asset,
        ArrowLeftRight: asset, CheckCircle2: asset, History: asset, RotateCcw: asset,
        ScanSearch: asset, Sparkles: asset, Unlink: asset},
    });
    return renderToString(app);
  }
  return {
    state, first, second, gets, decisions, timers, auth, focused, route, respond, render,
    unmount: () => app.unmount(),
    useItems: (items) => {currentItems = items;},
    decideWith: (cb) => {finishMutation = cb;},
    readWith: (cb) => {readList = cb;},
  };
}

test("Vue queries one exact group; only explicit scoped confirmation posts its version and receipt", async (t) => {
  const f = appFixture(); t.after(f.unmount); await tick();
  void f.state.openImpact(f.first);
  void f.state.openImpact(f.first);
  f.state.decide(f.first, "confirm");
  assert.equal(f.gets.length, 1);
  assert.equal(f.decisions.length, 0);
  const {url, options} = f.gets[0];
  assert.equal(url.pathname, "/api/reconciliations/synthetic-a/impact");
  assert.deepEqual(Object.fromEntries(url.searchParams), {month: nov, expected_version: "1", relation_type: r1});
  assert.equal(options.method, "GET");
  assert.equal(options.credentials, "include");
  assert.equal(options.body, undefined);
  f.respond(f.gets[0]); await tick();
  assert.equal(f.state.readyImpact(f.first).net_expense.after_fen, 8700);
  assert.equal(f.state.readyImpact(f.second), null);
  await Promise.all([f.state.decide(f.first, "confirm"), f.state.decide(f.first, "confirm")]);
  assert.equal(f.decisions.length, 1);
  assert.equal(f.decisions[0].options.headers["X-CSRF-Token"], "csrf-test");
  assert.deepEqual(f.decisions[0].body, {
    action: "confirm", relation_type: r1, expected_version: 1,
    expected_preview: {month: nov, token: "synthetic-token"},
  });
});

test("partial bulk confirmation keeps a receipt and refreshes before the user retries", async (t) => {
  const f = appFixture(); t.after(f.unmount); await tick();
  const third = item("synthetic-c");
  f.useItems([f.first, f.second, third]);
  await f.state.load();
  f.decideWith(({ url }) => {
    if (url.pathname.includes(f.first.id)) {
      f.useItems([f.second, third]);
      return new Response(JSON.stringify({ ...f.first, status: "confirmed" }));
    }
    return new Response(JSON.stringify({ error: { code: "VERSION_CONFLICT", message: "已变化" } }), {status: 409});
  });
  await f.state.confirmHighConfidence();
  assert.deepEqual(f.decisions.map(({url}) => url.pathname.split("/").at(-2)), [f.first.id, f.second.id]);
  const receipt = f.state.batchReceipt.value;
  assert.equal(receipt.confirmed, 1);
  assert.equal(receipt.notAttempted, 1);
  assert.equal(receipt.stopped.uncertain, false);
  const html = await f.render();
  assert.match(html, /批量确认回执[\s\S]*已确认 1 组[\s\S]*失败 1 组[\s\S]*未执行 1 组/);
  assert.deepEqual(f.state.highConfidencePending.value.map((item) => item.id), [f.second.id, third.id]);
});

test("an uncertain bulk result stays separate and a failed list refresh blocks a new write", async (t) => {
  const f = appFixture(); t.after(f.unmount); await tick();
  f.decideWith(() => { throw new Error("synthetic lost response"); });
  f.readWith(() => new Response("", {status: 503}));
  await f.state.confirmHighConfidence();
  assert.equal(f.state.batchNeedsRefresh.value, true);
  assert.equal(f.state.batchReceipt.value.stopped.uncertain, true);
  assert.equal(f.state.batchReceipt.value.notAttempted, 1);
  const html = await f.render();
  assert.match(html, /失败 0 组[\s\S]*未执行 1 组[\s\S]*待核实 1 组/);
  await f.state.confirmHighConfidence();
  assert.equal(f.decisions.length, 1);
});

test("manual selection keeps two distinct confirmed rows and previews their period deltas", async () => {
  const sources = evaluate("format.ts", {}).module;
  const queries = [];
  const {module} = evaluate("components/ManualReconciliationForm.vue", {
    vue, "../format": sources,
    "../api": {api: {listTransactions({query}) {
      queries.push(query);
      return Promise.resolve({ items: [], total: 0 });
    }}},
    "../api/accounts": {listAccounts: async () => ({items: []})},
    "../api/reconciliation": {relationLabels: {[r1]: "同笔消费"}},
    "../session": {errorText: () => "无法读取"},
  });
  let state;
  const submits = [];
  const app = host.createApp({ setup() {
    state = module.default.setup({initialMonth: nov, busy: false, disabled: false},
      {emit: (event, body) => submits.push({event, body}), expose() {}});
    return () => null;
  }});
  app.mount({});
  try {
    await tick();
    assert.equal(queries[0].date_from, "2026-11-01");
    const first = {...item("synthetic-pay").primary_txn, version: 3};
    const second = {...item("synthetic-bank").secondary_txn, version: 5, occurred_at: "2026-12-01T00:05:00+08:00"};
    state.choose(first, "primary");
    state.choose(first, "secondary");
    state.choose({...second, reconciliation_link_id: "existing"}, "secondary");
    assert.equal(state.secondary.value, null);
    state.choose(second, "secondary");
    assert.deepEqual(state.preview.value, [
      { month: nov, net: 0, income: 0 }, { month: dec, net: -8000, income: 0 },
    ]);
    assert.equal(submits.length, 0);
    state.confirm();
    assert.deepEqual(submits, [{event: "confirm", body: {
      primary_txn_id: first.id, secondary_txn_id: second.id, relation_type: r1,
      expected_versions: {primary: 3, secondary: 5}, note: undefined,
    }}]);
  } finally { app.unmount(); }
});

test("same-amount alternatives are excluded from bulk confirmation and use the selected preview", async (t) => {
  const f = appFixture(); t.after(f.unmount); await tick();
  const a = {...f.first, ambiguity_group: "shared-bank"};
  const b = {...f.second, ambiguity_group: "shared-bank", secondary_txn: a.secondary_txn,
    primary_txn: {...f.second.primary_txn, merchant: "乙文具铺"}};
  const ordinary = item("clear-pair");
  f.useItems([a, b, ordinary]);
  await f.state.load();
  assert.deepEqual(f.state.visibleItems.value.map((candidate) => candidate.id), [a.id, ordinary.id]);
  assert.match(await f.render(), /存在多个可能的配对.*乙文具铺/s);
  await f.state.openImpact(a);
  await f.state.decide(a, "confirm");
  assert.equal(f.gets.length, 0);
  assert.equal(f.decisions.length, 0);
  await f.state.confirmHighConfidence();
  assert.deepEqual(f.decisions.map((entry) => entry.url.pathname), ["/api/reconciliations/clear-pair/decision"]);

  f.state.chooseAlternative(a, a.id);
  void f.state.openImpact(a);
  f.state.chooseAlternative(a, b.id);
  assert.equal(f.gets[0].options.signal.aborted, true);
  f.respond(f.gets[0]); await tick();
  assert.equal(f.state.readyImpact(a), null);
  assert.equal(f.state.visibleItems.value[0].id, b.id);
  void f.state.openImpact(b);
  assert.equal(f.gets[1].id, b.id);
  f.respond(f.gets[1], {preview_token: "chosen-alternative"}); await tick();
  await f.state.decide(b, "confirm");
  assert.equal(f.decisions.length, 2);
  assert.equal(f.decisions[1].url.pathname, `/api/reconciliations/${b.id}/decision`);
  assert.equal(f.decisions[1].body.expected_preview.token, "chosen-alternative");
});

test("changing type, month, row, or account retires pending reads even if fetch ignores abort", async (t) => {
  const f = appFixture(); t.after(f.unmount); await tick();
  void f.state.openImpact(f.first);
  f.state.selectedRelation[f.first.id] = r4;
  assert.equal(f.gets[0].options.signal.aborted, true);
  f.respond(f.gets[0]); await tick();
  assert.equal(f.state.readyImpact(f.first), null);
  await f.state.decide(f.first, "confirm");
  assert.equal(f.decisions.length, 0);
  void f.state.openImpact(f.first);
  assert.equal(f.gets[1].url.searchParams.get("relation_type"), r4);
  f.state.monthFilter.value = dec; await tick();
  assert.equal(f.gets[1].options.signal.aborted, true);
  f.respond(f.gets[1]); await tick();
  assert.equal(f.state.readyImpact(f.first), null);
  void f.state.openImpact(f.first);
  void f.state.openImpact(f.second);
  assert.equal(f.gets[2].url.searchParams.get("month"), dec);
  assert.equal(f.gets[2].options.signal.aborted, true);
  f.respond(f.gets[2]);
  f.auth.session = {user: {id: "another-owner"}};
  assert.equal(f.gets[3].options.signal.aborted, true);
  f.respond(f.gets[3]); await tick();
  assert.equal(f.state.previewFor(f.second), null);
  assert.equal(f.decisions.length, 0);
});

test("timeout aborts one read, does not invent results or submit, and supports explicit keyboard exit", async () => {
  const f = appFixture(); await tick();
  void f.state.openImpact(f.first);
  const [timer] = f.timers.values();
  assert.equal(timer.ms, 8000);
  timer.cb();
  assert.equal(f.gets[0].options.signal.aborted, true);
  assert.match(f.state.previewNotice(f.first), /超时/);
  f.respond(f.gets[0]); await tick();
  await f.state.decide(f.first, "confirm");
  assert.equal(f.state.readyImpact(f.first), null);
  assert.equal(f.decisions.length, 0);
  f.state.dismissImpact(f.first);
  await tick();
  assert.deepEqual(f.focused, ["preview-trigger-synthetic-a"]);
  await f.state.decide(f.first, "confirm");
  assert.deepEqual(f.decisions[0].body, {action: "confirm", relation_type: r1, expected_version: 1});
  void f.state.openImpact(f.first);
  f.unmount();
  assert.equal(f.gets[1].options.signal.aborted, true);
  f.respond(f.gets[1]); await tick();
  assert.equal(f.state.previewFor(f.first), null);
});

test("a stale receipt cannot be retried as ordinary confirmation; refetch uses new version", async (t) => {
  const f = appFixture(); t.after(f.unmount); await tick();
  void f.state.openImpact(f.first);
  f.respond(f.gets[0]); await tick();
  f.decideWith(() => {
    f.useItems([item(f.first.id, 2), f.second]);
    return new Response(JSON.stringify({error: {code: "RECONCILIATION_PREVIEW_STALE", message: "sensitive diagnostic"}}), {status: 409});
  });
  await f.state.decide(f.first, "confirm");
  assert.equal(f.state.readyImpact(f.first), null);
  assert.match(f.state.previewNotice(f.first), /过期/);
  assert.doesNotMatch(f.state.previewNotice(f.first), /sensitive/);
  await f.state.decide(f.state.items.value[0], "confirm");
  assert.equal(f.decisions.length, 1);
  void f.state.openImpact(f.state.items.value[0]);
  assert.equal(f.gets[1].url.searchParams.get("expected_version"), "2");
  f.respond(f.gets[1], {preview_token: "fresh"});
  await tick();
  assert.equal(f.state.readyImpact(f.state.items.value[0]).preview_token, "fresh");
});

test("unknown write acknowledgement is not an invitation to blindly re-post; 401 clears the snapshot", async (t) => {
  const f = appFixture(); t.after(f.unmount); await tick();
  void f.state.openImpact(f.first);
  f.respond(f.gets[0]); await tick();
  f.decideWith(() => {throw new TypeError("private network details");});
  await f.state.decide(f.first, "confirm");
  assert.match(f.state.previewNotice(f.first), /未能确认操作结果/);
  await f.state.decide(f.first, "confirm");
  assert.equal(f.decisions.length, 1);
  void f.state.openImpact(f.first);
  f.gets[1].resolve(new Response(JSON.stringify({error: {code: "AUTH_INVALID", message: "secret"}}), {status: 401}));
  await tick();
  assert.equal(f.auth.session, null);
  assert.equal(f.state.previewFor(f.first), null);
});

test("wrong echoes and broken numbers silently invent neither money nor a confirmation path", async (t) => {
  const f = appFixture(); t.after(f.unmount); await tick();
  for (const variant of [
    {link_id: "elsewhere"}, {month: dec}, {version: 2}, {relation_type: r4}, {preview_token: ""},
    {net_expense: null}, {income: {before_fen: 0, delta_fen: 0}}, {income: totals(0, 0, 0.1)},
    {net_expense: totals(9007199254740992, -8000, 8700)},
  ]) {
    void f.state.openImpact(f.first); f.respond(f.gets.at(-1), variant); await tick();
    assert.equal(f.state.readyImpact(f.first), null);
    assert.match(f.state.previewNotice(f.first), /未显示试算金额/);
  }
   assert.equal(f.decisions.length, 0);
});

test("unreadable report and 404 show safe, actionable text, not the raw message or fabricated zero", async (t) => {
  const f = appFixture(); t.after(f.unmount); await tick();
  for (const [status, code, notice] of [
    [503, "MONTHLY_REPORT_INCOMPLETE", /暂无法完整读取/],
    [404, "NOT_FOUND", /未提供预览/],
  ]) {
    void f.state.openImpact(f.first);
    f.gets.at(-1).resolve(new Response(JSON.stringify({error: {code, message: "secret path"}}), {status}));
    await tick();
    assert.equal(f.state.readyImpact(f.first), null);
    assert.match(f.state.previewNotice(f.first), notice);
    assert.doesNotMatch(f.state.previewNotice(f.first), /secret|¥0/);
  }
  assert.equal(f.decisions.length, 0);
});

test("Vue preview renders one server month, net unchanged/income negative and positive refund exactly", async () => {
  const {module, template} = evaluate("components/ReconciliationImpactPreview.vue", {vue});
  const render = (impact) => renderToString(vue.createSSRApp({...module.default, template, setup:(props, context) => ({...props, ...module.default.setup(props, context)})}, {impact: {month: nov, ...impact}}));
  const first = await render({relation_type: r4, ...amounts(totals(8700, 0, 8700), totals(3500, -2000, 1500))});
  assert.match(first, /2026-11 · 仅预览本月，尚未修改账本/);
  assert.match(first, /¥87\.00[\s\S]*¥0\.00[\s\S]*¥87\.00/);
  assert.match(first, /本月净支出不变/);
  assert.match(first, /¥35\.00[\s\S]*−¥20\.00[\s\S]*¥15\.00[\s\S]*本月收入调减/);
  const positive = await render({relation_type: r4, ...amounts(totals(-2500, 2000, -500), totals(0, 0, 0))});
  assert.match(positive, /−¥25\.00[\s\S]*\+¥20\.00[\s\S]*−¥5\.00/);
  assert.match(positive, /移除重复退款抵扣，不是新消费/);
  const precision = await render({relation_type: r1, ...amounts(totals(9007199254740991, -1, 9007199254740990), totals(0, 0, 0))});
  assert.match(precision, /¥90,071,992,547,409\.91[\s\S]*−¥0\.01[\s\S]*¥90,071,992,547,409\.90/);
  assert.match(precision, /移除重复消费，不是省钱/);
});

test("the real card template provides a labelled active preview region and no preview CTA on confirmed rows", async (t) => {
  const f = appFixture(); t.after(f.unmount); await tick();
  void f.state.openImpact(f.first);
  const pending = await f.render();
  assert.match(pending, /aria-controls="preview-panel-synthetic-a" aria-expanded="true"/);
  assert.match(pending, /aria-labelledby="preview-title-synthetic-a" role="region"/);
  assert.match(pending, /disabled><i[^>]*><\/i>[\s\S]*?按此预览确认/);
  assert.doesNotMatch(pending, /¥167\.00/);
  f.respond(f.gets[0]); await tick();
  const loaded = await f.render();
  assert.match(loaded, /¥167\.00[\s\S]*−¥80\.00[\s\S]*¥87\.00/);
  assert.doesNotMatch(loaded, /synthetic-token/);
  f.useItems([{...f.first, status: "confirmed"}]);
  f.state.activeTab.value = "confirmed"; await tick();
  const confirmed = await f.render();
  assert.doesNotMatch(confirmed, /预览本组影响|按此预览确认/);
  assert.match(confirmed, /撤销关联/);
});

