import { ApiError, isDemo } from "./index";
import type { ApiErrorResponse, Source } from "./index";

export type SyncConnectorStatus = "online" | "offline" | "waiting_login";
export type SyncTriggerType = "manual" | "schedule" | "realtime";
export type SyncRunStatus =
  | "queued"
  | "waiting_login"
  | "running"
  | "completed"
  | "needs_review"
  | "failed";

export interface SyncTokenItem {
  id: string;
  name: string;
  token_prefix: string;
  created_at: string;
  expires_at: string | null;
  last_seen_at: string | null;
  revoked_at: string | null;
  expired: boolean;
  online: boolean;
}

export interface SyncTokenCreated extends SyncTokenItem {
  plain_token: string;
}

export interface SyncTokenList {
  items: SyncTokenItem[];
}

export interface SyncConnectorItem {
  source: Source;
  enabled: boolean;
  auto_confirm: boolean;
  schedule_cron: string;
  agent_status: SyncConnectorStatus;
  last_synced_month: string | null;
  last_synced_at: string | null;
}

export interface SyncConnectorList {
  agent_online: boolean;
  agent_last_seen_at: string | null;
  items: SyncConnectorItem[];
}

export interface SyncConnectorPatch {
  enabled?: boolean;
  auto_confirm?: boolean;
  schedule_cron?: string;
}

export interface SyncRunCreateInput {
  source: Source;
  require_review?: boolean;
  target_month?: string | null;
  account_id?: string;
}

export interface SyncRunItem {
  id: string;
  source: Source;
  trigger_type: SyncTriggerType;
  browser_upload?: boolean;
  target_month: string | null;
  target_end_month?: string | null;
  monthly_request_id?: string | null;
  account_id?: string | null;
  status: SyncRunStatus;
  import_batch_id: string | null;
  fetched_count: number;
  imported_count: number;
  skipped_duplicate_count: number;
  needs_review_count: number;
  error_code: string | null;
  message: string | null;
  can_delete?: boolean;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

export interface SyncRunList {
  items: SyncRunItem[];
  deletable_failure_count: number;
}

export interface SyncMonthlyRunGroup {
  request_id: string;
  items: SyncRunItem[];
}

export function createMonthlySyncRuns(
  input: { request_id: string; source: "alipay" | "bank"; start_month: string; end_month: string; account_id?: string },
  csrfToken: string,
  signal?: AbortSignal,
): Promise<SyncMonthlyRunGroup> {
  return syncRequest("POST", "/api/sync/monthly-runs", { body: input, csrfToken, signal, timeoutMs: 15000 });
}

export function getMonthlySyncRuns(id: string, signal?: AbortSignal): Promise<SyncMonthlyRunGroup> {
  return syncRequest("GET", `/api/sync/monthly-runs/${encodeURIComponent(id)}`, { signal });
}

export interface LocalAgentStatus {
  available: boolean;
  desktop_ready?: boolean | null;
  browser_ready?: boolean | null;
  running: boolean;
  pid: number | null;
  token_prefix: string | null;
  started_at: string | null;
  missing_deps?: string[];
  log_tail: string[];
  message?: string | null;
}

type SyncMethod = "GET" | "POST" | "PATCH" | "DELETE";
interface SyncOptions {
  body?: unknown;
  csrfToken?: string;
  noContent?: boolean;
  signal?: AbortSignal;
  timeoutMs?: number;
}
const SYNC_READ_TIMEOUT = 8000;

async function syncRequest<T>(method: SyncMethod, path: string, options: SyncOptions = {}): Promise<T> {
  const { signal, timeoutMs = method === "GET" ? SYNC_READ_TIMEOUT : undefined } = options;
  if (!timeoutMs) return fetchSync<T>(method, path, options);
  signal?.throwIfAborted();
  const controller = new AbortController();
  const cancel = () => controller.abort(signal?.reason);
  const timeout = setTimeout(() => controller.abort(new DOMException("Sync request timed out", "TimeoutError")), timeoutMs);
  signal?.addEventListener("abort", cancel, { once: true });
  try {
    return await fetchSync<T>(method, path, { ...options, signal: controller.signal });
  } finally {
    signal?.removeEventListener("abort", cancel);
    clearTimeout(timeout);
  }
}

async function fetchSync<T>(method: SyncMethod, path: string, options: SyncOptions): Promise<T> {
  const headers: Record<string, string> = {};
  if (options.csrfToken) headers["X-CSRF-Token"] = options.csrfToken;
  let body: BodyInit | undefined;
  if (options.body instanceof FormData) {
    body = options.body;
  } else if (options.body !== undefined) {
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
      // 保留默认错误结构
    }
    throw new ApiError(response.status, payload);
  }
  if (options.noContent || response.status === 204) {
    return undefined as T;
  }
  return (await response.json()) as T;
}

// ---------------------------------------------------------------- Mock (演示模式)

const demoState: {
  tokens: SyncTokenItem[];
  connectors: SyncConnectorItem[];
  runs: SyncRunItem[];
} = {
  tokens: [
    {
      id: "demo-tok-1",
      name: "本地演示电脑",
      token_prefix: "mbl_sync_demo01",
      created_at: new Date(Date.now() - 86400_000 * 3).toISOString(),
      expires_at: null,
      last_seen_at: new Date().toISOString(),
      revoked_at: null,
      expired: false,
      online: true,
    },
  ],
  connectors: [
    {
      source: "alipay",
      enabled: true,
      auto_confirm: true,
      schedule_cron: "0 10 1 * *",
      agent_status: "online",
      last_synced_month: "2026-10",
      last_synced_at: new Date(Date.now() - 3600_000 * 5).toISOString(),
    },
    {
      source: "wechat",
      enabled: true,
      auto_confirm: true,
      schedule_cron: "*/5 * * * *",
      agent_status: "online",
      last_synced_month: "2026-11",
      last_synced_at: new Date(Date.now() - 600_000).toISOString(),
    },
  ],
  runs: [
    {
      id: "demo-run-1",
      source: "alipay",
      trigger_type: "schedule",
      target_month: "2026-10",
      status: "completed",
      import_batch_id: null,
      fetched_count: 24,
      imported_count: 22,
      skipped_duplicate_count: 2,
      needs_review_count: 0,
      error_code: null,
      message: "自动入账完成：新增 22 笔，跳过重复 2 笔",
      created_at: new Date(Date.now() - 3600_000 * 5).toISOString(),
      started_at: new Date(Date.now() - 3600_000 * 5).toISOString(),
      finished_at: new Date(Date.now() - 3600_000 * 5 + 12_000).toISOString(),
    },
  ],
};

// ---------------------------------------------------------------- Public API

export async function ingestBrowserBill(
  source: "wechat" | "alipay" | "bank",
  file: File,
  csrfToken: string,
  signal: AbortSignal,
  options?: { filePassword?: string; accountId?: string },
): Promise<{ run_id: string; batch_id: string; batch_status: string; run_status: SyncRunStatus; poll_url: string }> {
  const body = new FormData();
  body.set("source", source);
  body.set("file", file);
  if (options?.filePassword) body.set("file_password", options.filePassword);
  if (options?.accountId) body.set("account_id", options.accountId);
  return syncRequest("POST", "/api/sync/browser/ingest-file", { body, csrfToken, signal });
}

export async function listSyncTokens(): Promise<SyncTokenList> {
  if (isDemo) return { items: [...demoState.tokens] };
  return syncRequest<SyncTokenList>("GET", "/api/sync/tokens");
}

export async function createSyncToken(
  name: string,
  csrfToken: string,
  expiresInDays: number | null = null,
): Promise<SyncTokenCreated> {
  if (isDemo) {
    const plain = `mbl_sync_demo_${Math.random().toString(36).slice(2, 18)}`;
    const expiresAt =
      expiresInDays !== null
        ? new Date(Date.now() + expiresInDays * 86400_000).toISOString()
        : null;
    const item: SyncTokenCreated = {
      id: `demo-tok-${Date.now()}`,
      name: name.trim(),
      token_prefix: plain.slice(0, 16),
      plain_token: plain,
      created_at: new Date().toISOString(),
      expires_at: expiresAt,
      last_seen_at: null,
      revoked_at: null,
      expired: false,
      online: false,
    };
    demoState.tokens.unshift({ ...item });
    return item;
  }
  const body: { name: string; expires_in_days?: number } = { name };
  if (expiresInDays !== null) body.expires_in_days = expiresInDays;
  return syncRequest<SyncTokenCreated>("POST", "/api/sync/tokens", {
    body,
    csrfToken,
  });
}

export async function revokeSyncToken(
  tokenId: string,
  csrfToken: string,
): Promise<void> {
  if (isDemo) {
    const target = demoState.tokens.find((t) => t.id === tokenId);
    if (target) {
      target.revoked_at = new Date().toISOString();
      target.online = false;
    }
    return;
  }
  await syncRequest<void>("DELETE", `/api/sync/tokens/${encodeURIComponent(tokenId)}`, {
    csrfToken,
    noContent: true,
  });
}

export async function listSyncConnectors(signal?: AbortSignal): Promise<SyncConnectorList> {
  if (isDemo) {
    return {
      agent_online: true,
      agent_last_seen_at: new Date().toISOString(),
      items: demoState.connectors.map((c) => ({ ...c })),
    };
  }
  return syncRequest<SyncConnectorList>("GET", "/api/sync/connectors", { signal });
}

export async function patchSyncConnector(
  source: Source,
  patch: SyncConnectorPatch,
  csrfToken: string,
): Promise<SyncConnectorItem> {
  if (isDemo) {
    const row = demoState.connectors.find((c) => c.source === source);
    if (row) Object.assign(row, patch);
    return { ...(row ?? demoState.connectors[0]) };
  }
  return syncRequest<SyncConnectorItem>("PATCH", `/api/sync/connectors/${source}`, {
    body: patch,
    csrfToken,
  });
}

export async function createSyncRun(
  input: SyncRunCreateInput,
  csrfToken: string,
  signal?: AbortSignal,
): Promise<SyncRunItem> {
  if (isDemo) {
    const run: SyncRunItem = {
      id: `demo-run-${Date.now()}`,
      source: input.source,
      trigger_type: "manual",
      target_month: input.target_month ?? null,
      status: "queued",
      import_batch_id: null,
      fetched_count: 0,
      imported_count: 0,
      skipped_duplicate_count: 0,
      needs_review_count: 0,
      error_code: null,
      message: "已派发给本地桌面助手，等待执行",
      created_at: new Date().toISOString(),
      started_at: null,
      finished_at: null,
    };
    demoState.runs.unshift(run);
    return run;
  }
  return syncRequest<SyncRunItem>("POST", "/api/sync/runs", {
    body: input,
    csrfToken,
    signal,
    timeoutMs: 15000,
  });
}

export async function getSyncRun(id: string, signal?: AbortSignal): Promise<SyncRunItem> {
  return syncRequest<SyncRunItem>("GET", `/api/sync/runs/${encodeURIComponent(id)}`, { signal });
}

export async function listSyncRuns(
  query: { source?: Source; status?: SyncRunStatus; limit?: number } = {},
  signal?: AbortSignal,
): Promise<SyncRunList> {
  if (isDemo) {
    const items = demoState.runs.filter(
      (r) =>
        (!query.source || r.source === query.source) &&
        (!query.status || r.status === query.status),
    );
    return { items: items.slice(0, query.limit ?? 30), deletable_failure_count: 0 };
  }
  const params = new URLSearchParams();
  if (query.source) params.set("source", query.source);
  if (query.status) params.set("status", query.status);
  if (query.limit) params.set("limit", String(query.limit));
  const qs = params.toString();
  return syncRequest<SyncRunList>("GET", `/api/sync/runs${qs ? `?${qs}` : ""}`, { signal });
}

export function deleteSyncHistoryRun(id: string, csrfToken: string): Promise<void> {
  return syncRequest("DELETE", `/api/sync/runs/${encodeURIComponent(id)}`, { csrfToken });
}

export function clearFailedSyncHistory(source: Source | "", csrfToken: string): Promise<{ deleted_count: number }> {
  const query = source ? `?${new URLSearchParams({ source })}` : "";
  return syncRequest("DELETE", `/api/sync/runs/failed${query}`, { csrfToken });
}

export async function getLocalAgentStatus(signal?: AbortSignal): Promise<LocalAgentStatus> {
  if (isDemo) {
    return {
      available: false,
      running: false,
      pid: null,
      token_prefix: null,
      started_at: null,
      missing_deps: [],
      log_tail: [],
    };
  }
  return syncRequest<LocalAgentStatus>("GET", "/api/sync/local-agent/status", { signal });
}

export async function installLocalAgentDeps(
  csrfToken: string,
  signal?: AbortSignal,
): Promise<LocalAgentStatus> {
  if (isDemo) {
    return getLocalAgentStatus();
  }
  return syncRequest<LocalAgentStatus>("POST", "/api/sync/local-agent/install-deps", {
    csrfToken,
    signal,
    timeoutMs: 310000,
  });
}

export async function bindAndStartLocalAgent(
  body: {
    plain_token?: string;
    auto_create_token?: boolean;
    token_name?: string;
  },
  csrfToken: string,
  signal?: AbortSignal,
): Promise<LocalAgentStatus> {
  return syncRequest<LocalAgentStatus>("POST", "/api/sync/local-agent/bind", {
    body,
    csrfToken,
    signal,
    timeoutMs: 30000,
  });
}

export async function stopLocalAgent(
  csrfToken: string,
): Promise<LocalAgentStatus> {
  return syncRequest<LocalAgentStatus>("POST", "/api/sync/local-agent/stop", {
    csrfToken,
  });
}
