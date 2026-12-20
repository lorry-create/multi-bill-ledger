<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRouter } from "vue-router";
import { MessageCircle, RotateCcw, Send, X } from "@lucide/vue";
import { ApiError } from "../../api";
import type { AssistantConversation, AssistantDecisionInput, AssistantMessage, AssistantMessageInput } from "../../api/client.generated";
import type { AssistantPendingAction } from "../../assistant/contracts";
import { AssistantReplyFormatError, assistantHistory, assistantReceipt, assistantStatus, clearAssistantContext, closeAssistant, decideAssistant, openAssistant, resumeAssistant, sendAssistant } from "../../api/assistant";
import type { AssistantTransportReply } from "../../api/assistant";
import { assistantInputHint, assistantWaitMs, replyBadge, replyShapeSafe, receiptPollDelays, resetChoice, routedByDeepSeek, userTextInput } from "../../assistant/presentation";
import type { AssistantReceiptKind, AssistantResetChoice } from "../../assistant/presentation";
import { transcriptTime } from "../../assistant/transcript";
import type { TranscriptEntry } from "../../assistant/transcript";
import { checkedLedgerAnalysis, ledgerAnalysisHint } from "../../assistant/ledgerAnalysis";
import type { LedgerAnalysis } from "../../assistant/ledgerAnalysis";
import { assistantOwner, offerAssistantAction } from "../../assistant/actionInbox";
import { categories, sources } from "../../format";
import { auth, errorText, withCsrfRetry } from "../../session";
import AssistantChart from "./AssistantChart.vue";
import AssistantAnswer from "./AssistantAnswer.vue";

const router = useRouter();
const dialog = ref<HTMLDialogElement>();
const launcher = ref<HTMLButtonElement>();
const input = ref<HTMLTextAreaElement>();
const visible = ref(false);
const conversation = ref<AssistantConversation | null>(null);
type Bubble = { id: string; text: string; reply?: AssistantMessage; saved?: TranscriptEntry;
  richText?: boolean; badge?: ReturnType<typeof replyBadge>; ledgerAnalysis?: LedgerAnalysis | null };
const messages = ref<Bubble[]>([]);
const historyState = ref<"idle" | "busy" | "ready" | "failed">("idle");
const historyBefore = ref<number | null>(null);
const allowCloud = ref(false);
const allowLedgerAnalysis = ref(false);
const cloudPaused = ref(false);
const draft = ref("");
const busy = ref(false);
const error = ref("");
const resetNotice = ref("");
const askBeforeReset = ref(false);
const receiptMissing = ref(false);
const needsHistoryRefresh = ref(false);
const pendingCard = ref<HTMLElement>();
const resetPrompt = ref<HTMLElement>();
const pending = ref<AssistantPendingAction | null>(null);
const clock = ref(Date.now());
const expired = computed(() => !!pending.value && Date.parse(pending.value.expires_at) <= clock.value);
const availableChoice = computed(() => messages.value.at(-1)?.reply?.clarification);
const inputHint = computed(() => {
  const latest = messages.value.at(-1);
  return assistantInputHint(latest?.reply?.sources ?? latest?.saved?.sources);
});
const hasPendingAction = computed(() => !!pending.value && !expired.value);
const localSite = ["localhost", "127.0.0.1", "[::1]"].includes(window.location.hostname);
const log = ref<HTMLDivElement>();
const quick = ["本月净支出是多少？", "本月最大三笔消费", "查本月账单有没有转出", "导入前三个月的支付宝账单", "如何同步微信账单？", "把微信里的瑞幸咖啡设为餐饮"];
const links: Record<string, string> = {
  ledger_report: "/report", kb_net: "/report", kb_reconcile: "/reconciliation",
  kb_sync: "/sync", kb_rule: "/rules", classification_rules: "/rules", ledger_import: "/import",
};
let active: AbortController | undefined;
let epoch = 0;
let timer: ReturnType<typeof setInterval> | undefined;
type Delivery = {
  id: string; request_id: string; revision: number; owner: string; epoch: number;
  allowCloud: boolean; allowLedgerAnalysis?: boolean; kind: AssistantReceiptKind; syncWrite?: boolean; confirmedSync?: string; originalText?: string;
};
const uncertain = ref<Delivery | null>(null);
const nextReset = computed(() => resetChoice(busy.value, hasPendingAction.value, uncertain.value?.kind ?? null, receiptMissing.value));
const canRequestReset = computed(() => historyState.value === "ready" &&
  (nextReset.value === "reset" || nextReset.value === "drop_pending"));
const canRecoverHistory = computed(() => !busy.value && !hasPendingAction.value && uncertain.value?.kind !== "confirm" &&
  (needsHistoryRefresh.value || uncertain.value?.kind === "typed" || uncertain.value?.kind === "option" || uncertain.value?.kind === "cancel"));

function show() {
  visible.value = true;
  dialog.value?.showModal();
  if (historyState.value === "idle" || historyState.value === "failed") restoreSaved();
  else input.value?.focus();
}
function close(restoreFocus = true) {
  dialog.value?.close();
  visible.value = false;
  if (restoreFocus) launcher.value?.focus();
}

function clear() {
  epoch++;
  active?.abort();
  active = undefined;
  conversation.value = null;
  pending.value = null;
  uncertain.value = null;
  messages.value = [];
  historyState.value = "idle";
  historyBefore.value = null;
  draft.value = error.value = "";
  busy.value = false;
  allowCloud.value = false;
  allowLedgerAnalysis.value = false;
  cloudPaused.value = false;
  askBeforeReset.value = false;
  receiptMissing.value = false;
  needsHistoryRefresh.value = false;
  resetNotice.value = "";
}

watch(assistantOwner, () => { clear(); close(false); }, { flush: "sync" });
watch(hasPendingAction, (pendingNow) => { if (!pendingNow) askBeforeReset.value = false; });

function changeConsent(event: Event) {
  const enabled = (event.target as HTMLInputElement).checked;
  if (enabled && cloudPaused.value) {
    (event.target as HTMLInputElement).checked = false;
    return;
  }
  allowCloud.value = enabled;
  if (enabled) return;
  allowLedgerAnalysis.value = false;
  const id = conversation.value?.conversation_id;
  if (!id) return;
  cloudPaused.value = true;
  const previousEpoch = epoch;
  void inRequest(async (signal, owner) => {
    await authorized(owner, signal, token => clearAssistantContext(id, token, signal));
    if (!signal.aborted && previousEpoch === epoch && owner === assistantOwner() &&
        conversation.value?.conversation_id === id) {
      cloudPaused.value = false;
      resetNotice.value = "DeepSeek 已关闭，旧的外发上下文已清除。归账对话记录保留。";
    }
  });
}
onMounted(() => { timer = setInterval(() => { clock.value = Date.now(); }, 1000); });
onBeforeUnmount(() => { clearInterval(timer); active?.abort(); });

async function append(item: Bubble) {
  const node = log.value;
  const nearEnd = !node || node.scrollHeight - node.clientHeight - node.scrollTop < 80;
  messages.value.push(item);
  await nextTick();
  if (nearEnd && log.value) log.value.scrollTop = log.value.scrollHeight;
}

function bubbleFromHistory(entry: TranscriptEntry): Bubble {
  return {
    id: entry.id, text: entry.text, saved: entry, richText: entry.role === "assistant" && entry.mode === "cloud_public",
    ledgerAnalysis: entry.ledgerAnalysis,
    badge: entry.role === "assistant" && entry.mode
      ? replyBadge(entry.mode, entry.degradation, entry.sources.some(source => source.id === "deepseek_intent"))
      : undefined,
  };
}

function restoreSaved(force = false) {
  if (historyState.value === "busy" || busy.value || (historyState.value === "ready" && !force) ||
      (force && !canRecoverHistory.value) || uncertain.value?.kind === "confirm") return;
  const capturedEpoch = epoch;
  const waiting = uncertain.value;
  const retainedDraft = draft.value;
  void inRequest(async (signal, owner) => {
    historyState.value = "busy";
    const current = () => !signal.aborted && epoch === capturedEpoch && owner === assistantOwner();
    try {
      const resumed = await authorized(owner, signal, token => resumeAssistant(token, signal));
      if (!current()) return;
      const page = await assistantHistory(signal);
      if (!current()) return;
      if ((resumed?.conversation_id ?? null) !== (page.conversation?.conversation_id ?? null)) {
        throw new Error("当前对话发生变化。");
      }
      // Old cards and callbacks stay display-only; an authorized browser must make a fresh proposal.
      allowCloud.value = false;
      allowLedgerAnalysis.value = false;
      pending.value = null;
      uncertain.value = null;
      conversation.value = page.conversation;
      messages.value = page.entries.map(bubbleFromHistory);
      historyBefore.value = page.next_before;
      historyState.value = "ready";
      needsHistoryRefresh.value = false;
      receiptMissing.value = false;
      if (force) {
        const wasRecorded = waiting && page.entries.some(entry =>
          entry.id === waiting.request_id || entry.id === waiting.request_id + "-u");
        draft.value = retainedDraft || (!wasRecorded ? waiting?.originalText ?? "" : "");
        resetNotice.value = "已恢复服务端对话。未重发旧消息；未收到的内容可手动重新输入。";
      }
      await nextTick();
      if (current() && visible.value) {
        if (log.value) log.value.scrollTop = log.value.scrollHeight;
        input.value?.focus();
      }
    } finally {
      if (epoch === capturedEpoch && historyState.value === "busy") historyState.value = "failed";
    }
  });
}

function loadOlder() {
  const before = historyBefore.value;
  const session = conversation.value?.conversation_id;
  const capturedEpoch = epoch;
  if (before === null || !session || historyState.value !== "ready" || uncertain.value) return;
  void inRequest(async (signal, owner) => {
    const page = await assistantHistory(signal, before);
    const current = () => !signal.aborted && epoch === capturedEpoch && owner === assistantOwner() &&
      session === conversation.value?.conversation_id;
    if (!current()) return;
    if (page.conversation?.conversation_id !== session) {
      error.value = "当前对话已经切换。请重新打开后再读取。";
      return;
    }
    const loaded = new Set(messages.value.map(message => message.id));
    const height = log.value?.scrollHeight ?? 0;
    const top = log.value?.scrollTop ?? 0;
    messages.value = page.entries.filter(entry => !loaded.has(entry.id)).map(bubbleFromHistory).concat(messages.value);
    historyBefore.value = page.next_before;
    await nextTick();
    if (current() && log.value) log.value.scrollTop = log.value.scrollHeight - height + top;
  });
}

async function inRequest(
  work: (signal: AbortSignal, owner: string) => Promise<void>, waitMs = assistantWaitMs(false), receiptLookup = false,
) {
  const owner = assistantOwner();
  if (busy.value || !owner) return;
  const controller = new AbortController();
  active = controller;
  busy.value = true;
  error.value = "";
  resetNotice.value = "";
  const timeout = setTimeout(() => controller.abort(), waitMs);
  try {
    await work(controller.signal, owner);
  } catch (cause) {
    if (active !== controller || owner !== assistantOwner()) return;
    if (cause instanceof ApiError && cause.status < 500) {
      const failed = uncertain.value;
      if (receiptLookup && uncertain.value?.kind === "confirm" && (cause.status === 404 || cause.status === 410)) {
        receiptMissing.value = true;
        error.value = "找不到本次确认的回执。请先核对同步历史或分类规则，不要重复提交。";
        return;
      }
      if (cause.status !== 404 || !uncertain.value) uncertain.value = null;
      if (cause.status === 410) pending.value = null;
      const seconds = cause.payload.error.details?.retry_after_seconds;
      error.value = cause.status === 429 && seconds ? `${cause.payload.error.message} ${seconds} 秒后可重试。` : errorText(cause);
      if (failed && (failed.kind === "typed" || failed.kind === "option") &&
          (cause.status === 409 || cause.status === 410 || cause.status === 404)) {
        if (failed.originalText && !draft.value && (cause.status === 409 || cause.status === 410)) draft.value = failed.originalText;
        needsHistoryRefresh.value = true;
        // Do not create a replacement conversation or re-submit a message behind the user's back.
        if (cause.status === 404) {
          error.value = "还没找到这条问题的回执。可先恢复对话，查看已保存的回复。";
          return;
        }
      }
      if ((cause.status === 409 || cause.status === 410) && conversation.value && !controller.signal.aborted) {
        try {
          const state = await assistantStatus(conversation.value.conversation_id, controller.signal);
          if (assistantOwner() === owner && active === controller) {
            // Refresh may see an action created in a different browser. Keep only a card already shown here.
            const ownCard = pending.value && pending.value.action_id === state.pending_action?.action_id
              ? state.pending_action : null;
            conversation.value = { ...state, pending_action: ownCard };
            pending.value = ownCard;
            if (state.pending_action && !ownCard) {
              needsHistoryRefresh.value = true;
              error.value = "另一窗口有未确认操作。可去原窗口处理，或恢复对话并放弃旧确认。";
            }
          }
        } catch (statusError) {
          if (assistantOwner() === owner && active === controller && statusError instanceof ApiError &&
              (statusError.status === 404 || statusError.status === 410)) conversation.value = null;
        }
      }
      if (cause.status === 404 && uncertain.value) error.value = "未找到本次回执。请先在规则页或同步历史核对。";
    } else if (cause instanceof AssistantReplyFormatError) {
      error.value = uncertain.value?.kind === "confirm"
        ? "已收到确认回执，但格式无法核对。请查询原回执，不要重复提交。"
        : "已收到服务回复，但暂无法显示。可恢复已保存的对话，不必重复发送。";
      if (uncertain.value && uncertain.value.kind !== "confirm") needsHistoryRefresh.value = true;
    } else {
      error.value = uncertain.value?.kind === "confirm"
        ? "未收到确认回执。请查询原回执，不要重复提交。"
        : uncertain.value ? "暂未收到回复。可查原回执，或恢复已保存的对话。" : "暂时无法连接归账服务。";
    }
  } finally {
    clearTimeout(timeout);
    if (active === controller) {
      active = undefined;
      busy.value = false;
    }
  }
}

function authorized<T>(owner: string, signal: AbortSignal, invoke: (token: string) => Promise<T>) {
  return withCsrfRetry(token => {
    if (assistantOwner() !== owner || signal.aborted) throw new DOMException("Stopped", "AbortError");
    return invoke(token);
  });
}

function currentDelivery(ticket: Delivery, signal: AbortSignal) {
  return !signal.aborted && assistantOwner() === ticket.owner && epoch === ticket.epoch &&
    conversation.value?.conversation_id === ticket.id;
}

async function accept(result: AssistantTransportReply | null, ticket: Delivery, signal: AbortSignal) {
  if (!currentDelivery(ticket, signal) || uncertain.value?.request_id !== ticket.request_id) return;
  if (!result) {
    error.value = "仍在处理，请查询本次回执。";
    return;
  }
  if (result.conversation_id !== ticket.id || result.request_id !== ticket.request_id || result.revision !== ticket.revision + 1) {
    throw new AssistantReplyFormatError("回执不匹配");
  }
  if (!replyShapeSafe(result.mode, result.degradation, result.message, ticket.allowCloud)) {
    throw new AssistantReplyFormatError("助手回执与本次提问类型不符");
  }
  if (result.message.client_action && result.message.client_action.action_id !== ticket.confirmedSync) {
    throw new AssistantReplyFormatError("此请求没有确认同步");
  }
  if (!conversation.value) throw new Error("会话已结束");
  conversation.value = { ...conversation.value, revision: result.revision, pending_action: result.message.pending_action };
  uncertain.value = null;
  receiptMissing.value = false;
  needsHistoryRefresh.value = false;
  if (ticket.kind === "typed" && !ticket.allowCloud) {
    cloudPaused.value = false;
  }
  pending.value = result.message.pending_action;
  const badge = replyBadge(result.mode, result.degradation?.code, routedByDeepSeek(result, ticket.allowCloud));
  const ledgerAnalysis = result.mode === "local" && result.message.kind === "answer" &&
      !result.message.pending_action && !result.message.client_action && !result.message.clarification &&
      ticket.allowCloud && ticket.allowLedgerAnalysis
    ? checkedLedgerAnalysis("ledger_analysis" in result.message ? result.message.ledger_analysis : null) : null;
  await append({ id: result.message.id, text: result.message.text, reply: result.message,
    richText: result.mode === "cloud_public", badge, ledgerAnalysis });
  const action = result.message.client_action;
  if (!action || !currentDelivery(ticket, signal)) return;
  const onSyncPage = () => ["/sync", "/auto-sync"].includes(router.currentRoute.value.path);
  try {
    if (!onSyncPage()) await router.push("/auto-sync");
    await nextTick();
    if (!currentDelivery(ticket, signal)) return;
    if (!onSyncPage()) throw new Error("同步页未打开");
    if (!offerAssistantAction(action, ticket.owner)) {
      error.value = "本次动作已失效或已处理。请核对同步记录。";
      return;
    }
    close(false);
  } catch {
    error.value = "无法打开同步页，请重新提议。";
  }
}

function waitForReceipt(signal: AbortSignal, milliseconds: number): Promise<boolean> {
  if (signal.aborted) return Promise.resolve(false);
  return new Promise(resolve => {
    const stop = () => finish(false);
    const timer = setTimeout(() => finish(true), milliseconds);
    function finish(ready: boolean) {
      clearTimeout(timer);
      signal.removeEventListener("abort", stop);
      resolve(ready);
    }
    signal.addEventListener("abort", stop, { once: true });
  });
}

function submitMessage(message: Exclude<AssistantMessageInput["input"], { kind: "public_topic" }>, value: string) {
  if (uncertain.value || hasPendingAction.value || historyState.value !== "ready" || needsHistoryRefresh.value) return;
  const allowCloudThisTurn = message.kind === "user_text" && "allow_cloud" in message && message.allow_cloud === true;
  const allowLedgerThisTurn = allowCloudThisTurn && "allow_ledger_analysis" in message && message.allow_ledger_analysis === true;
  void inRequest(async (signal, owner) => {
    if (!conversation.value) {
      const opened = await authorized(owner, signal, token => openAssistant(token, signal));
      if (signal.aborted || assistantOwner() !== owner) return;
      conversation.value = opened;
    }
    const state = conversation.value;
    const request: AssistantMessageInput = {
      request_id: crypto.randomUUID(), expected_revision: state.revision,
      input: message,
    };
    const ticket: Delivery = { id: state.conversation_id, request_id: request.request_id, revision: state.revision, owner, epoch,
      kind: message.kind === "user_text" ? "typed" : "option", allowCloud: allowCloudThisTurn, allowLedgerAnalysis: allowLedgerThisTurn,
      originalText: message.kind === "user_text" ? value : undefined };
    uncertain.value = ticket;
    pending.value = null;
    if (message.kind === "user_text") draft.value = "";
    void append({ id: request.request_id, text: value });
    let result = await authorized(owner, signal, token => sendAssistant(ticket.id, request, token, signal));
    for (const delay of receiptPollDelays(ticket.kind)) {
      if (result || !currentDelivery(ticket, signal) || !await waitForReceipt(signal, delay) ||
          !currentDelivery(ticket, signal)) break;
      // The request ID stays fixed. Only GET polls an already accepted message.
      result = await assistantReceipt(ticket.id, ticket.request_id, signal);
    }
    await accept(result, ticket, signal);
  }, assistantWaitMs(allowCloudThisTurn));
}

function ask(text?: string, option?: { question_id: string; option_id: string }) {
  const value = (text ?? draft.value).trim();
  if (!option && !value) return;
  submitMessage(option ? { kind: "select_option", ...option } : userTextInput(value, allowCloud.value, allowLedgerAnalysis.value), value);
}

function suggestion(card: AssistantPendingAction): string {
  return card.kind === "create_rule"
    ? "把" + sources[card.preview.source] + "里的" + card.preview.merchant + "设为" + categories[card.preview.category] + "分类规则"
    : "同步" + (card.preview.source === "bank" ? "平安银行" : sources[card.preview.source]) + " " +
      card.preview.start_month + (card.preview.start_month !== card.preview.end_month ? "到" + card.preview.end_month : "") + " 账单";
}

function decide(decision: "confirm" | "cancel", edit = false) {
  const card = pending.value;
  const state = conversation.value;
  if (!card || !state || expired.value || uncertain.value) return;
  askBeforeReset.value = false;
  void inRequest(async (signal, owner) => {
    const request: AssistantDecisionInput = { request_id: crypto.randomUUID(), expected_revision: state.revision, decision };
    const ticket: Delivery = { id: state.conversation_id, request_id: request.request_id, revision: state.revision,
      owner, epoch, kind: decision, allowCloud: false, syncWrite: card.kind === "sync_statement",
      confirmedSync: decision === "confirm" && card.kind === "sync_statement" ? card.action_id : undefined };
    uncertain.value = ticket;
    const result = await authorized(owner, signal, token => decideAssistant(ticket.id, card.action_id, request, token, signal));
    await accept(result, ticket, signal);
    if (edit && result && currentDelivery(ticket, signal)) {
      draft.value = suggestion(card);
      input.value?.focus();
    }
  });
}

function recover() {
  const ticket = uncertain.value;
  if (ticket) void inRequest(async (signal, owner) => {
    if (ticket.owner !== owner) return;
    await accept(await assistantReceipt(ticket.id, ticket.request_id, signal), ticket, signal);
  }, assistantWaitMs(false), true);
}

function requestReset() {
  if (nextReset.value === "drop_pending") {
    askBeforeReset.value = !askBeforeReset.value;
    if (askBeforeReset.value) void nextTick(() => resetPrompt.value?.scrollIntoView({ block: "nearest" }));
  } else if (nextReset.value === "reset") {
    reset("reset");
  }
}

function reset(choice: AssistantResetChoice) {
  if (historyState.value !== "ready" || choice !== nextReset.value || choice === "busy" || choice === "check_write") return;
  const id = conversation.value?.conversation_id;
  const capturedEpoch = epoch;
  const finish = () => {
    clear();
    historyState.value = "ready";
    resetNotice.value = "已开始新的对话。不会继续旧上下文，DeepSeek 已关闭。";
    void nextTick(() => { if (visible.value) input.value?.focus(); });
  };
  if (!id) return finish();
  void inRequest(async (signal, owner) => {
    try {
      await authorized(owner, signal, token => closeAssistant(id, token, signal));
    } catch (cause) {
      if (signal.aborted || assistantOwner() !== owner || capturedEpoch !== epoch) return;
      // A 404/410 for the old conversation is an authoritative absence, not a failed close.
      if (!(cause instanceof ApiError) || ![404, 410].includes(cause.status)) {
        if (cause instanceof ApiError && cause.status === 401) {
          errorText(cause);
          return;
        }
        error.value = cause instanceof ApiError && cause.status === 409
          ? "旧对话仍有请求在处理。暂未清空，请等结果或查询回执后重试。"
          : "暂未能关闭旧对话。内容没有清空，请恢复连接后重试。";
        return;
      }
    }
    if (!signal.aborted && assistantOwner() === owner && capturedEpoch === epoch &&
        conversation.value?.conversation_id === id) finish();
  });
}

function onKeyDown(event: KeyboardEvent) {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    ask();
  }
}
</script>

<template>
  <button ref="launcher" class="assistant-launcher" type="button" aria-label="打开归账助手"
    aria-controls="assistant-drawer" :aria-expanded="visible" @click="show">
    <MessageCircle :size="21"/><span>归账助手</span>
  </button>
  <Teleport to="body">
    <dialog ref="dialog" id="assistant-drawer" class="assistant-drawer" aria-labelledby="assistant-title" @cancel.prevent="close()">
      <header class="assistant-head">
        <div><h2 id="assistant-title">归账助手</h2><p>文字和图表保存在归账服务里，重新打开可接着问</p></div>
        <button class="assistant-icon" type="button" title="新对话：清空上一段上下文" aria-label="新对话" :disabled="!canRequestReset" @click="requestReset"><RotateCcw :size="18"/></button>
        <button class="assistant-icon" type="button" aria-label="关闭归账助手" @click="close()"><X :size="21"/></button>
      </header>
      <div ref="log" class="assistant-log">
        <div v-if="historyBefore !== null" class="assistant-choice">
          <button type="button" :disabled="busy || !!uncertain" @click="loadOlder">查看更早消息</button>
        </div>
        <div v-if="historyState === 'failed'" class="assistant-choice">
          <p class="assistant-status" role="status">未能读取已有对话，为避免覆盖，请先重试。</p>
          <button type="button" :disabled="busy" @click="restoreSaved(!!uncertain || needsHistoryRefresh)">重试读取对话</button>
        </div>
        <section v-if="askBeforeReset" ref="resetPrompt" class="assistant-card" aria-label="开始新对话">
          <h3>取消未确认操作并开始新对话？</h3>
          <p>这张确认卡还未提交。清空不会执行它，也不会取消已提交的任务。</p>
          <div class="assistant-choice">
            <button type="button" class="assistant-primary" :disabled="busy" @click="reset('drop_pending')">取消未确认操作并清空</button>
            <button type="button" :disabled="busy" @click="askBeforeReset = false">保留当前对话</button>
          </div>
        </section>
        <div v-if="historyState === 'ready' && !messages.length" class="assistant-welcome">
          <h3>直接输入你想问的问题</h3>
          <ul><li v-for="example in quick" :key="example"><button type="button" @click="draft = example; input?.focus()">{{ example }}</button></li></ul>
          <p v-if="!localSite">公网页面的助手暂不能发起桌面采集；可以到<RouterLink to="/sync" @click="close(false)">同步页</RouterLink>使用已绑定的兼容设备，或<RouterLink to="/import" @click="close(false)">导入官方账单文件</RouterLink>。</p>
        </div>
         <div class="assistant-messages" role="log" aria-label="对话消息">
        <article v-for="item in messages" :key="item.id" class="assistant-message"
          :class="{ 'assistant-user': item.saved ? item.saved.role === 'user' : !item.reply }">
          <small v-if="item.badge" class="assistant-badge">{{ item.badge.label }}</small>
          <time v-if="item.saved?.created_at" class="assistant-time" :datetime="item.saved.created_at">{{ transcriptTime(item.saved.created_at) }}</time>
          <small v-if="item.ledgerAnalysis" class="assistant-badge">归账核算：以下为账本查询结果</small>
          <AssistantAnswer v-if="item.richText" :text="item.text"/>
          <p v-else>{{ item.text }}</p>
          <small v-if="item.badge?.detail" class="assistant-degradation">{{ item.badge.detail }}</small>
          <AssistantChart v-if="item.reply?.chart" :chart="item.reply.chart"/>
          <AssistantChart v-else-if="item.saved?.chart" :chart="item.saved.chart"/>
          <section v-if="item.ledgerAnalysis" class="assistant-ledger-analysis" aria-label="DeepSeek 解读">
            <h3>DeepSeek 解读</h3>
            <small>解读基于允许发送的汇总，不是再次核算或核验原始交易。金额以上方归账结果为准。</small>
            <AssistantAnswer v-if="item.ledgerAnalysis.status === 'answered' && item.ledgerAnalysis.text" :text="item.ledgerAnalysis.text"/>
            <p v-else role="status">{{ ledgerAnalysisHint(item.ledgerAnalysis.code) }}</p>
          </section>
          <div v-if="item.reply?.sources.length || item.saved?.sources.length" class="assistant-sources">
            <template v-for="source in item.reply?.sources ?? item.saved?.sources ?? []" :key="source.id">
              <RouterLink v-if="links[source.id]" :to="links[source.id]!" @click="close(false)">{{ source.label }}</RouterLink>
            </template>
          </div>
        </article>
        </div>
        <section v-if="availableChoice" class="assistant-choice" aria-label="补充条件">
          <button v-for="option in availableChoice.options" :key="option.id" type="button" :disabled="busy || !!uncertain"
            @click="ask(option.label, { question_id: availableChoice.question_id, option_id: option.id })">{{ option.label }}</button>
        </section>
        <section v-if="pending" ref="pendingCard" class="assistant-card" aria-label="操作确认">
          <h3>{{ pending.kind === "sync_statement" ? "确认采集账单" : "确认创建规则" }}</h3>
          <dl v-if="pending.kind === 'sync_statement'">
            <dt>平台</dt><dd>{{ pending.preview.source === "bank" ? "平安银行" : sources[pending.preview.source] }}</dd>
            <template v-if="pending.preview.account_display"><dt>账户</dt><dd>{{ pending.preview.account_display }}</dd></template>
            <dt>开始月份</dt><dd>{{ pending.preview.start_month }}</dd>
            <dt>结束月份</dt><dd>{{ pending.preview.end_month }}</dd>
          </dl>
          <dl v-else>
            <dt>来源</dt><dd>{{ sources[pending.preview.source] }}</dd>
            <dt>商户</dt><dd>{{ pending.preview.merchant }}</dd>
            <dt>分类</dt><dd>{{ categories[pending.preview.category] }}</dd>
          </dl>
          <template v-if="pending.kind === 'sync_statement'">
            <p>{{ pending.preview.verification }} 抓取范围以以上起止月份为准。</p>
            <p>{{ pending.preview.source === 'wechat' ? '微信自动采集一次仅支持一个月。' : '多月采集需要支持范围任务的 Windows 助手。' }}
              <RouterLink to="/import" @click="close(false)">也可导入已下载的账单文件</RouterLink>。
            </p>
          </template>
          <p v-else>{{ pending.preview.effect }}。</p>
          <p v-if="expired" role="status">确认卡已过期。请重新提问。</p>
          <div class="assistant-choice">
            <button type="button" class="assistant-primary" :disabled="busy || expired || !!uncertain" @click="decide('confirm')">
              {{ pending.kind === "sync_statement" ? "确认并打开同步" : "确认创建规则" }}
            </button>
            <button type="button" :disabled="busy || expired || !!uncertain" @click="decide('cancel')">取消</button>
            <button type="button" :disabled="busy || expired || !!uncertain" @click="decide('cancel', true)">修改参数</button>
          </div>
        </section>
      </div>
      <footer class="assistant-footer">
        <p v-if="busy || error || resetNotice" class="assistant-status" role="status">{{ busy ? "正在处理…不会重复发送" : error || resetNotice }}</p>
        <div v-if="hasPendingAction && !uncertain" class="assistant-blocker">
          <p class="assistant-status" role="status">有一项操作待确认。先确认或取消，就可以继续提问。</p>
          <div class="assistant-choice">
            <button type="button" :disabled="busy" @click="pendingCard?.scrollIntoView({ block: 'nearest' })">查看确认卡</button>
            <button type="button" :disabled="busy" @click="decide('cancel')">取消待确认操作</button>
          </div>
        </div>
        <div v-if="canRecoverHistory" class="assistant-choice">
          <button type="button" @click="restoreSaved(true)">恢复对话，不重发</button>
        </div>
        <div v-if="uncertain && !busy">
          <p v-if="uncertain.kind === 'confirm'" class="assistant-status">这次确认可能已提交。请先查原回执，归账不会重发。</p>
          <div class="assistant-choice">
            <button type="button" class="assistant-receipt" @click="recover">查询本次回执</button>
            <button v-if="nextReset === 'end_read'" type="button" @click="reset('end_read')">结束等待，清空对话</button>
            <template v-if="nextReset === 'ack_write'">
              <RouterLink :to="uncertain.syncWrite ? '/sync' : '/rules'" @click="close(false)">{{ uncertain.syncWrite ? '查看同步历史' : '核对分类规则' }}</RouterLink>
              <button type="button" @click="reset('ack_write')">我已核对，结束这段对话</button>
            </template>
          </div>
        </div>
        <label class="assistant-consent">
          <input type="checkbox" :checked="allowCloud" :disabled="busy || !!uncertain || cloudPaused || historyState !== 'ready'" aria-describedby="assistant-consent-detail" @change="changeConsent" />
          <span>允许 DeepSeek 辅助理解问题</span>
        </label>
        <small id="assistant-consent-detail" class="assistant-consent-detail">开启后，可发送本轮和少量先前已授权的通用问答。账单仅提供抽象任务类别，补充收付款方在归账本地处理。请勿输入密码、验证码或完整卡号。</small>
        <label v-if="allowCloud" class="assistant-consent assistant-consent-ledger">
          <input type="checkbox" v-model="allowLedgerAnalysis" :disabled="busy || !!uncertain || historyState !== 'ready'" aria-describedby="assistant-ledger-consent-detail" />
          <span>允许 DeepSeek 解读账本汇总</span>
        </label>
        <small v-if="allowCloud" id="assistant-ledger-consent-detail" class="assistant-consent-detail">
          默认关闭。开启后只发送符合条件的汇总金额、指标与统计笔数；不会发送商户、原始交易、账户、姓名或历史对话。
        </small>
        <small v-if="cloudPaused" class="assistant-consent-detail" role="status">DeepSeek 已关闭。若暂未清除旧授权上下文，请先发一条不使用 DeepSeek 的消息，或开启新对话后再启用。</small>
        <form @submit.prevent="ask()">
          <textarea ref="input" v-model="draft" rows="2" maxlength="500" :disabled="historyState !== 'ready'" aria-label="输入问题" :placeholder="inputHint" @keydown="onKeyDown"></textarea>
          <button class="assistant-primary" type="submit" aria-label="发送问题"
            :disabled="!draft.trim() || busy || !!uncertain || hasPendingAction || needsHistoryRefresh || historyState !== 'ready'"><Send :size="17"/></button>
        </form>
       </footer>
    </dialog>
  </Teleport>
</template>

<style scoped>
.assistant-launcher{position:fixed;right:calc(20px + env(safe-area-inset-right));bottom:calc(20px + env(safe-area-inset-bottom));z-index:44;background:#1f6349;color:#fff;border:1px solid #174f3a;border-radius:999px;display:flex;align-items:center;gap:8px;padding:11px 15px;box-shadow:0 8px 24px #173d2c33;font-weight:650;cursor:pointer}
.assistant-drawer{box-sizing:border-box;width:min(100%,470px);height:100dvh;max-width:none;max-height:none;margin:0 0 0 auto;inset:0 0 0 auto;border:0;padding:0;background:#f6faf7;color:#233b32;box-shadow:-16px 0 44px #162e2640}
.assistant-drawer[open]{display:grid;grid-template-rows:auto minmax(0,1fr) auto}
.assistant-drawer::backdrop{background:#18312845}
.assistant-head{display:flex;align-items:center;gap:8px;padding:18px 20px;border-bottom:1px solid #d8e5dc;background:#fff}
.assistant-head div{margin-right:auto}.assistant-head h2,.assistant-welcome h3,.assistant-card h3{font-size:17px;margin:0}
.assistant-head p{margin:5px 0 0;font-size:12px;color:#476356}.assistant-icon{display:grid;place-items:center;min-width:34px;height:34px;color:#32654c;background:#f4f9f5;border:1px solid #dbe6de;border-radius:9px}
.assistant-log{overflow:auto;min-height:0;padding:15px 18px}.assistant-welcome{padding:18px 5px}.assistant-welcome ul{list-style:none;padding:0;display:grid;gap:8px}
.assistant-welcome button,.assistant-choice button,.assistant-receipt{border:1px solid #ceded2;border-radius:9px;background:#fff;color:#294f3e;padding:7px 11px;text-align:left;font:inherit;font-size:13px}
.assistant-message{max-width:100%;background:#edf5ef;border:1px solid #e2ece5;border-radius:14px;padding:10px 13px;margin-bottom:11px;font-size:14px;line-height:1.55;overflow-wrap:anywhere}.assistant-message p{margin:0;white-space:pre-wrap}
.assistant-user{background:#e0efe6;border-color:#d0e5d8;margin-left:auto;width:fit-content;max-width:88%}
.assistant-badge,.assistant-degradation{display:block;font-size:12px;color:#3d6453;margin-bottom:3px}
.assistant-time{display:block;color:#536b60;font-size:11px;margin-bottom:3px}
.assistant-degradation{margin:6px 0 0;color:#755118}
.assistant-welcome p{font-size:13px;line-height:1.55;color:#52675c}
.assistant-sources{display:flex;gap:9px;flex-wrap:wrap;margin-top:8px}.assistant-sources a{color:#29644b;font-size:12px}
.assistant-card{border:1px solid #d2e4d8;background:#fff;border-radius:14px;padding:13px;margin:10px 0;font-size:13px}
.assistant-card dl{display:grid;grid-template-columns:55px 1fr;gap:5px 9px;margin:8px 0}.assistant-card dt{color:#53665d}.assistant-card dd{margin:0;overflow-wrap:anywhere}
.assistant-card p{color:#4a6156}.assistant-choice{display:flex;flex-wrap:wrap;gap:7px;margin:7px 0}
.assistant-primary,.assistant-choice .assistant-primary{color:#fff;background:#236449;border:1px solid #20583f;border-radius:9px;padding:8px 11px;display:inline-grid;place-items:center}
.assistant-footer{background:#fff;border-top:1px solid #d8e5dc;padding:10px 18px calc(13px + env(safe-area-inset-bottom))}
.assistant-footer form{display:flex;align-items:end;gap:7px}.assistant-footer textarea{min-width:0;flex:1;resize:vertical;max-height:140px;border:1px solid #c8dbce;border-radius:9px;padding:9px;font:inherit;color:inherit}
.assistant-blocker{background:#f6f2e7;border:1px solid #ded3af;border-radius:8px;padding:5px 8px;margin-bottom:7px}
.assistant-consent{display:flex;align-items:center;gap:6px;font-size:13px;font-weight:650;color:#285243}
.assistant-consent input{width:16px;height:16px;accent-color:#236449}
.assistant-consent-ledger{font-size:12px}
.assistant-ledger-analysis{background:#fbfcfd;border:1px solid #d5e0eb;border-radius:8px;padding:8px 10px;margin-top:10px}
.assistant-ledger-analysis h3{font-size:14px;color:#324e66;margin:0 0 3px}
.assistant-ledger-analysis small{display:block;color:#4c6171;margin-bottom:6px}
.assistant-consent-detail{display:block;line-height:1.4;font-size:12px;color:#52675c;margin:3px 0 8px}
.assistant-status{font-size:12px;color:#425e50;margin:2px 0 6px}.assistant-receipt{margin-bottom:7px}
button:not(:disabled){cursor:pointer}button:disabled{opacity:.55}button:focus-visible,textarea:focus-visible{outline:2px solid #297455;outline-offset:2px}
@media(max-width:520px){.assistant-launcher{right:12px;bottom:calc(12px + env(safe-area-inset-bottom))}.assistant-log{padding-inline:11px}.assistant-footer{padding-inline:11px}}
</style>
