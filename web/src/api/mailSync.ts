import { ApiError } from "./index";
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

export function getMailSyncConfig(): Promise<MailSyncConfig> {
  return req<MailSyncConfig>("GET", "/api/sync/mail/config");
}

export function saveMailSyncConfig(
  body: MailSyncConfigInput,
  csrfToken: string,
): Promise<MailSyncConfig> {
  return req<MailSyncConfig>("PUT", "/api/sync/mail/config", { body, csrfToken });
}

export function fetchBillsFromMail(
  body: MailFetchRequest,
  csrfToken: string,
): Promise<MailFetchResponse> {
  return req<MailFetchResponse>("POST", "/api/sync/mail/fetch", {
    body,
    csrfToken,
  });
}
