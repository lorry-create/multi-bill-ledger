import { ApiError, isDemo } from "./index";
import type { ApiErrorResponse } from "./index";

export interface ReminderConfig {
  enabled: boolean;
  day_of_month: number;
  remind_wechat: boolean;
  remind_alipay: boolean;
  remind_bank_accounts: boolean;
  remind_reconciliation: boolean;
  dismissed_month: string | null;
}

export interface ReminderConfigPatch {
  enabled?: boolean;
  day_of_month?: number;
  remind_wechat?: boolean;
  remind_alipay?: boolean;
  remind_bank_accounts?: boolean;
  remind_reconciliation?: boolean;
  dismissed_month?: string;
}

export interface SourceCoverageItem {
  key: string;
  label: string;
  source: "wechat" | "alipay" | "bank";
  account_id: string | null;
  account_type: "debit" | "credit" | null;
  transaction_count: number;
  pending_batch_count: number;
  status: "complete" | "pending_batch" | "missing";
  action_route: string;
}

export interface ReminderActionItem {
  id: string;
  kind:
    | "missing_source"
    | "missing_account"
    | "pending_batch"
    | "pending_reconciliation"
    | "uncategorized_txns";
  severity: "info" | "warning";
  title: string;
  detail: string;
  action_label: string;
  action_route: string;
}

export interface MonthlyReminderResponse {
  target_month: string;
  reference_date: string;
  is_due: boolean;
  dismissed: boolean;
  all_complete: boolean;
  pending_reconciliation_count: number;
  uncategorized_count: number;
  config: ReminderConfig;
  coverage: SourceCoverageItem[];
  items: ReminderActionItem[];
}

async function req<T>(
  method: "GET" | "PUT",
  path: string,
  options: { body?: unknown; csrfToken?: string } = {},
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
      // ignore
    }
    throw new ApiError(response.status, payload);
  }
  return (await response.json()) as T;
}

const demoReminderConfig: ReminderConfig = {
  enabled: true,
  day_of_month: 5,
  remind_wechat: true,
  remind_alipay: true,
  remind_bank_accounts: true,
  remind_reconciliation: true,
  dismissed_month: null,
};

export function getMonthlyReminders(
  month?: string,
): Promise<MonthlyReminderResponse> {
  if (isDemo) {
    const targetMonth = month || new Date().toISOString().slice(0, 7);
    return Promise.resolve({
      target_month: targetMonth,
      reference_date: new Date().toISOString().slice(0, 10),
      is_due: false,
      dismissed: false,
      all_complete: true,
      pending_reconciliation_count: 0,
      uncategorized_count: 0,
      config: { ...demoReminderConfig },
      coverage: [],
      items: [],
    });
  }
  const path = month
    ? `/api/reminders/monthly?month=${encodeURIComponent(month)}`
    : "/api/reminders/monthly";
  return req<MonthlyReminderResponse>("GET", path);
}

export function updateReminderConfig(
  body: ReminderConfigPatch,
  csrfToken: string,
): Promise<ReminderConfig> {
  if (isDemo) {
    Object.assign(demoReminderConfig, body);
    return Promise.resolve({ ...demoReminderConfig });
  }
  return req<ReminderConfig>("PUT", "/api/reminders/config", {
    body,
    csrfToken,
  });
}
