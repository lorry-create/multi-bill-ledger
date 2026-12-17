import { ApiError, isDemo } from "./index";
import type { ApiErrorResponse } from "./index";

export type MailProvider = "qq" | "163" | "126" | "gmail" | "outlook" | "custom";

export interface MailProviderPreset {
  code: MailProvider;
  label: string;
  imap_host: string;
  imap_port: number;
  hint: string;
}

export interface MailSyncConfig {
  configured: boolean;
  provider: MailProvider;
  imap_host: string;
  imap_port: number;
  folder: string;
  enabled: boolean;
  email_masked: string;
  has_auth_code: boolean;
  last_checked_at: string | null;
  presets: MailProviderPreset[];
}

export interface MailSyncConfigInput {
  provider: MailProvider;
  imap_host?: string;
  imap_port?: number;
  folder?: string;
  enabled?: boolean;
  email_address: string;
  auth_code?: string;
  test_connection?: boolean;
}

export interface MailFetchRequest {
  lookback_days?: number;
  source_filter?: "all" | "wechat" | "alipay" | "bank";
  file_password?: string;
  account_id?: string;
  max_emails?: number;
}

export interface MailFetchedItem {
  email_subject: string;
  email_from: string;
  email_date: string;
  file_name: string;
  detected_source: "wechat" | "alipay" | "bank";
  status: "imported" | "needs_password" | "skipped" | "error";
  batch_id: string | null;
  message: string;
}

export interface MailFetchResponse {
  scanned_emails: number;
  matched_attachments: number;
  imported_count: number;
  skipped_count?: number;
  needs_password_count: number;
  items: MailFetchedItem[];
}

async function req<T>(
  method: "GET" | "PUT" | "POST",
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

const demoMailConfig: MailSyncConfig = {
  configured: false,
  provider: "qq",
  imap_host: "imap.qq.com",
  imap_port: 993,
  folder: "INBOX",
  enabled: true,
  email_masked: "",
  has_auth_code: false,
  last_checked_at: null,
  presets: [
    {
      code: "qq",
      label: "QQ 邮箱",
      imap_host: "imap.qq.com",
      imap_port: 993,
      hint: "在 QQ 邮箱网页版 → 设置 → 账户 → 开启 POP3/IMAP 获取 16 位授权码",
    },
    {
      code: "163",
      label: "网易 163 邮箱",
      imap_host: "imap.163.com",
      imap_port: 993,
      hint: "在 163 邮箱网页版 → 设置 → POP3/SMTP/IMAP → 开启 IMAP 并新增授权密码",
    },
  ],
};

export function getMailSyncConfig(): Promise<MailSyncConfig> {
  if (isDemo) return Promise.resolve({ ...demoMailConfig });
  return req<MailSyncConfig>("GET", "/api/sync/mail/config");
}

export function saveMailSyncConfig(
  body: MailSyncConfigInput,
  csrfToken: string,
): Promise<MailSyncConfig> {
  if (isDemo) {
    demoMailConfig.configured = true;
    demoMailConfig.provider = body.provider;
    demoMailConfig.imap_host = body.imap_host || "imap.qq.com";
    demoMailConfig.imap_port = body.imap_port || 993;
    demoMailConfig.folder = body.folder || "INBOX";
    demoMailConfig.email_masked = body.email_address;
    demoMailConfig.has_auth_code = Boolean(body.auth_code || demoMailConfig.has_auth_code);
    return Promise.resolve({ ...demoMailConfig });
  }
  return req<MailSyncConfig>("PUT", "/api/sync/mail/config", { body, csrfToken });
}

export function fetchBillsFromMail(
  body: MailFetchRequest,
  csrfToken: string,
): Promise<MailFetchResponse> {
  if (isDemo) {
    return Promise.resolve({
      scanned_emails: 0,
      matched_attachments: 0,
      imported_count: 0,
      skipped_count: 0,
      needs_password_count: 0,
      items: [],
    });
  }
  return req<MailFetchResponse>("POST", "/api/sync/mail/fetch", {
    body,
    csrfToken,
  });
}
