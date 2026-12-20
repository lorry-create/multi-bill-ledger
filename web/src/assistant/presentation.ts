/** Browser boundary for the one-box assistant. Model use is opt-in and server-owned. */
import type { AssistantMessage, AssistantReply } from "../api/client.generated";

export type AssistantMode = AssistantReply["mode"];

export function assistantInputHint(sources: readonly { id: string }[] = []) {
  if (sources.some(source => source.id === "ledger_recipient_needed")) return "回复账本上的收款方名称";
  if (sources.some(source => source.id === "ledger_payer_needed")) return "回复账本上的付款方名称";
  return "查账单、问金额，或补充上一问的账期和对方";
}

export function userTextInput(text: string, allowCloud: boolean, allowLedgerAnalysis = false) {
  const allow_cloud = allowCloud === true;
  return { kind: "user_text" as const, text: text.trim(), allow_cloud,
    ...(allow_cloud && allowLedgerAnalysis === true ? { allow_ledger_analysis: true } : {}) };
}

export type AssistantReceiptKind = "typed" | "option" | "confirm" | "cancel";
// Only safe message/clarification receipts are automatically queried; decisions never replay.
export function receiptPollDelays(kind: AssistantReceiptKind): readonly number[] {
  return kind === "typed" || kind === "option" ? [400, 900, 1500] : [];
}

export type AssistantResetChoice = "reset" | "drop_pending" | "end_read" | "check_write" | "ack_write" | "busy";

export function resetChoice(busy: boolean, pending: boolean, receipt: AssistantReceiptKind | null, missing: boolean): AssistantResetChoice {
  if (busy) return "busy";
  if (receipt === "confirm") return missing ? "ack_write" : "check_write";
  if (receipt) return "end_read";
  return pending ? "drop_pending" : "reset";
}

// A cloud turn can spend 18s upstream, plus a conversation handshake and response processing.
export function assistantWaitMs(allowCloud: boolean) {
  return allowCloud ? 30000 : 12000;
}

const modelReasons: Record<string, string> = {
  MODEL_CONSENT_REQUIRED: "本轮未开启 DeepSeek，已使用归账内置说明。若要让它先判断问题，可勾选发送框上方的选项再发一次。",
  MODEL_DISABLED: "此部署没有开启 DeepSeek，请由管理员在后端启用。",
  MODEL_NOT_CONFIGURED: "归账后端尚未配置 DeepSeek。请在后端设置 API Key 和模型后重启，不要把 Key 发到聊天里。",
  MODEL_AUTH_FAILED: "DeepSeek 拒绝了应用凭据。请由管理员核对后端 API Key。",
  MODEL_AUTH_ERROR: "DeepSeek 拒绝了应用凭据。请由管理员核对后端 API Key。",
  MODEL_AUTH_INVALID: "DeepSeek 拒绝了应用凭据。请由管理员核对后端 API Key。",
  MODEL_TIMEOUT: "DeepSeek 响应超时，请稍后重试。",
  MODEL_RATE_LIMITED: "DeepSeek 请求暂受限，请稍后再试。",
  MODEL_UNAVAILABLE: "DeepSeek 暂时不可用，请稍后再试或检查归账后端的模型配置与网络。",
  MODEL_INVALID_RESPONSE: "未能核验 DeepSeek 的回复，请稍后再试。",
};

export function routedByDeepSeek(reply: AssistantReply, allowedCloud: boolean) {
  return allowedCloud && reply.mode === "local" && reply.degradation === null &&
    reply.message.sources.some(source => source.id === "deepseek_intent");
}

export function replyBadge(mode: AssistantMode, code?: string, routed = false) {
  if (mode === "cloud_public") return { label: "DeepSeek 通用回答", detail: "" };
  if (mode === "hybrid_public") return { label: "DeepSeek 辅助澄清 · 归账未执行操作", detail: "" };
  if (!code) return { label: routed ? "DeepSeek 判断意图 · 归账处理" : "归账服务处理", detail: "" };
  return {
    label: "归账处理 · 未采用 DeepSeek 结果",
    detail: Object.hasOwn(modelReasons, code) ? modelReasons[code]! : "未采用 DeepSeek 的结果，仍可继续使用归账功能。",
  };
}

export function replyShapeSafe(
  mode: AssistantMode, degradation: { code: string } | null, message: AssistantMessage, allowedCloud: boolean,
) {
  if (mode === "local") return true;
  if (!allowedCloud || degradation || message.pending_action || message.client_action || message.chart) return false;
  if (mode === "hybrid_public") return message.kind === "clarification";
  return (message.kind === "answer" || message.kind === "notice") && !message.clarification;
}
