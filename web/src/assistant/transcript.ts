/** Only display data can be reconstructed from durable history. */
import type { AssistantChart, AssistantReply } from "../api/client.generated";
import { ASSISTANT_REPLY_CODEPOINT_LIMIT, chartSpec, object, textWithin, uuid } from "./contracts";
import { checkedLedgerAnalysis } from "./ledgerAnalysis";
import type { LedgerAnalysis } from "./ledgerAnalysis";

export type TranscriptEntry = {
  id: string; role: "user" | "assistant"; text: string; created_at?: string;
  chart: AssistantChart | null; mode?: AssistantReply["mode"]; degradation?: string;
  sources: Array<{ id: string; label: string }>;
  ledgerAnalysis: LedgerAnalysis | null;
};

export function checkedTranscriptEntry(value: unknown): TranscriptEntry | null {
  if (!object(value) || (value.role !== "user" && value.role !== "assistant") || typeof value.id !== "string" ||
      !textWithin(value.text, ASSISTANT_REPLY_CODEPOINT_LIMIT) || !value.text.trim()) return null;
  const assistant = value.role === "assistant";
  // Input and output are separate entries; durable input IDs carry a role suffix to avoid collisions.
  const userBaseId = !assistant && value.id.endsWith("-u") ? value.id.slice(0, -2) : null;
  if (!uuid(value.id) && !uuid(userBaseId)) return null;
  const sourceList = assistant && Array.isArray(value.sources) ? value.sources : [];
  const sources = sourceList.flatMap(item => object(item) && textWithin(item.id, 60) && textWithin(item.label, 120) ? [{ id: item.id, label: item.label }] : []).slice(0, 3);
  const mode = assistant && (value.mode === "local" || value.mode === "cloud_public" || value.mode === "hybrid_public")
    ? value.mode : undefined;
  const degradation = assistant && object(value.degradation) && typeof value.degradation.code === "string"
    ? value.degradation.code.slice(0, 80) : undefined;
  const created_at = typeof value.created_at === "string" && Number.isFinite(Date.parse(value.created_at))
    ? value.created_at : undefined;
  return { id: value.id, role: value.role, text: value.text, created_at,
    chart: assistant && chartSpec(value.chart) ? value.chart : null, mode, degradation, sources,
    ledgerAnalysis: mode === "local" ? checkedLedgerAnalysis(value.ledger_analysis) : null };
}

export function transcriptTime(value: string) {
  return new Intl.DateTimeFormat("zh-CN", { year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", timeZone: "Asia/Shanghai" }).format(new Date(value));
}
