import { ApiError, isDemo } from "./index";
import type { ApiErrorResponse } from "./index";

export type BankCode =
  | "pingan"
  | "ccb"
  | "cmb"
  | "icbc"
  | "boc"
  | "abc"
  | "bcm"
  | "other";

export type AccountType = "debit" | "credit";

export const bankLabels: Record<BankCode, string> = {
  pingan: "平安银行",
  ccb: "建设银行",
  cmb: "招商银行",
  icbc: "工商银行",
  boc: "中国银行",
  abc: "农业银行",
  bcm: "交通银行",
  other: "其他银行",
};

export const accountTypeLabels: Record<AccountType, string> = {
  debit: "储蓄卡",
  credit: "信用卡",
};

export interface AccountItem {
  id: string;
  version: number;
  bank_code: BankCode;
  bank_name: string;
  alias: string;
  card_last4: string | null;
  account_type: AccountType;
  enabled: boolean;
  created_at: string;
  updated_at: string;
}

export interface AccountList {
  items: AccountItem[];
}

export interface AccountCreateInput {
  bank_code: BankCode;
  bank_name?: string | null;
  alias: string;
  card_last4?: string | null;
  account_type?: AccountType;
}

export interface AccountPatchInput {
  expected_version: number;
  bank_code?: BankCode;
  bank_name?: string | null;
  alias?: string;
  card_last4?: string | null;
  account_type?: AccountType;
  enabled?: boolean;
}

async function accountRequest<T>(
  method: "GET" | "POST" | "PATCH" | "DELETE",
  path: string,
  options: {
    body?: unknown;
    csrfToken?: string;
    noContent?: boolean;
  } = {},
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
      // 保留默认错误结构
    }
    throw new ApiError(response.status, payload);
  }
  if (options.noContent || response.status === 204) {
    return undefined as T;
  }
  return (await response.json()) as T;
}

const demoAccounts: AccountItem[] = [
  {
    id: "demo-acc-pingan",
    version: 1,
    bank_code: "pingan",
    bank_name: "平安银行",
    alias: "平安工资储蓄卡",
    card_last4: "8848",
    account_type: "debit",
    enabled: true,
    created_at: new Date(Date.now() - 86400_000 * 10).toISOString(),
    updated_at: new Date(Date.now() - 86400_000 * 10).toISOString(),
  },
];

export async function listAccounts(includeDisabled = true): Promise<AccountList> {
  if (isDemo) {
    return {
      items: demoAccounts
        .filter((a) => includeDisabled || a.enabled)
        .map((a) => ({ ...a })),
    };
  }
  const qs = includeDisabled ? "" : "?include_disabled=false";
  return accountRequest<AccountList>("GET", `/api/accounts${qs}`);
}

export async function createAccount(
  input: AccountCreateInput,
  csrfToken: string,
): Promise<AccountItem> {
  if (isDemo) {
    const now = new Date().toISOString();
    const item: AccountItem = {
      id: `demo-acc-${Date.now()}`,
      version: 1,
      bank_code: input.bank_code,
      bank_name: input.bank_name?.trim() || bankLabels[input.bank_code],
      alias: input.alias.trim(),
      card_last4: input.card_last4 || null,
      account_type: input.account_type || "debit",
      enabled: true,
      created_at: now,
      updated_at: now,
    };
    demoAccounts.unshift(item);
    return { ...item };
  }
  return accountRequest<AccountItem>("POST", "/api/accounts", {
    body: input,
    csrfToken,
  });
}

export async function patchAccount(
  accountId: string,
  input: AccountPatchInput,
  csrfToken: string,
): Promise<AccountItem> {
  if (isDemo) {
    const row = demoAccounts.find((a) => a.id === accountId);
    if (!row) {
      throw new ApiError(404, {
        error: { code: "RESOURCE_NOT_FOUND", message: "银行账户不存在", details: {} },
      });
    }
    Object.assign(row, input, {
      version: row.version + 1,
      updated_at: new Date().toISOString(),
    });
    return { ...row };
  }
  return accountRequest<AccountItem>(
    "PATCH",
    `/api/accounts/${encodeURIComponent(accountId)}`,
    {
      body: input,
      csrfToken,
    },
  );
}

export async function deleteAccount(
  accountId: string,
  csrfToken: string,
): Promise<void> {
  if (isDemo) {
    const idx = demoAccounts.findIndex((a) => a.id === accountId);
    if (idx >= 0) demoAccounts.splice(idx, 1);
    return;
  }
  await accountRequest<void>(
    "DELETE",
    `/api/accounts/${encodeURIComponent(accountId)}`,
    {
      csrfToken,
      noContent: true,
    },
  );
}

export async function downloadGenericBankTemplate(): Promise<Blob> {
  if (isDemo) {
    const sample =
      "\ufeff交易日期,交易时间,收/支,交易金额,对方户名,摘要,交易流水号,账户余额,备注\n" +
      "2026-11-15,09:30:00,收入,12000.00,某某科技有限公司,代发工资,BK202611150001,25600.00,11月薪资\n" +
      "2026-11-16,12:18:45,支出,38.50,星巴克咖啡,快捷支付-消费,BK202611160002,25561.50,午餐咖啡\n";
    return new Blob([sample], { type: "text/csv;charset=utf-8" });
  }
  const response = await fetch("/api/accounts/template.csv", {
    method: "GET",
    credentials: "include",
  });
  if (!response.ok) {
    throw new ApiError(response.status, {
      error: { code: "HTTP_ERROR", message: "模板下载失败", details: {} },
    });
  }
  return await response.blob();
}

export function formatAccountLabel(account: AccountItem): string {
  const tail = account.card_last4 ? ` · 尾号 ${account.card_last4}` : "";
  return `${account.alias}（${account.bank_name}${tail}）`;
}
