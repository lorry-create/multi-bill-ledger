import { ApiError, isDemo } from "./index";
import type { ApiErrorResponse } from "./index";

export type ReconciliationRelationType =
  | "r1_same_expense"
  | "r3_internal_transfer"
  | "r4_refund_dedupe";

export type ReconciliationStatus =
  | "pending"
  | "confirmed"
  | "dismissed"
  | "reverted";

export type ReconciliationMatchSource = "rule" | "deepseek" | "manual";

export interface ReconciliationTxnSummary {
  id: string;
  source: "wechat" | "alipay" | "bank";
  account_id: string | null;
  account_label: string | null;
  occurred_at: string;
  time_precision: "datetime" | "date";
  amount_fen: number;
  currency: string;
  flow_type: "expense" | "income" | "refund" | "transfer" | "repayment";
  merchant: string;
  description: string;
  category: string;
  month_index: string;
}

export interface ReconciliationItem {
  id: string;
  relation_type: ReconciliationRelationType;
  status: ReconciliationStatus;
  match_source: ReconciliationMatchSource;
  confidence: number;
  reason: string;
  rule_reason: string;
  ai_reason: string | null;
  signals: string[];
  version: number;
  month_index: string;
  affected_months: string[];
  excluded_txn_ids: string[];
  primary_txn: ReconciliationTxnSummary;
  secondary_txn: ReconciliationTxnSummary;
  created_at: string;
  updated_at: string;
  decided_at: string | null;
  ambiguity_group?: string | null;
}

export interface ReconciliationImpactAmount {
  before_fen: number;
  delta_fen: number;
  after_fen: number;
}

export interface ReconciliationImpact {
  link_id: string;
  month: string;
  relation_type: ReconciliationRelationType;
  version: number;
  net_expense: ReconciliationImpactAmount;
  income: ReconciliationImpactAmount;
  preview_token: string;
}

export interface ReconciliationCounts {
  pending: number;
  confirmed: number;
  dismissed: number;
  reverted: number;
}

export interface ReconciliationListResponse {
  items: ReconciliationItem[];
  counts: ReconciliationCounts;
  ai_enabled: boolean;
  ai_model: string | null;
}

export interface ReconciliationScanResponse {
  scanned_transactions: number;
  created_candidates: number;
  updated_candidates: number;
  ai_evaluated: number;
  ai_fallback_reason: string | null;
  items: ReconciliationItem[];
  counts: ReconciliationCounts;
}

export interface ReconciliationAuditItem {
  id: string;
  link_id: string;
  action: string;
  from_status: string | null;
  to_status: string;
  note: string | null;
  created_at: string;
}

export const relationLabels: Record<ReconciliationRelationType, string> = {
  r1_same_expense: "R1 同笔消费",
  r3_internal_transfer: "R3 内部转账/还款",
  r4_refund_dedupe: "R4 跨来源退款",
};

export const relationDescriptions: Record<ReconciliationRelationType, string> = {
  r1_same_expense: "保留支付平台消费及分类，银行卡扣款不重复计入月报与预算",
  r3_internal_transfer: "本人账户互转或信用卡还款，双方均排除在收支统计之外",
  r4_refund_dedupe: "保留平台退款按实际发生月冲减净支出，银行卡入账不重复计入",
};

export const matchSourceLabels: Record<ReconciliationMatchSource, string> = {
  deepseek: "DeepSeek AI 复核",
  rule: "规则引擎",
  manual: "手动关联",
};

export const auditActionLabels: Record<string, string> = {
  created: "发现候选",
  confirmed: "确认关联",
  dismissed: "标记保留独立",
  reverted: "撤销关联",
  manual_linked: "手动关联",
};

export function reconciliationBadgeText(status?: string | null): string {
  switch (status) {
    case "r1_primary":
      return "已对账·主记账";
    case "r1_excluded":
      return "已对账·不重复计入";
    case "r3_excluded":
      return "内部转账·不计收支";
    case "r4_primary":
      return "已对账·主退款";
    case "r4_excluded":
      return "已对账·重复退款排除";
    default:
      return "";
  }
}

async function req<T>(
  method: "GET" | "POST",
  path: string,
  options: { body?: unknown; csrfToken?: string; signal?: AbortSignal } = {},
): Promise<T> {
  const headers: Record<string, string> = {};
  if (options.csrfToken) headers["X-CSRF-Token"] = options.csrfToken;
  let body: string | undefined;
  if (options.body !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(options.body);
  }
  const response = await fetch(path, {
    method,
    headers,
    body,
    credentials: "include",
    signal: options.signal,
  });
  if (!response.ok) {
    let payload: ApiErrorResponse = {
      error: {
        code: "HTTP_ERROR",
        message: `请求失败（${response.status}）`,
        details: {},
      },
    };
    try {
      const parsed = (await response.json()) as Partial<ApiErrorResponse>;
      if (parsed && parsed.error) payload = parsed as ApiErrorResponse;
    } catch {
      // ignore non-JSON body
    }
    throw new ApiError(response.status, payload);
  }
  return (await response.json()) as T;
}

const demoCounts: ReconciliationCounts = {
  pending: 0,
  confirmed: 0,
  dismissed: 0,
  reverted: 0,
};

export function listReconciliations(params: {
  status?: ReconciliationStatus | "";
  month?: string;
  relation_type?: ReconciliationRelationType | "";
} = {}): Promise<ReconciliationListResponse> {
  if (isDemo) {
    return Promise.resolve({
      items: [],
      counts: { ...demoCounts },
      ai_enabled: false,
      ai_model: null,
    });
  }
  const search = new URLSearchParams();
  if (params.status) search.set("status", params.status);
  if (params.month) search.set("month", params.month);
  if (params.relation_type) search.set("relation_type", params.relation_type);
  const qs = search.toString();
  return req<ReconciliationListResponse>(
    "GET",
    qs ? `/api/reconciliations?${qs}` : "/api/reconciliations",
  );
}

export function scanReconciliations(
  body: { month?: string | null; use_ai?: boolean },
  csrfToken: string,
): Promise<ReconciliationScanResponse> {
  if (isDemo) {
    return Promise.resolve({
      scanned_transactions: 0,
      created_candidates: 0,
      updated_candidates: 0,
      ai_evaluated: 0,
      ai_fallback_reason: null,
      items: [],
      counts: { ...demoCounts },
    });
  }
  return req<ReconciliationScanResponse>("POST", "/api/reconciliations/scan", {
    body,
    csrfToken,
  });
}

export function getReconciliationImpact(
  linkId: string,
  params: { month: string; expected_version: number; relation_type: ReconciliationRelationType },
  signal: AbortSignal,
): Promise<ReconciliationImpact> {
  const query = new URLSearchParams({
    month: params.month,
    expected_version: String(params.expected_version),
    relation_type: params.relation_type,
  });
  return req<ReconciliationImpact>(
    "GET",
    `/api/reconciliations/${encodeURIComponent(linkId)}/impact?${query}`,
    { signal },
  );
}

export function decideReconciliation(
  linkId: string,
  body: {
    action: "confirm" | "dismiss" | "revert";
    relation_type?: ReconciliationRelationType;
    expected_version?: number;
    expected_preview?: { month: string; token: string };
    note?: string;
  },
  csrfToken: string,
): Promise<ReconciliationItem> {
  return req<ReconciliationItem>(
    "POST",
    `/api/reconciliations/${encodeURIComponent(linkId)}/decision`,
    { body, csrfToken },
  );
}

export interface ManualReconciliationInput {
  primary_txn_id: string;
  secondary_txn_id: string;
  relation_type: ReconciliationRelationType;
  note?: string;
  expected_versions?: { primary: number; secondary: number };
}

export function createManualReconciliation(
  body: ManualReconciliationInput,
  csrfToken: string,
): Promise<ReconciliationItem> {
  return req<ReconciliationItem>("POST", "/api/reconciliations/manual", {
    body,
    csrfToken,
  });
}

export function listReconciliationAudits(
  linkId: string,
): Promise<ReconciliationAuditItem[]> {
  return req<ReconciliationAuditItem[]>(
    "GET",
    `/api/reconciliations/${encodeURIComponent(linkId)}/audits`,
  );
}
