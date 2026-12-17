import { ApiError, isDemo } from "./index";
import type { ApiErrorResponse, Category, FlowType, Source } from "./index";

export type OfficialApiProvider = "alipay_openapi" | "plaid_sandbox" | "stripe_api";

export interface OfficialApiConnectionOut {
  provider: OfficialApiProvider;
  title: string;
  subtitle: string;
  source: Source;
  protocol: string;
  configured: boolean;
  uses_env_default: boolean;
  enabled: boolean;
  gateway_url: string;
  credential_summary: string;
  has_cursor: boolean;
  last_trace_id: string | null;
  last_synced_at: string | null;
  setup_url: string;
  setup_steps: string[];
}

export interface OfficialApiConnectionList {
  items: OfficialApiConnectionOut[];
  feasibility_note: string;
}

export interface OfficialApiConfigInput {
  enabled?: boolean;
  gateway_url?: string | null;
  app_id?: string | null;
  private_key?: string | null;
  client_id?: string | null;
  secret?: string | null;
  access_token?: string | null;
  clear_user_override?: boolean;
}

export interface OfficialApiTestResponse {
  provider: OfficialApiProvider;
  ok: boolean;
  gateway_url: string;
  trace_id: string | null;
  latency_ms: number;
  message: string;
}

export interface OfficialApiSyncRequest {
  target_month?: string | null;
  account_id?: string | null;
  limit?: number;
  reset_cursor?: boolean;
}

export interface OfficialApiSampleRecord {
  source_transaction_id: string | null;
  occurred_at: string;
  amount_fen: number;
  flow_type: FlowType;
  merchant: string;
  category: Category;
  duplicate_status: string;
}

export interface OfficialApiSyncResponse {
  provider: OfficialApiProvider;
  source: Source;
  gateway_url: string;
  trace_id: string | null;
  run_id: string;
  batch_id: string | null;
  status: string;
  fetched_count: number;
  imported_count: number;
  skipped_duplicate_count: number;
  needs_review_count: number;
  sample_records: OfficialApiSampleRecord[];
  message: string;
}

async function req<T>(
  method: "GET" | "PUT" | "POST",
  path: string,
  options: { body?: unknown; csrfToken?: string } = {},
): Promise<T> {
  const headers: Record<string, string> = {};
  if (options.body !== undefined) headers["Content-Type"] = "application/json";
  if (options.csrfToken) headers["X-CSRF-Token"] = options.csrfToken;

  const res = await fetch(`/api/sync/official-api${path}`, {
    method,
    credentials: "include",
    headers,
    body: options.body === undefined ? undefined : JSON.stringify(options.body),
  });
  const text = await res.text();
  let json: unknown = null;
  try {
    json = text ? JSON.parse(text) : null;
  } catch {
    json = null;
  }
  if (!res.ok) {
    const err = json as Partial<ApiErrorResponse> | null;
    if (err?.error?.code) {
      throw new ApiError(res.status, err as ApiErrorResponse);
    }
    throw new ApiError(res.status, {
      error: {
        code: "HTTP_ERROR",
        message: `请求失败（HTTP ${res.status}）`,
        details: {},
      },
    });
  }
  return json as T;
}

const demoConnections: OfficialApiConnectionOut[] = [
  {
    provider: "alipay_openapi",
    title: "支付宝开放平台（沙箱 / 应用账务 API）",
    subtitle: "调用官方 alipay.data.bill.accountlog.query（RSA2 签名），直接获取结构化 JSON 账务明细",
    source: "alipay",
    protocol: "RSA2 OpenAPI JSON",
    configured: true,
    uses_env_default: true,
    enabled: true,
    gateway_url: "https://openapi-sandbox.dl.alipaydev.com/gateway.do",
    credential_summary: "AppID 9021***0042 （环境变量预置）",
    has_cursor: false,
    last_trace_id: "213802f91734123456789",
    last_synced_at: new Date().toISOString(),
    setup_url: "https://open.alipay.com/develop/sandbox/app",
    setup_steps: [
      "登录支付宝开放平台 → 研发服务 → 沙箱应用（2 分钟免费开通）",
      "复制沙箱 AppID 与系统生成的 RSA2 应用私钥（PKCS8）",
      "填入下方表单并点击「测试连通」，即可直接拉取 JSON 账单明细",
    ],
  },
  {
    provider: "plaid_sandbox",
    title: "Plaid Open Banking（银行/信用卡 JSON API）",
    subtitle: "自动换取沙箱 access_token 并通过 /transactions/sync 增量拉取借记卡与信用卡 JSON 流水",
    source: "bank",
    protocol: "Plaid Open Banking JSON",
    configured: true,
    uses_env_default: true,
    enabled: true,
    gateway_url: "https://sandbox.plaid.com",
    credential_summary: "Client 673a***9f1b · 已绑卡 （环境变量预置）",
    has_cursor: true,
    last_trace_id: "plaid_req_demo_8821",
    last_synced_at: new Date().toISOString(),
    setup_url: "https://dashboard.plaid.com/signup",
    setup_steps: [
      "免费注册 Plaid Developer 账号，无需绑卡即可获得 Sandbox client_id 与 secret",
      "填入 client_id 与 sandbox secret 后点击「测试连通」或「一键拉取」",
      "系统自动调用 /sandbox/public_token/create 建卡并增量同步信用卡/储蓄卡流水",
    ],
  },
  {
    provider: "stripe_api",
    title: "Stripe Test Mode（REST 资金流水 API）",
    subtitle: "使用 Bearer sk_test_... 直连 /v1/balance_transactions，记录官方 Request-Id 凭证",
    source: "bank",
    protocol: "Stripe REST v1 JSON",
    configured: true,
    uses_env_default: true,
    enabled: true,
    gateway_url: "https://api.stripe.com",
    credential_summary: "Key sk_test***demo （环境变量预置）",
    has_cursor: false,
    last_trace_id: "req_demo_stripe_9901",
    last_synced_at: null,
    setup_url: "https://dashboard.stripe.com/register",
    setup_steps: [
      "登录 Stripe Dashboard → 开启右上角 Test mode（测试模式）",
      "进入 Developers → API keys 复制 Secret key（sk_test_...）",
      "填入下方密钥即可一键拉取测试模式收款、退款与手续费 JSON 流水",
    ],
  },
];

export async function listOfficialApiConnections(): Promise<OfficialApiConnectionList> {
  if (isDemo) {
    return {
      items: demoConnections.map((item) => ({ ...item })),
      feasibility_note:
        "微信支付个人账单未开放个人 OAuth/APIv3 拉取接口（仅商户号可按商户维度下载对账单），个人端通过 PC 微信 RPA 与邮箱/目录监听闭环；支付宝开放平台支持 RSA2 签名调用 alipay.data.bill.accountlog.query；银行卡通道采用 Plaid Open Banking 与 Stripe REST API 演示真实 JSON 直连。",
    };
  }
  return req<OfficialApiConnectionList>("GET", "/connections");
}

export async function saveOfficialApiConfig(
  provider: OfficialApiProvider,
  payload: OfficialApiConfigInput,
  csrfToken: string,
): Promise<OfficialApiConnectionOut> {
  if (isDemo) {
    const found = demoConnections.find((item) => item.provider === provider) ?? demoConnections[0];
    return { ...found, configured: true, uses_env_default: false };
  }
  return req<OfficialApiConnectionOut>("PUT", `/connections/${provider}`, {
    body: payload,
    csrfToken,
  });
}

export async function testOfficialApiConnection(
  provider: OfficialApiProvider,
  csrfToken: string,
): Promise<OfficialApiTestResponse> {
  if (isDemo) {
    const found = demoConnections.find((item) => item.provider === provider) ?? demoConnections[0];
    return {
      provider,
      ok: true,
      gateway_url: found.gateway_url,
      trace_id: found.last_trace_id || "demo_trace_ok",
      latency_ms: 142,
      message: `${found.title} 演示环境连通成功`,
    };
  }
  return req<OfficialApiTestResponse>("POST", `/connections/${provider}/test`, {
    csrfToken,
  });
}

export async function syncOfficialApiBills(
  provider: OfficialApiProvider,
  payload: OfficialApiSyncRequest,
  csrfToken: string,
): Promise<OfficialApiSyncResponse> {
  if (isDemo) {
    const found = demoConnections.find((item) => item.provider === provider) ?? demoConnections[0];
    return {
      provider,
      source: found.source,
      gateway_url: found.gateway_url,
      trace_id: found.last_trace_id || "demo_trace_sync",
      run_id: `demo-run-${provider}`,
      batch_id: `demo-batch-${provider}`,
      status: "completed",
      fetched_count: 3,
      imported_count: 3,
      skipped_duplicate_count: 0,
      needs_review_count: 0,
      sample_records: [
        {
          source_transaction_id: `${provider}_demo_1`,
          occurred_at: new Date().toISOString(),
          amount_fen: 3850,
          flow_type: "expense",
          merchant: "星巴克咖啡",
          category: "dining",
          duplicate_status: "unique",
        },
      ],
      message: "演示模式：官方 JSON API 直连拉取 3 笔并自动入账",
    };
  }
  return req<OfficialApiSyncResponse>("POST", `/connections/${provider}/sync`, {
    body: payload,
    csrfToken,
  });
}
