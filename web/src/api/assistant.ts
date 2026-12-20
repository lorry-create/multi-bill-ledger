import { ApiError } from "./index";
import type {
  ApiErrorResponse, AssistantConversation, AssistantDecisionInput, AssistantMessageInput, AssistantReply,
} from "./client.generated";
import { actionCard, checkedMessage, object, uuid } from "../assistant/contracts";
import { checkedTranscriptEntry } from "../assistant/transcript";
import type { TranscriptEntry } from "../assistant/transcript";
export type AssistantTransportReply = AssistantReply;

export class AssistantReplyFormatError extends Error {
  constructor(detail = "助手回执格式不正确。") { super(detail); }
}

const base = "/api/assistant/conversations";

async function call(method: "GET" | "POST" | "DELETE", path: string, signal: AbortSignal, token?: string, body?: unknown, allowEmpty = false) {
  const headers: Record<string, string> = {};
  if (token !== undefined) headers["X-CSRF-Token"] = token;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const response = await fetch(base + path, {
    method, headers, body: body === undefined ? undefined : JSON.stringify(body),
    cache: "no-store", credentials: "include", signal,
  });
  if (response.status === 204) return undefined;
  const data: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    if (object(data) && object(data.error) && typeof data.error.code === "string" && typeof data.error.message === "string")
      throw new ApiError(response.status, data as ApiErrorResponse);
    throw new Error("助手暂未返回结果。");
  }
  if (allowEmpty && data === null) return null;
  if (!object(data)) throw new AssistantReplyFormatError();
  return data;
}

function reply(data: unknown): AssistantTransportReply | null {
  if (!object(data) || !uuid(data.request_id)) throw new AssistantReplyFormatError();
  if (data.status === "processing") return null;
  const message = checkedMessage(data.message);
  if (!uuid(data.conversation_id) || !Number.isSafeInteger(data.revision) || !message ||
      (data.mode !== "local" && data.mode !== "hybrid_public" && data.mode !== "cloud_public")) throw new AssistantReplyFormatError();
  const degradation = object(data.degradation) && typeof data.degradation.code === "string" && typeof data.degradation.message === "string"
    ? { code: data.degradation.code, message: data.degradation.message.slice(0, 200) } : null;
  return { conversation_id: data.conversation_id, request_id: data.request_id, revision: data.revision as number,
    mode: data.mode, degradation, message };
}

function conversation(data: unknown): AssistantConversation {
  if (!object(data) || !uuid(data.conversation_id) || !Number.isSafeInteger(data.revision) ||
      (data.pending_action !== null && !actionCard(data.pending_action)) || typeof data.expires_at !== "string") {
    throw new Error("助手会话格式不正确。");
  }
  return data as AssistantConversation;
}

type AssistantHistory = {
  conversation: AssistantConversation | null; entries: TranscriptEntry[]; next_before: number | null;
};

function displayConversation(raw: unknown): AssistantConversation | null {
  if (raw === null || raw === undefined) return null;
  if (!object(raw)) throw new Error("历史对话格式不正确。");
  // Never restore an executable confirmation from a history/resume response.
  return conversation({ ...raw, pending_action: null });
}

export async function resumeAssistant(token: string, signal: AbortSignal): Promise<AssistantConversation | null> {
  const data = await call("POST", "/active/resume", signal, token, {}, true);
  return displayConversation(object(data) && Object.hasOwn(data, "conversation") ? data.conversation : data);
}

export async function assistantHistory(signal: AbortSignal, before: number | null = null): Promise<AssistantHistory> {
  const suffix = before === null ? "" : "&before=" + encodeURIComponent(String(before));
  const data = await call("GET", "/active/history?limit=50" + suffix, signal);
  if (!object(data) || !Array.isArray(data.entries) || data.entries.length > 100) {
    throw new Error("助手历史格式不正确。");
  }
  const entries = data.entries.map(checkedTranscriptEntry);
  if (entries.some(entry => entry === null) || new Set(entries.map(entry => entry?.id)).size !== entries.length) {
    throw new Error("助手历史条目不完整。");
  }
  const next = data.next_before;
  if (next !== null && !(typeof next === "number" && Number.isSafeInteger(next) && next > 0 && (before === null || next < before))) {
    throw new Error("助手历史分页格式不正确。");
  }
  const active = displayConversation(data.conversation);
  if (!active && entries.length) throw new Error("历史对话与条目不匹配。");
  return { conversation: active, entries: entries as TranscriptEntry[], next_before: next as number | null };
}

export async function openAssistant(token: string, signal: AbortSignal) {
  return conversation(await call("POST", "", signal, token, {}));
}

export async function assistantStatus(id: string, signal: AbortSignal) {
  return conversation(await call("GET", "/" + encodeURIComponent(id), signal));
}

export async function sendAssistant(id: string, body: AssistantMessageInput, token: string, signal: AbortSignal) {
  return reply(await call("POST", "/" + encodeURIComponent(id) + "/messages", signal, token, body));
}

export async function decideAssistant(id: string, action: string, body: AssistantDecisionInput, token: string, signal: AbortSignal) {
  return reply(await call("POST", "/" + encodeURIComponent(id) + "/actions/" + encodeURIComponent(action) + "/decision", signal, token, body));
}

export async function assistantReceipt(id: string, request: string, signal: AbortSignal) {
  return reply(await call("GET", "/" + encodeURIComponent(id) + "/requests/" + encodeURIComponent(request), signal));
}

export async function clearAssistantContext(id: string, token: string, signal: AbortSignal) {
  await call("POST", "/" + encodeURIComponent(id) + "/context/clear", signal, token, {});
}

export async function closeAssistant(id: string, token: string, signal: AbortSignal) {
  await call("DELETE", "/" + encodeURIComponent(id), signal, token);
}
