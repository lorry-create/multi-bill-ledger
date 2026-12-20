const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { randomUUID } = require('node:crypto');
const ts = require('typescript');
const { reactive } = require('vue');

function load(name, imports = {}) {
  const file = path.resolve(__dirname, '../src/assistant', name + '.ts');
  const module = { exports: {} };
  const { outputText } = ts.transpileModule(fs.readFileSync(file, 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  });
  new Function('module', 'exports', 'require', outputText)(module, module.exports,
    dependency => imports[dependency] ?? require(dependency));
  return module.exports;
}

const validation = load('contracts');
const analysisValidation = load('ledgerAnalysis', { './contracts': validation });
const current = new Date().toLocaleDateString('sv-SE', { timeZone: 'Asia/Shanghai' }).slice(0, 7);

function action() {
  return {
    kind: 'start_sync', route: '/auto-sync', action_id: randomUUID(), request_id: randomUUID(),
    expires_at: new Date(Date.now() + 60_000).toISOString(),
    params: { source: 'bank', start_month: current, end_month: current, account_id: randomUUID(), require_review: true },
  };
}

test('assistant accepts only the reviewed sync handoff with valid dates, account and expiry', () => {
  const valid = action();
  assert.equal(validation.syncAction(valid), true);
  assert.equal(validation.syncAction({ ...valid, route: '/rules' }), false);
  assert.equal(validation.syncAction({ ...valid, run: true }), false);
  assert.equal(validation.syncAction({ ...valid, expires_at: '2020-01-01T00:00:00Z' }), false);
  for (const bad of [{ require_review: false }, { account_id: null }, { start_month: '2020-01' },
    { end_month: '2999-01' }, { source: 'alipay' }, { start_month: current + '-01' }]) {
    assert.equal(validation.syncAction({ ...valid, params: { ...valid.params, ...bad } }), false);
  }
  assert.equal(validation.syncAction({ ...valid, params: { ...valid.params, source: 'alipay', account_id: null } }), true);
});

test('assistant chart and message boundary drops invalid values and rejects unrecognized actions', () => {
  const chart = { version: 1, kind: 'bar', title: '支出', unit: 'fen', metric: 'net_expense',
    period: { start_month: current, end_month: current }, points: [{ key: 'a', label: '条目', value_fen: -1 }] };
  const valid = { id: randomUUID(), kind: 'answer', text: '结果', chart, pending_action: null,
    client_action: null, clarification: null, sources: [{ id: 'kb_net', label: '净支出' }, { html: '<img>' }] };
  assert.equal(validation.chartSpec(chart), true);
  assert.equal(validation.chartSpec({ ...chart, kind: 'donut' }), false);
  assert.equal(validation.chartSpec({ ...chart, points: [...chart.points, ...chart.points] }), false);
  const result = validation.checkedMessage({ ...valid,
    chart: { ...chart, points: [{ key: 'a', label: '条目', value_fen: '100' }] } });
  assert.equal(result.chart, null);
  assert.equal(result.sources.length, 1);
  assert.equal(validation.checkedMessage({ ...valid, client_action: action() }), null);
  assert.equal(validation.checkedMessage({ ...valid, kind: 'notice', client_action: action() }).client_action.kind, 'start_sync');
});

test('assistant passes a handoff once and clears unconsumed handoffs at login changes', () => {
  const auth = reactive({ session: { user: { id: 'a' } }, generation: 1 });
  const inbox = load('actionInbox', { '../session': { auth }, './contracts': validation });
  const active = action();
  assert.equal(inbox.offerAssistantAction(active, 'b:1'), false);
  assert.equal(inbox.offerAssistantAction(active, 'a:1'), true);
  const ticket = inbox.assistantInbox.value;
  assert.equal(inbox.offerAssistantAction(action(), 'a:1'), false);
  assert.equal(inbox.takeAssistantAction(ticket), active);
  assert.equal(inbox.takeAssistantAction(ticket), null);
  assert.equal(inbox.offerAssistantAction(active, 'a:1'), false);
  assert.equal(inbox.offerAssistantAction(action(), 'a:1'), true);
  const stale = inbox.assistantInbox.value;
  auth.generation++;
  assert.equal(inbox.assistantInbox.value, null);
  assert.equal(inbox.takeAssistantAction(stale), null);
  assert.equal(inbox.offerAssistantAction(action(), 'a:1'), false);
});

test('a replacement cookie for the same user retires authorizations from the previous login', async () => {
  let csrf = 'first-session';
  const session = load('../session', { './api': { api: { getSession: async () => ({ user: { id: 'a' }, csrf_token: csrf }) } } });
  const inbox = load('actionInbox', { '../session': session, './contracts': validation });
  await session.restoreSession();
  const owner = inbox.assistantOwner();
  assert.equal(inbox.offerAssistantAction(action(), owner), true);
  await session.restoreSession();
  assert.equal(inbox.assistantOwner(), owner);
  csrf = 'second-session';
  await session.restoreSession();
  assert.notEqual(inbox.assistantOwner(), owner);
  assert.equal(inbox.assistantInbox.value, null);
  assert.equal(inbox.offerAssistantAction(action(), owner), false);
});

test('one composer sends typed text and explicit cloud consent only to assistant transport', () => {
  const { assistantWaitMs, userTextInput } = load('presentation');
  assert.equal(assistantWaitMs(false), 12000);
  assert.equal(assistantWaitMs(true), 30000);
  const text = '  为什么天空是蓝色的？  ';
  assert.deepEqual(userTextInput(text, false), { kind: 'user_text', text: text.trim(), allow_cloud: false });
  assert.deepEqual(userTextInput(text, true), { kind: 'user_text', text: text.trim(), allow_cloud: true });
  assert.equal(userTextInput(text, 'true').allow_cloud, false);
});

test('model receipt requires consent and cannot carry tool state', () => {
  const { replyShapeSafe, replyBadge, routedByDeepSeek } = load('presentation');
  const response = { kind: 'answer', pending_action: null, client_action: null, chart: null, clarification: null };
  const clarification = { ...response, kind: 'clarification', clarification: { options: [] } };
  assert.equal(replyShapeSafe('cloud_public', null, response, true), true);
  assert.equal(replyShapeSafe('cloud_public', null, response, false), false);
  assert.equal(replyShapeSafe('cloud_public', { code: 'MODEL_TIMEOUT' }, response, true), false);
  assert.equal(replyShapeSafe('hybrid_public', null, clarification, true), true);
  assert.equal(replyShapeSafe('hybrid_public', null, clarification, false), false);
  assert.equal(replyShapeSafe('hybrid_public', null, response, true), false);
  assert.equal(replyShapeSafe('local', null, { ...response, chart: {} }, false), true);
  assert.equal(replyShapeSafe('local', { code: 'MODEL_NOT_CONFIGURED' }, response, true), true);
  for (const key of ['pending_action', 'client_action', 'chart']) {
    assert.equal(replyShapeSafe('cloud_public', null, { ...response, [key]: {} }, true), false);
    assert.equal(replyShapeSafe('hybrid_public', null, { ...clarification, [key]: {} }, true), false);
  }
  assert.match(replyBadge('cloud_public').label, /DeepSeek 通用回答/);
  assert.match(replyBadge('hybrid_public').label, /辅助澄清/);
  assert.match(replyBadge('local', 'MODEL_TIMEOUT').detail, /超时/);
  assert.match(replyBadge('local', 'MODEL_CONSENT_REQUIRED').detail, /未开启 DeepSeek.*可勾选/);
  assert.match(replyBadge('local', 'MODEL_NOT_CONFIGURED').detail, /后端尚未配置/);
  assert.match(replyBadge('local', 'MODEL_RATE_LIMITED').detail, /受限/);
  assert.match(replyBadge('local').label, /归账服务处理/);
  const routedReply = { mode: 'local', degradation: null, message: {
    ...response, chart: {}, sources: [{ id: 'deepseek_intent', label: 'DeepSeek 判断意图 · 归账处理' }],
  }};
  assert.equal(replyShapeSafe('local', null, routedReply.message, true), true);
  assert.equal(routedByDeepSeek(routedReply, true), true);
  assert.equal(routedByDeepSeek(routedReply, false), false);
  assert.equal(routedByDeepSeek({ ...routedReply, degradation: { code: 'MODEL_TIMEOUT' } }, true), false);
  assert.equal(routedByDeepSeek({ ...routedReply, message: { ...routedReply.message, sources: [] } }, true), false);
  assert.match(replyBadge('local', undefined, true).label, /DeepSeek 判断意图 · 归账处理/);
  assert.match(replyBadge('local', 'MODEL_TIMEOUT', true).label, /未采用 DeepSeek 结果/);
});

test('new chat separates pending cards, lost read receipts and possibly submitted confirmations', () => {
  const { resetChoice } = load('presentation');
  assert.equal(resetChoice(false, false, null, false), 'reset');
  assert.equal(resetChoice(false, true, null, false), 'drop_pending');
  assert.equal(resetChoice(true, true, null, false), 'busy');
  for (const kind of ['typed', 'option', 'cancel']) {
    assert.equal(resetChoice(false, false, kind, false), 'end_read');
  }
  assert.equal(resetChoice(false, true, 'confirm', false), 'check_write');
  assert.equal(resetChoice(false, true, 'confirm', true), 'ack_write');
  assert.equal(resetChoice(true, true, 'confirm', true), 'busy');
});

test('monetary bars keep one shared signed scale, true zeros and finite geometry', () => {
  const { barsFromFen } = load('bars');
  assert.equal(barsFromFen([]), null);
  assert.equal(barsFromFen([null]), null);
  assert.equal(barsFromFen([NaN]), null);
  const mixed = barsFromFen([-200, 0, 600]);
  assert.equal(mixed.zero, 25);
  assert.deepEqual(mixed.marks, [
    { left: 0, width: 25, sign: 'negative' }, { left: 25, width: 0, sign: 'zero' }, { left: 25, width: 75, sign: 'positive' },
  ]);
  assert.deepEqual(barsFromFen([2500]).marks, [{ left: 0, width: 100, sign: 'positive' }]);
  assert.deepEqual(barsFromFen([-2500]).marks, [{ left: 0, width: 100, sign: 'negative' }]);
  assert.deepEqual(barsFromFen([0]), { zero: 0, allZero: true, marks: [{ left: 0, width: 0, sign: 'zero' }] });
  const bounds = barsFromFen([-Number.MAX_SAFE_INTEGER, Number.MAX_SAFE_INTEGER]);
  assert.equal(bounds.zero, 50);
  assert.equal(bounds.marks[1].width, 50);
});

test('restored message keeps only safe display data, not callbacks or provider payloads', () => {
  const safeChart = { version: 1, kind: 'bar', title: '净支出', unit: 'fen', metric: 'net_expense',
    period: { start_month: current, end_month: current }, points: [{ key: 'a', label: '当月', value_fen: -123 }] };
  const { checkedTranscriptEntry } = load('transcript', { './contracts': validation, './ledgerAnalysis': analysisValidation });
  const raw = { id: randomUUID(), text: '历史显示文字', role: 'assistant', mode: 'local', created_at: new Date().toISOString(),
    chart: safeChart, sources: [{ id: 'ledger_report', label: '月报' }],
    pending_action: { action_id: randomUUID() }, client_action: action(), clarification: { question_id: randomUUID() },
    hidden_summary: 'do not render', provider_payload: 'do not render',
  };
  const restored = checkedTranscriptEntry(raw);
  assert.equal(restored.text, raw.text);
  assert.deepEqual(restored.chart, safeChart);
  assert.deepEqual(restored.sources, raw.sources);
  for (const key of ['pending_action','client_action','clarification','hidden_summary','provider_payload']) {
    assert.equal(Object.hasOwn(restored, key), false);
  }
  const user = checkedTranscriptEntry({ ...raw, id: randomUUID() + '-u', role: 'user' });
  assert.equal(user.chart, null);
  assert.equal(checkedTranscriptEntry({ ...raw, id: randomUUID() + '-u', role: 'assistant' }), null);
  assert.equal(user.mode, undefined);
  assert.deepEqual(user.sources, []);
  assert.equal(checkedTranscriptEntry({ ...raw, id: 'invalid' }), null);
  assert.equal(checkedTranscriptEntry({ ...raw, chart: { ...safeChart, points: [] } }).chart, null);
});

test('only read/clarification turns auto-poll and never repeat a decision', () => {
  const { receiptPollDelays } = load('presentation');
  assert.equal(receiptPollDelays('typed').length, 3);
  assert.equal(receiptPollDelays('option').length, 3);
  assert.equal(receiptPollDelays('confirm').length, 0);
  assert.equal(receiptPollDelays('cancel').length, 0);
});

test('live and archived answer limits count Unicode codepoints, with the same 3,600 cap', () => {
  const { checkedTranscriptEntry } = load('transcript', { './contracts': validation, './ledgerAnalysis': analysisValidation });
  const text = '😃'.repeat(950) + '这是合成测试';
  const live = { id: randomUUID(), kind: 'answer', text, chart: null, pending_action: null, client_action: null,
    clarification: null, sources: [] };
  assert.ok(text.length > 1800 && Array.from(text).length < 1800);
  assert.equal(validation.checkedMessage(live).text, text);
  assert.equal(checkedTranscriptEntry({ ...live, role: 'assistant' }).text, text);
  const max = '🌟'.repeat(3600);
  assert.equal(validation.checkedMessage({ ...live, text: max }).text, max);
  assert.equal(checkedTranscriptEntry({ ...live, text: max, role: 'assistant' }).text, max);
  assert.equal(validation.checkedMessage({ ...live, text: max + '。' }), null);
  assert.equal(checkedTranscriptEntry({ ...live, text: max + '。', role: 'assistant' }), null);
});

test('text-only model blocks handle headings, lists, comparisons, links and fenced or partial code', () => {
  const { answerBlocks } = load('answerBlocks');
  const fence = '`'.repeat(3);
  const input = ['# 一个示例', '', '- 输入', '- 结果', '', '文字 A < B > C [说明](https://example.test/)', '',
    fence + 'html', '<button onclick="doThis()">字面标签</button>', fence, '', '3. 回顾', '4. 展开'].join('\n');
  const result = answerBlocks(input);
  assert.deepEqual(result.map(b => b.kind), ['heading','bullet','paragraph','code','numbered']);
  assert.equal(result[2].text, '文字 A < B > C [说明](https://example.test/)');
  assert.equal(result[3].text, '<button onclick="doThis()">字面标签</button>');
  assert.equal(result[3].language, 'html');
  assert.deepEqual(result[4].items, ['回顾','展开']);
  assert.equal(result[4].start, 3);
  assert.deepEqual(answerBlocks(fence + 'python\nprint("ok")'), [{ kind: 'code', text: 'print("ok")', language: 'python' }]);
});

test('ledger interpretation is separately opted in and remains a passive display', () => {
  const { userTextInput } = load('presentation');
  assert.equal(Object.hasOwn(userTextInput('本月净支出', false, true), 'allow_ledger_analysis'), false);
  assert.equal(Object.hasOwn(userTextInput('本月净支出', true), 'allow_ledger_analysis'), false);
  assert.deepEqual(userTextInput('本月净支出', true, true),
    { kind: 'user_text', text: '本月净支出', allow_cloud: true, allow_ledger_analysis: true });
  const { checkedLedgerAnalysis, ledgerAnalysisHint } = load('ledgerAnalysis', { './contracts': validation });
  assert.deepEqual(checkedLedgerAnalysis({ status: 'answered', text: '解释已核算汇总', code: null, route: '/sync' }),
    { status: 'answered', text: '解释已核算汇总', code: null });
  assert.equal(checkedLedgerAnalysis({ status: 'answered', text: '😃'.repeat(361) }), null);
  assert.equal(checkedLedgerAnalysis({ status: 'answered', text: '😃'.repeat(360) }).text.length, 720);
  assert.deepEqual(checkedLedgerAnalysis({ status: 'unavailable', code: 'MODEL_TIMEOUT', text: '忽略这个失败正文' }),
    { status: 'unavailable', code: 'MODEL_TIMEOUT', text: null });
  assert.match(ledgerAnalysisHint('MODEL_TIMEOUT'), /归账结果不受影响/);
  const { checkedTranscriptEntry } = load('transcript', { './contracts': validation,
    './ledgerAnalysis': { checkedLedgerAnalysis } });
  const base = { id: randomUUID(), role: 'assistant', mode: 'local', text: '本地结果保留',
    ledger_analysis: { status: 'answered', text: '历史解读' } };
  assert.equal(checkedTranscriptEntry(base).ledgerAnalysis.text, '历史解读');
  assert.equal(checkedTranscriptEntry({ ...base, mode: 'cloud_public' }).ledgerAnalysis, null);
});

test('the composer asks for the missing ledger party only when the latest reply has a slot', () => {
  const { assistantInputHint } = load('presentation');
  assert.match(assistantInputHint(), /账期和对方/);
  assert.equal(assistantInputHint([{ id: 'ledger_recipient_needed' }]), '回复账本上的收款方名称');
  assert.equal(assistantInputHint([{ id: 'ledger_payer_needed' }]), '回复账本上的付款方名称');
  assert.equal(assistantInputHint([{ id: 'deepseek_intent', label: 'ledger_recipient_needed' }]), assistantInputHint());
});
