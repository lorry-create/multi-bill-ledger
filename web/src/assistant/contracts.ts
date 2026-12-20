import type { AssistantChart, AssistantClientAction, AssistantMessage } from "../api/client.generated";
export type AssistantPendingAction = NonNullable<AssistantMessage["pending_action"]>;
export const ASSISTANT_REPLY_CODEPOINT_LIMIT = 3600;

export function object(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export const uuid = (value: unknown): value is string =>
  typeof value === "string" && /^[\da-f]{8}-[\da-f]{4}-4[\da-f]{3}-[89ab][\da-f]{3}-[\da-f]{12}$/.test(value);
const month = (value: unknown): value is string => typeof value === "string" && /^[1-9]\d{3}-(0[1-9]|1[0-2])$/.test(value);
const source = (value: unknown) => value === "bank" || value === "wechat" || value === "alipay";
// The API counts Unicode code points (Python/Pydantic), not UTF-16 code units.
export function textWithin(value: unknown, maximum: number): value is string {
  if (typeof value !== "string" || !value.length || value.length > maximum * 2) return false;
  let length = 0;
  for (const _character of value) if (++length > maximum) return false;
  return true;
}
const text = textWithin;
const timestamp = (value: unknown): value is string => typeof value === "string" && Number.isFinite(Date.parse(value));
const categories = ["dining", "transport", "shopping", "salary", "housing", "entertainment", "health", "education", "other"];

export function chartSpec(value: unknown): value is AssistantChart {
  if (!object(value) || value.version !== 1 || value.unit !== "fen" || !text(value.title, 120)) return false;
  if (value.kind !== "bar" && value.kind !== "line" && value.kind !== "donut") return false;
  if (!["net_expense", "gross_expense", "refund", "income", "balance", "expense_amount"].includes(String(value.metric))) return false;
  if (!object(value.period) || !month(value.period.start_month) || !month(value.period.end_month) ||
      value.period.end_month < value.period.start_month || !Array.isArray(value.points)) return false;
  const points = value.points;
  if (!points.length || points.length > (value.kind === "line" ? 31 : 10)) return false;
  if (!points.every(p => object(p) && text(p.key, 64) && text(p.label, 120) && Number.isSafeInteger(p.value_fen))) return false;
  return new Set(points.map(p => p.key)).size === points.length && (value.kind !== "donut" ||
    (points.every(p => p.value_fen >= 0) && points.some(p => p.value_fen > 0)));
}

function keys(value: Record<string, unknown>, allowed: string[]) {
  return Object.keys(value).length === allowed.length && allowed.every(k => Object.hasOwn(value, k));
}

export function syncAction(value: unknown, now = Date.now(), allowExpired = false): value is AssistantClientAction {
  if (!object(value) || !keys(value, ["action_id", "kind", "route", "expires_at", "request_id", "params"]) ||
      value.kind !== "start_sync" || value.route !== "/auto-sync" || !uuid(value.action_id) ||
      !uuid(value.request_id) || !timestamp(value.expires_at) || (!allowExpired && Date.parse(value.expires_at) <= now)) return false;
  const p = value.params;
  if (!object(p) || !keys(p, ["source", "start_month", "end_month", "account_id", "require_review"]) ||
      !source(p.source) || p.require_review !== true || !month(p.start_month) || !month(p.end_month)) return false;
  const current = new Date(now).toLocaleDateString("sv-SE", { timeZone: "Asia/Shanghai" }).slice(0, 7);
  const index = (part: string) => Number(part.slice(0, 4)) * 12 + Number(part.slice(5));
  const length = index(p.end_month) - index(p.start_month);
  return length >= 0 && length <= (p.source === "wechat" ? 0 : 2) && p.end_month <= current &&
    (p.source === "bank" ? uuid(p.account_id) : p.account_id === null);
}

export function actionCard(value: unknown): value is AssistantPendingAction {
  if (!object(value) || !uuid(value.action_id) || !timestamp(value.expires_at) || !object(value.preview)) return false;
  const p = value.preview;
  if (!source(p.source)) return false;
  if (value.kind === "create_rule") return text(p.merchant, 120) && categories.includes(String(p.category)) && text(p.effect, 150);
  return value.kind === "sync_statement" && month(p.start_month) && month(p.end_month) &&
    p.start_month <= p.end_month && (p.account_display === null || text(p.account_display, 120)) &&
    text(p.verification, 200) && p.review_required === true;
}

export function checkedMessage(value: unknown): AssistantMessage | null {
  if (!object(value) || !uuid(value.id) || !text(value.text, ASSISTANT_REPLY_CODEPOINT_LIMIT) || !Array.isArray(value.sources) ||
      !["answer", "clarification", "confirmation", "notice"].includes(String(value.kind))) return null;
  if (value.pending_action !== null && (!actionCard(value.pending_action) || value.kind !== "confirmation")) return null;
  if (value.client_action !== null && (!syncAction(value.client_action, Date.now(), true) || value.pending_action !== null || value.kind !== "notice")) return null;
  const c = value.clarification;
  if (c !== null && (value.kind !== "clarification" || !object(c) || !uuid(c.question_id) || !Array.isArray(c.options) ||
      c.options.length > 12 || !c.options.every(item => object(item) && uuid(item.id) && text(item.label, 200)))) return null;
  const sources = value.sources.filter(s => object(s) && text(s.id, 60) && text(s.label, 120)).slice(0, 3);
  return { ...value, chart: chartSpec(value.chart) ? value.chart : null, sources } as AssistantMessage;
}
