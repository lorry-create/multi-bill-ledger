// node --test web/tests/portable-bill-import.test.cjs
// Offline harness: actual Vue SFC setup/template, synthetic files, mocked device/API boundaries.
const assert = require("node:assert/strict");
const { test } = require("node:test");
const { readFileSync } = require("node:fs");
const ts = require("typescript");
const vue = require("vue");
const { parse, compileScript } = require("vue/compiler-sfc");
const { renderToString } = require("vue/server-renderer");
const { createMemoryHistory, createRouter } = require("vue-router");

const tick = () => new Promise((resolve) => setImmediate(resolve));
const bill = (name, lastModified = 1, contents = "synthetic") =>
  new File([contents], name, { lastModified });
const wechat = "微信支付账单明细_演示.csv";
const alipay = "alipay_record_demo.csv";
class ApiError extends Error {
  constructor(code) {
    super(code);
    this.status = 422;
    this.payload = { error: { details: { fields: [{ code }] } } };
  }
}
function result(source, status = "running") {
  return { batch_id: "fixture-" + source, run_status: status, batch_status: "uploaded" };
}

const syncText = {};
new Function("exports", ts.transpileModule(
  readFileSync(require.resolve("../src/utils/syncRunText.ts"), "utf8"),
  { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS } },
).outputText)(syncText);

const panels = new Map();
function fixture({ component = "components/BrowserWatchPanel", secure = true, picker, saved, api = {}, accounts = [], demo = false, router, route, hostname = "127.0.0.1", runs = [] } = {}) {
  if (!panels.has(component)) {
    const filename = require.resolve("../src/" + component + ".vue");
    const { descriptor } = parse(readFileSync(filename, "utf8"));
    const source = compileScript(descriptor, { id: "test" }).content.replaceAll("import.meta.env.DEV", "false");
    const { outputText } = ts.transpileModule(source, {
      compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS },
    });
    panels.set(component, { outputText, template: descriptor.template.content.replaceAll(" as HTMLInputElement", "") });
  }
  const { outputText, template } = panels.get(component);
  const auth = vue.reactive({ session: { user: { id: "test-A" } } });
  const calls = [], events = [], timers = new Set();
  let unmount, onMount;
  const win = {
    isSecureContext: secure, showDirectoryPicker: picker, location: { hostname },
    matchMedia: () => ({ matches: false }),
    setTimeout(fn) { timers.add(fn); return fn; },
    clearTimeout(fn) { timers.delete(fn); },
  };
  const modules = {
    vue: { ...vue, onUnmounted() {}, onMounted: (fn) => { onMount = fn; }, onBeforeUnmount: (fn) => { unmount = fn; } },
    "vue-router": { ...require("vue-router"), useRouter: () => router, useRoute: () => route },
    "./session": { auth },
    "../api": { ApiError, isDemo: demo },
    "../api/accounts": { listAccounts: async () => ({ items: accounts }) },
    "../format": { sources: { alipay: "支付宝", wechat: "微信支付", bank: "银行账单" } },
    "../utils/syncRunText": syncText,
    "../api/sync": {
      async ingestBrowserBill(source, file, token, signal, options) {
        calls.push({ source, file, token, signal, options });
        return result(source);
      },
      ...api,
    },
    "../session": {
      auth, signIn: async () => {}, withCsrfRetry: (fn) => fn("test-csrf"), errorText: (e) => e.message,
    },
    "../utils/directoryHandleStore": {
      loadDirectoryHandle: async () => saved,
      saveDirectoryHandle: async () => {},
      clearDirectoryHandle: async () => {},
    },
  };
  const exports = {};
  new Function("require", "exports", "window", outputText)((name) => modules[name] ?? {}, exports, win);
  const props = vue.reactive({ runs, busy: false });
  const state = exports.default.setup(props, { expose() {}, emit: (evt) => events.push(evt) });
  const render = async () => {
    const app = vue.createSSRApp({ template, setup: () => ({ ...props, ...state }) });
    app.use(createRouter({ history: createMemoryHistory(), routes: [{ path: "/import/:id?", component: {} }] }));
    app.component("PlatformLogo", () => null);
    app.component("FolderOpen", () => null);
    app.component("UploadCloud", () => null);
    for (const name of ["LoaderCircle", "ArrowUpRight", "RefreshCw", "MonthlyReminderBanner",
      "Clock", "AlertTriangle", "CheckCircle2", "RotateCcw", "Wifi", "WifiOff", "Play", "KeyRound",
      "ShieldCheck", "X", "Check", "Copy", "Trash2"])
      app.component(name, () => null);
    app.component("OfficialApiSyncPanel", () => "official-api-entry");
    app.component("MailSyncPanel", () => "local-imap-entry");
    app.directive("reveal", {});
    app.component("DesktopSyncPanel", () => "desktop-entry");
    app.component("BrowserWatchPanel", () => "file-entry");
    return renderToString(app);
  };
  const poll = async () => {
    const [callback] = timers;
    assert.ok(callback);
    timers.delete(callback);
    callback();
    await tick();
  };
  return { state, props, auth, calls, events, timers, unmount, onMount, poll, render };
}

test("unsupported or insecure origin keeps file picker; no implicit bank or ambiguous upload", async () => {
  for (const secure of [true, false]) {
    const ui = fixture({ secure });
    const html = await ui.render();
    assert.match(html, secure ? /不支持文件夹授权/ : /HTTPS 或本机/);
    assert.match(html, /选择账单文件/);
    assert.doesNotMatch(html, /选择账单文件夹/);
    const target = { files: [bill("微信支付账单.CSV"), bill("ALIPAY_record_test.XLSX"),
      bill("银行流水.pdf"), bill("普通表格.csv"), bill("微信支付账单支付宝.zip"), bill("支付宝.csv", 2, "")] };
    ui.state.chooseFiles({ target });
    await tick();
    assert.equal(target.value, "");
    assert.deepEqual(ui.calls.map((x) => x.source), ["wechat", "alipay"]);
    assert.equal(ui.state.manualErrors.value.length, 4);
    assert.equal(ui.calls[0].token, "test-csrf");
    assert.equal(ui.calls[0].options, undefined);
    const rendered = await ui.render();
    assert.match(rendered, /\/import\/fixture-wechat/);
    assert.match(rendered, /\/import\/fixture-alipay/);
    assert.match(rendered, /已提交，等待解析/);
    assert.doesNotMatch(rendered, /已自动入账/);
    ui.unmount();
  }
});

test("permission denial leaves manual fallback; completed duplicate is not a new review", async () => {
  const ui = fixture({
    picker: async () => { throw new DOMException("Denied", "NotAllowedError"); },
    api: { ingestBrowserBill: async (source) => result(source, "completed") },
  });
  await ui.state.chooseDirectory();
  assert.match(await ui.render(), /未获得目录读取权限/);
  await ui.state.importFiles([bill(alipay), bill(alipay)]);
  assert.equal(ui.state.receipts.value.length, 1);
  const html = await ui.render();
  assert.match(html, /未重复入账/);
  assert.doesNotMatch(html, /去核对/);
});

test("directory: ignore existing, require two stable reads, stop, restore with explicit opt-in", async () => {
  const files = [bill(wechat), bill("信用卡账单.csv")];
  const folder = {
    name: "专用目录",
    requestPermission: async ({ mode }) => mode === "read" ? "granted" : "denied",
    async *values() {
      for (const file of files) yield { kind: "file", name: file.name, getFile: async () => file };
    },
  };
  const ui = fixture({ picker: async () => folder, saved: folder });
  ui.onMount();
  await tick();
  assert.equal(ui.timers.size, 0);
  await ui.state.chooseDirectory(true);
  await tick();
  files.push(bill(alipay));
  await ui.poll();
  files[2] = bill(alipay, 2);
  await ui.poll();
  assert.equal(ui.calls.length, 0);
  await ui.poll();
  await ui.poll();
  assert.deepEqual(ui.calls.map((x) => x.source), ["alipay"]);
  ui.state.stop();
  assert.equal(ui.timers.size, 0);
  assert.equal(ui.calls[0].signal.aborted, true);
  ui.state.includeExisting.value = true;
  await ui.state.chooseDirectory();
  await tick();
  await ui.poll();
  assert.deepEqual(ui.calls.map((x) => x.source), ["alipay", "wechat", "alipay"]);
  ui.unmount();
  assert.equal(ui.timers.size, 0);
});

test("encrypted ZIP retry uses only the one-time password; fresh account cannot see stale data", async () => {
  const ui = fixture({ api: {
    ingestBrowserBill: async (source, file, token, signal, opts) => {
      if (!opts) throw new ApiError("ZIP_PASSWORD_REQUIRED");
      if (opts.filePassword !== "fixture-ok") throw new ApiError("ZIP_PASSWORD_INVALID");
      return result(source, "needs_review");
    },
  } });
  await ui.state.importFiles([bill("支付宝账单.zip")]);
  const [item] = ui.state.passwordQueue.value;
  assert.ok(item);
  item.password = "wrong";
  await ui.state.submitPasswordItem(item);
  assert.equal(item.password, "");
  assert.match(item.hint, /不正确/);
  item.password = "fixture-ok";
  await ui.state.submitPasswordItem(item);
  assert.equal(item.password, "");
  assert.equal(ui.state.passwordQueue.value.length, 0);
  assert.match(await ui.render(), /去核对/);
  await ui.state.importFiles([bill("支付宝账单.zip")]);
  const [pending] = ui.state.passwordQueue.value;
  pending.password = "do-not-persist";
  ui.auth.session = { user: { id: "test-B" } };
  assert.equal(pending.password, "");
  assert.equal(ui.state.passwordQueue.value.length, 0);
  assert.equal(ui.state.receipts.value.length, 0);
});

test("stale upload cannot cross accounts; demo never sends a file", async () => {
  let finish, sent;
  const ui = fixture({ api: {
    ingestBrowserBill: (source, file, csrf, signal) => new Promise((resolve) => { sent = signal; finish = resolve; }),
  } });
  const op = ui.state.importFiles([bill(wechat), bill(alipay)]);
  ui.auth.session = { user: { id: "B" } };
  assert.equal(sent.aborted, true);
  finish(result("wechat"));
  await op;
  assert.deepEqual(ui.events, []);
  assert.equal(ui.state.receipts.value.length, 0);
  const demo = fixture({ demo: true });
  await demo.state.importFiles([bill(wechat)]);
  assert.deepEqual(demo.calls, []);
});

test("sync history runs without any optional connectors and is not blocked by helper failure", async () => {
  let optional = 0;
  const ui = fixture({ component: "pages/SyncCenter", api: {
    listSyncRuns: async () => ({ items: [{ id: "browser-1", browser_upload: true, status: "needs_review" }] }),
    listSyncConnectors: async () => { optional++; throw new Error("助手不可用"); },
    listSyncTokens: async () => ({ items: [] }),
    getLocalAgentStatus: async () => null,
  } });
  ui.onMount();
  await tick();
  assert.equal(optional, 0);
  assert.equal(ui.state.runs.value[0].id, "browser-1");
  ui.state.toggleAdvanced({ currentTarget: { open: true } });
  await tick();
  assert.equal(optional, 1);
  assert.equal(ui.state.error.value, "助手不可用");
  await ui.state.loadHistory();
  assert.equal(ui.state.runs.value[0].id, "browser-1");
  ui.unmount();
  assert.equal(ui.timers.size, 0);
});

test("portable login and registration preserve the sync destination but no arbitrary redirect", async () => {
  const route = { path: "/sync", fullPath: "/sync?x", query: {}, meta: {} };
  const router = createRouter({ history: createMemoryHistory(), routes:
    ["/sync", "/report", "/transactions", "/login", "/register", "/reset-password"]
      .map((path) => ({ path, component: {} })),
  });
  const app = fixture({ component: "App", router, route });
  const login = app.state.loginFor(route);
  assert.deepEqual(login, { path: "/login", query: { next: "/sync" } });
  const register = fixture({ component: "pages/AccountAccess", router, route: { ...login, path: "/register" } });
  assert.equal(register.state.syncReturn.value, "?next=/sync");
  for (const [next, expected] of [["/sync", "/sync"], ["/register", "/report"], ["/transactions?x", "/transactions?x"]]) {
    const ui = fixture({ component: "pages/Login", router, route: { path: "/login", query: { next } } });
    ui.state.username.value = "test";
    ui.state.password.value = "test";
    await ui.state.submit();
    await tick();
    assert.equal(router.currentRoute.value.fullPath, expected);
  }
});

test("portable browser upload: same-origin multipart with CSRF, optional password and no auto-confirm", async () => {
  const source = readFileSync(require.resolve("../src/api/sync.ts"), "utf8");
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS },
  });
  const exports = {}, calls = [];
  const fakeFetch = async (path, options) => {
    calls.push({ path, ...options });
    return new Response(JSON.stringify(result(options.body.get("source"))), { status: 202 });
  };
  new Function("require", "exports", "fetch", outputText)(() => ({ ApiError, isDemo: false }), exports, fakeFetch);
  const { signal } = new AbortController();
  await exports.ingestBrowserBill("wechat", bill(wechat), "token", signal);
  await exports.ingestBrowserBill("alipay", bill("支付宝.zip"), "token", signal, { filePassword: "test" });
  assert.equal(calls.length, 2);
  for (const c of calls) {
    assert.equal(c.path, "/api/sync/browser/ingest-file");
    assert.equal(c.method, "POST");
    assert.equal(c.credentials, "include");
    assert.equal(c.headers["X-CSRF-Token"], "token");
    assert.equal(c.signal, signal);
    assert.ok(c.body instanceof FormData);
  }
  assert.deepEqual([...calls[0].body.keys()], ["source", "file"]);
  assert.deepEqual([...calls[1].body.keys()], ["source", "file", "file_password"]);
  assert.equal(calls[0].body.get("file").name, wechat);
  assert.equal(calls[1].body.get("file_password"), "test");
});

function desktop({ api, ...options } = {}) {
  const actions = [], submits = [];
  const available = { available: true, desktop_ready: true, browser_ready: true, running: true };
  const connectors = { agent_online: true, items: ["wechat", "alipay"].map((source) => ({ source, enabled: true })) };
  const ui = fixture({
    component: "components/DesktopSyncPanel", ...options,
    api: {
      async listSyncConnectors() { actions.push("connectors"); return connectors; },
      async getLocalAgentStatus() { actions.push("status"); return available; },
      async bindAndStartLocalAgent(body, token) {
        actions.push("bind");
        assert.equal(body.auto_create_token, true);
        assert.equal(body.plain_token, undefined);
        assert.equal(token, "test-csrf");
        return available;
      },
      async createSyncRun(input, token) {
        actions.push("create");
        submits.push(input);
        assert.equal(token, "test-csrf");
        return { ...input, status: "queued", id: "current" };
      },
      ...api,
    },
  });
  return { ...ui, actions, submits, available, connectors };
}

test("sync landing: desktop actions first, file fallback and advanced connectors collapsed", async () => {
  const page = fixture({ component: "pages/SyncCenter" });
  const html = await page.render();
  assert.match(html, /desktop-entry[\s\S]*备用方式[\s\S]*高级选项/);
  assert.doesNotMatch(html, /file-entry|生成新令牌|按高级设置采集/);
  page.state.toggleFallback({ currentTarget: { open: true } });
  assert.match(await page.render(), /file-entry/);
  page.state.advanced.value = true;
  const advancedHtml = await page.render();
  assert.match(advancedHtml, /设备令牌/);
  assert.doesNotMatch(advancedHtml, /官方 API|official-api-entry|local-imap-entry/);
  page.state.localAgent.value = { available: true, running: false, log_tail: [] };
  assert.match(await page.render(), /local-imap-entry/);
  const ui = desktop();
  const first = await ui.render();
  assert.match(first, /自动获取微信账单/);
  assert.match(first, /打开支付宝获取账单/);
  assert.match(first, /打开平安网银获取流水/);
  assert.match(first, /账单流水文件/);
  assert.match(first, /下载验证/);
  assert.deepEqual(ui.actions, []);
});

test("Ping An desktop action sends the selected debit account and follows its own batch", async () => {
  const accounts = [
    { id: "pa-debit", bank_code: "pingan", account_type: "debit", enabled: true, alias: "平安测试卡", card_last4: "8842" },
    { id: "pa-credit", bank_code: "pingan", account_type: "credit", enabled: true, alias: "平安信用卡", card_last4: "1234" },
  ];
  const ui = desktop({ accounts, api: { async getSyncRun(id) {
    assert.equal(id, "current");
    return { id, source: "bank", status: "needs_review", account_id: "pa-debit", import_batch_id: "pingan-review" };
  } } });
  await Promise.resolve();
  const before = await ui.render();
  assert.match(before, /平安测试卡 · 尾号 8842/);
  assert.doesNotMatch(before, /平安信用卡/);
  ui.state.months.bank = "2024-11";
  await ui.state.acquire("bank");
  assert.deepEqual(ui.submits, [{
    source: "bank", target_month: "2024-11", require_review: true, account_id: "pa-debit",
  }]);
  await ui.poll();
  assert.match(await ui.render(), /\/import\/pingan-review[\s\S]*去核对/);
  const remote = desktop({ accounts, hostname: "example.invalid" });
  assert.doesNotMatch(await remote.render(), /打开平安网银获取流水/);
  await remote.state.acquire("bank");
  assert.equal(remote.submits.length, 0);
});

test("Alipay and Ping An submit one continuous range and follow one review", async () => {
  for (const source of ["alipay", "bank"]) {
    const submitted = [];
    const accounts = [{ id: "pa-debit", bank_code: "pingan", account_type: "debit", enabled: true,
      alias: "合成银行卡", card_last4: "8842" }];
    let run;
    const ui = desktop({ accounts, api: {
      async createMonthlySyncRuns(body, token) {
        assert.equal(token, "test-csrf");
        submitted.push(body);
        run = { id: source + "-single", source, monthly_request_id: body.request_id, status: "queued",
          target_month: body.start_month, target_end_month: body.end_month, account_id: body.account_id };
        return { request_id: body.request_id, items: [run] };
      },
      async getSyncRun(id) {
        assert.equal(id, run.id);
        return { ...run, status: "needs_review", import_batch_id: source + "-review" };
      },
    } });
    await tick();
    ui.state.months[source] = "2024-11";
    ui.state.endMonths[source] = "2025-01";
    await ui.state.acquire(source);
    assert.equal(submitted.length, 1);
    assert.equal(ui.submits.length, 0);
    assert.equal(submitted[0].start_month, "2024-11");
    assert.equal(submitted[0].end_month, "2025-01");
    assert.equal(submitted[0].target_months, undefined);
    assert.equal(submitted[0].account_id, source === "bank" ? "pa-debit" : undefined);
    assert.equal(ui.state.occupied.value, true);
    await ui.poll();
    assert.equal(ui.state.occupied.value, false);
    const html = await ui.render();
    assert.ok(html.includes("/import/" + source + "-review"));
    assert.ok(html.includes("2024-11 至 2025-01"));
    ui.unmount();
  }
});

test("WeChat has a single month entry and submits a single-month task", async () => {
  const ui = desktop();
  const html = await ui.render();
  assert.match(html, /aria-label="微信账期"/);
  assert.doesNotMatch(html, /微信账期开始月份|微信账期结束月份|添加月份/);
  ui.state.months.wechat = "2024-11";
  await ui.state.acquire("wechat");
  assert.deepEqual(ui.submits, [{ source: "wechat", target_month: "2024-11", require_review: true }]);
  ui.unmount();
});

test("invalid ranges do not submit and a lost response looks up the exact request", async () => {
  let submitted;
  const ui = desktop({ api: {
    async createMonthlySyncRuns(body) { submitted = body; throw new TypeError("lost response"); },
    async getMonthlySyncRuns(id) {
      assert.equal(id, submitted.request_id);
      return { request_id: id, items: [{ id: "one-run", monthly_request_id: id, source: "alipay",
        target_month: submitted.start_month, target_end_month: submitted.end_month, status: "running" }] };
    },
  } });
  ui.state.months.alipay = "2024-11";
  for (const end of ["2024-10", "2025-02", "9999-01"]) {
    ui.state.endMonths.alipay = end;
    await ui.state.acquire("alipay");
    assert.equal(submitted, undefined);
    assert.match(await ui.render(), /3 个连续月份/);
  }
  ui.state.endMonths.alipay = "2025-01";
  await ui.state.acquire("alipay");
  assert.match(await ui.render(), /任务可能已提交/);
  await ui.state.recoverSubmission("alipay");
  assert.equal(ui.state.occupied.value, true);
  assert.equal(ui.state.tasks.alipay.id, "one-run");
  assert.equal(ui.state.tasks.alipay.target_end_month, "2025-01");
  assert.equal(ui.submits.length, 0);
  ui.unmount();
});

test("first Windows WeChat click installs once, binds, waits for heartbeat and tracks only the accepted ID", async () => {
  let checks = 0;
  const ui = desktop({ api: {
    async listSyncConnectors() {
      ui.actions.push("connectors");
      return { ...ui.connectors, agent_online: ++checks >= 3 };
    },
    async getLocalAgentStatus() {
      ui.actions.push("status");
      return { ...ui.available, running: false, missing_deps: ["synthetic"] };
    },
    async installLocalAgentDeps(token) {
      assert.equal(token, "test-csrf");
      ui.actions.push("install");
      return { ...ui.available, running: false };
    },
    async getSyncRun(id) {
      assert.equal(id, "current");
      return { id, source: "wechat", status: "needs_review", import_batch_id: "review-1" };
    },
  } });
  ui.state.months.wechat = "2025-02";
  const request = ui.state.acquire("wechat");
  await ui.state.acquire("wechat");
  await ui.state.acquire("alipay");
  await tick();
  assert.deepEqual(ui.actions, ["connectors", "status", "install", "bind", "connectors"]);
  assert.match(await ui.render(), /等待本机助手上线/);
  await ui.poll();
  await request;
  assert.deepEqual(ui.submits, [{ source: "wechat", target_month: "2025-02", require_review: true }]);
  assert.match(await ui.render(), /等待桌面助手接收/);
  assert.doesNotMatch(await ui.render(), /去核对|已入账/);
  ui.props.runs = [{ id: "unrelated", source: "wechat", status: "completed" }];
  await ui.poll();
  assert.match(await ui.render(), /待核对，尚未入账[\s\S]*\/import\/review-1/);
  assert.equal(ui.timers.size, 0);
  assert.equal(ui.state.occupied.value, false);
});

test("Alipay prompts distinguish login, merchant date selection and download verification", () => {
  const show = message => syncText.syncRunText({
    source: "alipay", status: "waiting_login", target_month: "2024-02", message,
  });
  assert.match(show("请在支付宝交易记录中点「交易时间」"), /2024-02-01 至 2024-02-29.*搜索/);
  assert.match(show("请在支付宝交易记录里选择日期"), /自定义/);
  assert.match(show("已核对账期。若页面有 Excel 格式下载入口，请点击它继续。"), /Excel 格式/);
  assert.match(show("已核对账期。若支付宝弹出下载验证二维码，请扫码确认。"), /正在等待下载/);
  assert.doesNotMatch(show("请在支付宝交易记录 private-diagnostic"), /private-diagnostic/);
  assert.match(show("unknown"), /扫码或验证/);
});

test("Alipay login, verification, polling loss and failure never imply success or resend POST", async () => {
  const steps = ["waiting_login", "running", null, "failed"];
  const ui = desktop({ api: {
    async getSyncRun(id) {
      const status = steps.shift();
      if (!status) throw new TypeError("offline");
      return { id, status, source: "alipay", error_code: "ALIPAY_LOGIN_TIMEOUT" };
    },
  } });
  await ui.state.acquire("alipay");
  assert.deepEqual(ui.actions, ["connectors", "status", "create"]);
  assert.equal(ui.submits[0].require_review, true);
  for (const pattern of [/等待你在支付宝官方页面扫码/, /扫码或下载验证/, /正在重新查询/, /扫码登录超时/]) {
    await ui.poll();
    const html = await ui.render();
    assert.match(html, pattern);
    assert.doesNotMatch(html, /已入账|去核对/);
  }
  assert.equal(ui.submits.length, 1);
  assert.equal(ui.timers.size, 0);
});

test("missing desktop, optional browser, disabled source, remote and demo cannot start a phantom task", async () => {
  const noDesktop = desktop();
  noDesktop.available.desktop_ready = false;
  noDesktop.available.running = false;
  noDesktop.available.missing_deps = ["synthetic"];
  await noDesktop.state.acquire("wechat");
  assert.match(await noDesktop.render(), /未锁屏的 Windows/);
  assert.deepEqual(noDesktop.actions, ["connectors", "status"]);
  const noBrowser = desktop();
  noBrowser.available.browser_ready = false;
  await noBrowser.state.acquire("alipay");
  assert.match(await noBrowser.render(), /未找到可用浏览器/);
  assert.equal(noBrowser.submits.length, 0);
  await noBrowser.state.acquire("wechat");
  assert.equal(noBrowser.submits.length, 1);
  noBrowser.unmount();
  const disabled = desktop();
  disabled.connectors.items[0].enabled = false;
  await disabled.state.acquire("wechat");
  assert.match(await disabled.render(), /此平台未启用/);
  assert.deepEqual(disabled.actions, ["connectors"]);
  const remote = desktop({ hostname: "example.invalid" });
  remote.connectors.agent_online = false;
  await remote.state.acquire("alipay");
  assert.match(await remote.render(), /没有已绑定的在线助手/);
  assert.deepEqual(remote.actions, ["connectors"]);
  const demo = desktop({ demo: true });
  await demo.state.acquire("wechat");
  assert.deepEqual(demo.actions, []);
});

test("a lost response, missing bill card or interrupted session cannot show an old batch", async () => {
  let attempts = 0;
  const ui = desktop({ api: {
    async createSyncRun(input) {
      if (++attempts === 1) return { ...input, id: "a", status: "needs_review", import_batch_id: "old" };
      if (attempts === 2) return { ...input, id: "b", status: "failed", error_code: "WECHAT_BILL_PERIOD_NOT_FOUND" };
      throw new TypeError("offline");
    },
  } });
  await ui.state.acquire("wechat");
  assert.match(await ui.render(), /\/import\/old/);
  await ui.state.acquire("wechat");
  assert.match(await ui.render(), /没找到当月/);
  assert.doesNotMatch(await ui.render(), /\/import\/old/);
  await ui.state.acquire("wechat");
  assert.match(await ui.render(), /任务可能已提交/);
  assert.equal(attempts, 3);
  assert.equal(ui.timers.size, 0);
  const other = desktop();
  const pending = other.state.acquire("wechat");
  other.auth.session = { user: { id: "B" } };
  await pending;
  assert.deepEqual(other.actions, ["connectors"]);
  assert.equal(other.submits.length, 0);
  assert.equal(other.state.occupied.value, false);
});

test("heartbeat timeout sends no run; switching account cancels waiting", async () => {
  const ui = desktop();
  ui.connectors.agent_online = false;
  const pending = ui.state.acquire("wechat");
  await tick();
  for (let i = 0; i < 19; i++) await ui.poll();
  await pending;
  assert.equal(ui.submits.length, 0);
  assert.match(await ui.render(), /未收到助手心跳/);
  const second = ui.state.acquire("alipay");
  await tick();
  ui.auth.session = null;
  await second;
  assert.equal(ui.timers.size, 0);
  assert.equal(ui.submits.length, 0);
});

test("reopen follows only ongoing manual desktop task and never mistakes duplicates for new bookings", async () => {
  const run = { source: "wechat", trigger_type: "manual", target_month: "2025-03", status: "running" };
  const ui = desktop({
    runs: [
      { ...run, id: "browser", browser_upload: true },
      { ...run, id: "history", status: "needs_review", import_batch_id: "stale" },
      { ...run, id: "resumed" },
    ],
    api: { getSyncRun: async (id) => {
      assert.equal(id, "resumed");
      return { ...run, id, status: "completed", imported_count: 0 };
    } },
  });
  assert.equal(ui.state.occupied.value, true);
  await ui.poll();
  assert.equal(ui.submits.length, 0);
  assert.match(await ui.render(), /无新增入账/);
  assert.doesNotMatch(await ui.render(), /已入账|去核对|stale/);
});

test("desktop API uses one CSRF-protected POST and exact run GET, never file upload", async () => {
  const source = readFileSync(require.resolve("../src/api/sync.ts"), "utf8");
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS },
  });
  const exports = {}, calls = [];
  const fakeFetch = async (path, options) => {
    calls.push({ path, ...options });
    return new Response(JSON.stringify({ id: "test/id" }), { status: 200 });
  };
  new Function("require", "exports", "fetch", outputText)(() => ({ ApiError, isDemo: false }), exports, fakeFetch);
  const input = { source: "alipay", target_month: "2025-03", require_review: true };
  const { id } = await exports.createSyncRun(input, "csrf");
  await exports.getSyncRun(id);
  assert.equal(calls.length, 2);
  assert.equal(calls[0].method, "POST");
  assert.equal(calls[0].path, "/api/sync/runs");
  assert.equal(calls[0].credentials, "include");
  assert.equal(calls[0].headers["X-CSRF-Token"], "csrf");
  assert.deepEqual(JSON.parse(calls[0].body), input);
  assert.equal(calls[1].method, "GET");
  assert.equal(calls[1].path, "/api/sync/runs/test%2Fid");
});


test("WeChat displays real safe running stages, hides unrecognized text, then shows the collector timeout", async () => {
  const progress = [
    "正在查找已登录的电脑版微信窗口…",
    "正在初始化微信账单识别组件…",
    "正在定位 PC 微信「微信支付」账单流水文件卡片…",
    "请将电脑版微信切到前台，助手确认窗口后继续。",
    "C:\\Synthetic\\private.xlsx",
    "已保存微信账单，正在上传归账…",
  ];
  let i = 0;
  const ui = desktop({ api: { async getSyncRun(id) {
    if (i < progress.length) return { id, source: "wechat", status: "running", message: progress[i++] };
    return { id, source: "wechat", status: "failed", error_code: "WECHAT_WINDOW_TIMEOUT" };
  } } });
  await ui.state.acquire("wechat");
  for (const expected of [...progress.slice(0, 4), "微信采集进行中", progress[5]]) {
    await ui.poll();
    const html = await ui.render();
    assert.ok(html.includes(expected), expected);
    assert.doesNotMatch(html, /private\.xlsx/);
    assert.equal(ui.state.occupied.value, true);
  }
  await ui.poll();
  assert.match(await ui.render(), /查找电脑微信窗口超时/);
  assert.equal(ui.state.occupied.value, false);
  assert.equal(ui.submits.length, 1);
});

test("Alipay batch failures link to the existing batch and expose only known codes", async () => {
  for (const [code, hint] of [
    ["UNSUPPORTED_TEMPLATE", "账单表头"],
    ["INVALID_FILE", "无法读取账单文件"],
    ["TOO_MANY_ROWS", "无需重新扫码"],
    ["INTERNAL_ERROR", "服务处理出错"],
    ["BATCH_TIMEOUT", "重试处理"],
    ["PRIVATE_FIXTURE_CODE", "文件已收到"],
  ]) {
    const failed = { source: "alipay", status: "failed", trigger_type: "manual", id: "fixture",
      import_batch_id: "batch-alipay", error_code: code, message: "private-fixture-message" };
    const ui = desktop({ api: { async createSyncRun(input) { return { ...input, ...failed }; } } });
    await ui.state.acquire("alipay");
    const html = await ui.render();
    assert.match(html, /查看批次/);
    assert.ok(html.includes(hint));
    assert.doesNotMatch(html, /PRIVATE_FIXTURE_CODE|private-fixture-message|去核对/);
    if (code !== "PRIVATE_FIXTURE_CODE") assert.ok(html.includes(code));
    if (code === "TOO_MANY_ROWS") {
      assert.match(syncText.syncRunText({ ...failed, browser_upload: true }), /分批导入/);
    }
  }
});

test("Ping An displays calendar progress and the explicit date-selection fallback", () => {
  const setting = "正在设置网银起止日期。";
  const manual = "请在平安网银设置所选账期的起止日期，再点击查询。助手核对后会继续。";
  assert.equal(syncText.syncRunText({ source: "bank", status: "running", message: setting }), setting);
  assert.equal(syncText.syncRunText({ source: "bank", status: "waiting_login", message: manual }), manual);
  assert.equal(syncText.syncRunText({ source: "bank", status: "running", message: "unrecognized text" }), "正在打开平安网银窗口。");
});

test("WeChat distinguishes a clipped card and month verification from missing files", () => {
  for (const message of [
    "已看到文件卡片，正在定位下方的「查看详情」…",
    "当前画面未能确认所选账期，正在查找其他账单卡片…",
    "正在本机核对文件日期，仅提取所选月份的交易…",
  ]) {
    assert.equal(syncText.syncRunText({ source: "wechat", status: "running", message }), message);
  }
  assert.doesNotMatch(syncText.syncRunText({ source: "wechat", status: "running",
    message: "最新消息没有账单文件，正在向上查找微信支付历史…" }), /没有账单文件/);
});

test("a stalled status GET respects exact history terminal row and its late reply cannot restore the lock", async () => {
  let signal, finish;
  const ui = desktop({ api: { getSyncRun(id, readSignal) {
    assert.equal(id, "current");
    signal = readSignal;
    return new Promise((resolve) => { finish = resolve; }); // intentionally ignores abort
  } } });
  await ui.state.acquire("wechat");
  await ui.poll();
  const review = { id: "current", source: "wechat", status: "needs_review", import_batch_id: "batch-current" };
  ui.props.runs = [{ ...review, id: "unrelated" }, { ...review, source: "alipay" }];
  await tick();
  assert.equal(signal.aborted, false);
  assert.equal(ui.state.occupied.value, true);
  ui.props.runs = [review];
  await tick();
  assert.equal(signal.aborted, true);
  assert.equal(ui.state.occupied.value, false);
  assert.match(await ui.render(), /\/import\/batch-current/);
  finish({ ...review, status: "running", import_batch_id: null });
  await tick();
  assert.equal(ui.state.occupied.value, false);
  assert.equal(ui.timers.size, 0);
  assert.match(await ui.render(), /\/import\/batch-current/);
  ui.props.runs = [{ ...review, status: "completed", imported_count: 2 }];
  await tick();
  assert.match(await ui.render(), /已入账 2 笔/);
  assert.doesNotMatch(await ui.render(), /\/import\/batch-current/);
  assert.equal(ui.events.filter((event) => event === "busy").length, 2);
});

test("timeout leaves exact known task active; polling resumes without any POST replay", async () => {
  let read = 0;
  const ui = desktop({ api: { async getSyncRun(id) {
    if (++read === 1) throw new DOMException("delayed response", "TimeoutError");
    if (read === 2) return { id, source: "wechat", status: "running", message: "正在搜索「微信支付」服务号…" };
    return { id, source: "wechat", status: "failed", error_code: "WECHAT_COLLECT_TIMEOUT" };
  } } });
  await ui.state.acquire("wechat");
  await ui.poll();
  await ui.state.acquire("alipay");
  assert.equal(ui.submits.length, 1);
  assert.equal(ui.state.occupied.value, true);
  assert.match(await ui.render(), /暂时无法确认进度/);
  await ui.poll();
  assert.match(await ui.render(), /正在搜索「微信支付」服务号/);
  assert.doesNotMatch(await ui.render(), /暂时无法确认进度/);
  assert.equal(ui.state.occupied.value, true);
  await ui.poll();
  assert.match(await ui.render(), /微信查找或保存账单超时/);
  assert.equal(ui.state.occupied.value, false);
  assert.equal(ui.submits.length, 1);
});

test("WeChat reports bill matching after chat selection and clears the search timeout", async () => {
  for (const timeout of [true, false]) {
    let read = 0;
    const ui = desktop({ api: { async getSyncRun(id) {
      if (++read === 1) return { id, source: "wechat", status: "running", message: "正在搜索「微信支付」服务号…" };
      if (timeout) return { id, source: "wechat", status: "failed", error_code: "WECHAT_SEARCH_TIMEOUT" };
      return { id, source: "wechat", status: "running", message: "已打开「微信支付」，正在核对账单流水文件的账期…" };
    } } });
    await ui.state.acquire("wechat");
    await ui.poll();
    assert.match(await ui.render(), /正在搜索「微信支付」/);
    await ui.poll();
    const html = await ui.render();
    assert.doesNotMatch(html, /正在搜索「微信支付」/);
    assert.match(html, timeout ? /查找「微信支付」超时/ : /正在核对账单流水文件的账期/);
    assert.equal(ui.state.occupied.value, !timeout);
    assert.equal(ui.submits.length, 1);
  }
});

test("ambiguous POST remains locked; explicit read-only lookup follows the actual active run", async () => {
  let submitted = 0, lookups = 0;
  const ui = desktop({ api: {
    async createSyncRun() { submitted++; throw new DOMException("lost response", "TimeoutError"); },
    async listSyncRuns(query) {
      assert.deepEqual(query, { source: "wechat", limit: 100 });
      if (++lookups === 1) throw new DOMException("cannot check yet", "TimeoutError");
      return { items: [{ id: "from-server", source: "wechat", trigger_type: "manual",
        target_month: "2025-03", status: "running" }] };
    },
    async getSyncRun(id) {
      assert.equal(id, "from-server");
      return { id, source: "wechat", status: "needs_review", import_batch_id: "checked" };
    },
  } });
  await ui.state.acquire("wechat");
  assert.match(await ui.render(), /任务可能已提交[\s\S]*查询提交状态/);
  assert.equal(ui.state.occupied.value, true);
  await ui.state.acquire("alipay");
  assert.equal(submitted, 1);
  await ui.state.recoverSubmission("wechat");
  assert.match(await ui.render(), /暂时无法核查提交状态/);
  assert.equal(ui.state.occupied.value, true);
  await ui.state.recoverSubmission("wechat");
  assert.equal(ui.state.occupied.value, true);
  assert.equal(submitted, 1);
  await ui.poll();
  assert.match(await ui.render(), /\/import\/checked/);
  assert.equal(ui.state.occupied.value, false);
});

test("history request replacement and unmount abort the old read; network timeout still schedules a fresh fetch", async () => {
  const reads = [];
  const ui = fixture({ component: "pages/SyncCenter", api: {
    listSyncRuns: (query, signal) => new Promise((resolve, reject) => reads.push({ signal, resolve, reject })),
  } });
  ui.onMount();
  assert.equal(reads.length, 1);
  const fresh = ui.state.loadHistory();
  assert.equal(reads[0].signal.aborted, true);
  reads[0].resolve({ items: [{ id: "outdated" }] });
  reads[1].reject(new DOMException("read exceeded budget", "TimeoutError"));
  await fresh;
  assert.match(ui.state.historyError.value, /页面会继续查询/);
  assert.deepEqual(ui.state.runs.value, []);
  await ui.poll();
  reads[2].resolve({ items: [{ id: "new" }] });
  await tick();
  assert.equal(ui.state.runs.value[0].id, "new");
  assert.equal(ui.state.historyError.value, "");
  await ui.poll();
  ui.unmount();
  assert.equal(reads[3].signal.aborted, true);
  reads[3].resolve({ items: [{ id: "late" }] });
  await tick();
  assert.equal(ui.state.runs.value[0].id, "new");
  assert.equal(ui.timers.size, 0);
});

test("sync API bounds the full response read and forwards cancellation; create never retries on timeout", async () => {
  const source = readFileSync(require.resolve("../src/api/sync.ts"), "utf8");
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS },
  });
  const exports = {}, timers = new Map(), calls = [];
  function setTimer(fn, ms) { timers.set(fn, ms); return fn; }
  const clearTimer = (fn) => timers.delete(fn);
  const fetcher = async (path, options) => {
    calls.push({ path, ...options });
    return {
      ok: true, status: 200, json: () => new Promise((_, reject) => {
        const signal = options.signal;
        if (signal.aborted) reject(signal.reason);
        else signal.addEventListener("abort", () => reject(signal.reason), { once: true });
      }),
    };
  };
  new Function("require", "exports", "fetch", "setTimeout", "clearTimeout", outputText)(
    () => ({ ApiError, isDemo: false }), exports, fetcher, setTimer, clearTimer);
  const details = exports.getSyncRun("synthetic");
  const [[readTimeout, readBudget]] = timers;
  assert.equal(readBudget, 8000);
  readTimeout();
  await assert.rejects(details, { name: "TimeoutError" });
  assert.equal(timers.size, 0);
  const controller = new AbortController();
  const history = exports.listSyncRuns({}, controller.signal);
  controller.abort();
  await assert.rejects(history, { name: "AbortError" });
  assert.equal(timers.size, 0);
  const create = exports.createSyncRun({ source: "wechat", target_month: "2025-03", require_review: true }, "fixture");
  const [[postTimeout, postBudget]] = timers;
  assert.equal(postBudget, 15000);
  postTimeout();
  await assert.rejects(create, { name: "TimeoutError" });
  assert.equal(timers.size, 0);
  assert.equal(calls.filter((c) => c.method === "POST").length, 1);
});


test("sync card and history agree on current and legacy initialization failures, without exposing native text", async () => {
  const startup = "微信采集组件初始化超时。请保持 Windows 已解锁后重试。";
  const ocr = "微信账单识别组件初始化超时。请重试，或使用文件导入。";
  const privateText = "C:\\Private\\SensitiveFixture.xlsx";
  const page = fixture({ component: "pages/SyncCenter" });
  page.state.loading.value = false;
  for (const [code, message, expected] of [
    ["WECHAT_INIT_TIMEOUT", "微信采集组件初始化超时。请保留 Windows 已解锁并重试。", startup],
    ["WECHAT_INIT_TIMEOUT", ocr, ocr],
    ["WECHAT_OCR_INIT_TIMEOUT", privateText, ocr],
    ["WECHAT_INIT_TIMEOUT", privateText, startup],
    ["WECHAT_SEARCH_TIMEOUT", privateText, "查找「微信支付」超时"],
    ["WECHAT_FOREGROUND_TIMEOUT", privateText, "微信未切到前台"],
    ["WECHAT_CHAT_UNCONFIRMED", privateText, "滚动后未能确认会话标题"],
    ["WECHAT_SCROLL_UNSTABLE", privateText, "未能定位最新消息"],
    ["WECHAT_SAVE_PATH_UNVERIFIED", privateText, "助手未点击保存"],
    ["WECHAT_SAVE_CONFLICT", privateText, "请取消覆盖"],
    ["WECHAT_FILE_SAVE_FAILED", privateText, "已提交保存"],
    ["UNRECOGNIZED_NATIVE_ERROR", privateText, "处理未完成，可检查平台与本机助手状态，或使用备用文件导入。"],
  ]) {
    const reported = { id: "synthetic", source: "wechat", trigger_type: "manual", status: "failed",
      imported_count: 0, fetched_count: 0, error_code: code, message };
    const ui = desktop({ api: { async createSyncRun(input) { return { ...reported, ...input }; } } });
    await ui.state.acquire("wechat");
    page.state.runs.value = [{ ...reported, target_month: ui.state.months.wechat }];
    if (code === "WECHAT_SEARCH_TIMEOUT") {
      assert.match(await page.render(), /错误码 WECHAT_SEARCH_TIMEOUT/);
      assert.match(await page.render(), /已超时/);
    }
    for (const html of [await ui.render(), await page.render()]) {
      assert.ok(html.includes(expected), expected);
      assert.doesNotMatch(html, /SensitiveFixture|UNRECOGNIZED_NATIVE_ERROR|微信识别组件初始化超时/);
    }
    assert.equal(ui.state.occupied.value, false);
    assert.equal(ui.timers.size, 0);
  }
});

test("unknown desktop progress and preparation diagnostics stay off the cards and history", async () => {
  const privateText = "C:\\Private\\SensitiveFixture.xlsx";
  const ui = desktop({ api: { getLocalAgentStatus: async () => ({
    available: false, running: false, desktop_ready: false, message: privateText,
  }) } });
  await ui.state.acquire("wechat");
  assert.match(await ui.render(), /未锁屏的 Windows 桌面/);
  assert.doesNotMatch(await ui.render(), /SensitiveFixture/);
  assert.equal(ui.submits.length, 0);

  const page = fixture({ component: "pages/SyncCenter" });
  page.state.loading.value = false;
  const active = { id: "synthetic", source: "wechat", trigger_type: "manual", status: "running",
    target_month: "2025-03", imported_count: 0, fetched_count: 0 };
  page.state.runs.value = [{ ...active, message: privateText }];
  assert.match(await page.render(), /微信采集进行中/);
  assert.doesNotMatch(await page.render(), /SensitiveFixture/);
  page.state.runs.value = [{ ...active, message: "正在初始化微信账单识别组件…" }];
  assert.match(await page.render(), /正在初始化微信账单识别组件/);
});
