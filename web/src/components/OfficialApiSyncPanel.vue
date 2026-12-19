<script setup lang="ts">
import { onMounted, reactive, ref } from "vue";
import {
  CheckCircle2,
  CloudDownload,
  ExternalLink,
  KeyRound,
  LoaderCircle,
  PlugZap,
  Settings2,
} from "@lucide/vue";
import { listAccounts } from "../api/accounts";
import type { AccountItem } from "../api/accounts";
import {
  listOfficialApiConnections,
  saveOfficialApiConfig,
  syncOfficialApiBills,
  testOfficialApiConnection,
} from "../api/officialApiSync";
import type {
  OfficialApiConnectionOut,
  OfficialApiProvider,
  OfficialApiSyncResponse,
} from "../api/officialApiSync";
import { categories, flows, yuan } from "../format";
import { notify } from "../motion";
import { errorText, withCsrfRetry } from "../session";
import PlatformLogo from "./PlatformLogo.vue";

const emit = defineEmits<{
  (e: "synced"): void;
}>();

const loading = ref(true);
const error = ref("");
const items = ref<OfficialApiConnectionOut[]>([]);
const feasibilityNote = ref("");
const accounts = ref<AccountItem[]>([]);

const expandedConfig = reactive<Record<string, boolean>>({});
const testingProvider = ref<string>("");
const syncing = reactive<Partial<Record<OfficialApiProvider, boolean>>>({});
const savingProvider = ref<string>("");
const selectedMonth = reactive<Record<string, string>>({});
const selectedAccountId = reactive<Record<string, string>>({});
const receipts = reactive<Record<string, OfficialApiSyncResponse | null>>({});
const testResults = reactive<Record<string, string>>({});

const forms = reactive<
  Record<
    OfficialApiProvider,
    {
      gateway_url: string;
      app_id: string;
      private_key: string;
      client_id: string;
      secret: string;
      access_token: string;
    }
  >
>({
  alipay_openapi: {
    gateway_url: "",
    app_id: "",
    private_key: "",
    client_id: "",
    secret: "",
    access_token: "",
  },
  plaid_sandbox: {
    gateway_url: "",
    app_id: "",
    private_key: "",
    client_id: "",
    secret: "",
    access_token: "",
  },
  stripe_api: {
    gateway_url: "",
    app_id: "",
    private_key: "",
    client_id: "",
    secret: "",
    access_token: "",
  },
});

async function loadConnections() {
  loading.value = true;
  try {
    const [res, acctRes] = await Promise.all([
      listOfficialApiConnections(),
      listAccounts().catch(() => ({ items: [] as AccountItem[] })),
    ]);
    items.value = res.items;
    feasibilityNote.value = res.feasibility_note;
    accounts.value = acctRes.items;
    for (const item of res.items) {
      if (!forms[item.provider].gateway_url) {
        forms[item.provider].gateway_url = item.gateway_url;
      }
    }
    error.value = "";
  } catch (e) {
    error.value = errorText(e);
  } finally {
    loading.value = false;
  }
}

onMounted(() => {
  void loadConnections();
});

function toggleConfig(provider: OfficialApiProvider) {
  expandedConfig[provider] = !expandedConfig[provider];
}

async function handleSave(provider: OfficialApiProvider) {
  savingProvider.value = provider;
  error.value = "";
  const f = forms[provider];
  try {
    const body =
      provider === "alipay_openapi"
        ? {
            gateway_url: f.gateway_url || undefined,
            app_id: f.app_id || undefined,
            private_key: f.private_key || undefined,
          }
        : provider === "plaid_sandbox"
          ? {
              gateway_url: f.gateway_url || undefined,
              client_id: f.client_id || undefined,
              secret: f.secret || undefined,
              access_token: f.access_token || undefined,
            }
          : {
              gateway_url: f.gateway_url || undefined,
              secret: f.secret || undefined,
            };
    await withCsrfRetry((token) => saveOfficialApiConfig(provider, body, token));
    notify("官方 API 凭证已加密保存");
    expandedConfig[provider] = false;
    await loadConnections();
  } catch (e) {
    error.value = errorText(e);
  } finally {
    savingProvider.value = "";
  }
}

async function handleTest(item: OfficialApiConnectionOut) {
  testingProvider.value = item.provider;
  error.value = "";
  try {
    const res = await withCsrfRetry((token) =>
      testOfficialApiConnection(item.provider, token),
    );
    testResults[item.provider] = `${res.message}（${res.latency_ms}ms${res.trace_id ? ` · Trace: ${res.trace_id}` : ""}）`;
    notify(res.message);
    await loadConnections();
  } catch (e) {
    error.value = errorText(e);
  } finally {
    testingProvider.value = "";
  }
}

async function handleSync(item: OfficialApiConnectionOut) {
  if (syncing[item.provider]) return;
  syncing[item.provider] = true;
  receipts[item.provider] = null;
  error.value = "";
  try {
    const res = await withCsrfRetry((token) =>
      syncOfficialApiBills(
        item.provider,
        {
          target_month: selectedMonth[item.provider] || null,
          account_id:
            item.source === "bank" ? selectedAccountId[item.provider] || null : null,
          limit: 50,
        },
        token,
      ),
    );
    receipts[item.provider] = res;
    notify(res.message);
    await loadConnections();
    emit("synced");
  } catch (e) {
    error.value = errorText(e);
  } finally {
    syncing[item.provider] = false;
  }
}
</script>

<template>
  <section v-reveal class="api-sync-section" aria-label="官方 JSON API 直连同步">
    <div class="api-section-head">
      <div>
        <div class="api-title-row">
          <h2>官方账单 JSON API 直连</h2>
          <span class="api-badge">非截图 / 非文件 · 真实开放接口</span>
        </div>
        <p class="api-subtitle">
          直接对接官方开放平台与 Open Banking REST/JSON 网关，拉取结构化交易流水并自动分类、去重与入账，公网部署无需本地桌面助手即可一键复现。
        </p>
      </div>
    </div>

    <div v-if="error" class="alert error" role="alert">{{ error }}</div>
    <div v-if="loading" class="empty-state">正在加载官方 API 连接器…</div>

    <div v-else class="api-card-grid">
      <article v-for="item in items" :key="item.provider" class="api-card">
        <div class="api-card-top">
          <div class="api-card-title">
            <PlatformLogo :source="item.source" :size="32" />
            <div>
              <strong>{{ item.title }}</strong>
              <small>{{ item.protocol }}</small>
            </div>
          </div>
          <span
            class="api-status-pill"
            :class="
              item.configured
                ? item.uses_env_default
                  ? 'preset'
                  : 'ready'
                : 'unconfigured'
            "
          >
            {{
              item.configured
                ? item.uses_env_default
                  ? "预置沙箱就绪"
                  : "已配置"
                : "待配置密钥"
            }}
          </span>
        </div>

        <p class="api-desc">{{ item.subtitle }}</p>

        <dl class="api-meta-list">
          <div>
            <dt>网关地址</dt>
            <dd class="mono">{{ item.gateway_url }}</dd>
          </div>
          <div>
            <dt>凭证状态</dt>
            <dd>{{ item.credential_summary }}</dd>
          </div>
          <div v-if="item.last_trace_id">
            <dt>官方 Trace / Request-ID</dt>
            <dd class="mono">{{ item.last_trace_id }}</dd>
          </div>
        </dl>

        <div class="api-controls">
          <input
            v-model="selectedMonth[item.provider]"
            type="month"
            class="api-month-input"
            aria-label="可选账期过滤"
            title="留空则拉取最近账期"
          />
          <select
            v-if="item.source === 'bank' && accounts.length"
            v-model="selectedAccountId[item.provider]"
            class="api-acct-select"
            aria-label="关联银行卡账户"
          >
            <option value="">不指定银行卡账户</option>
            <option v-for="acct in accounts" :key="acct.id" :value="acct.id">
              {{ acct.alias }} ({{ acct.bank_name }}{{ acct.card_last4 ? ` · ${acct.card_last4}` : "" }})
            </option>
          </select>
        </div>

        <div class="api-actions">
          <button
            type="button"
            class="primary-btn compact-btn"
            :disabled="!item.configured || syncing[item.provider]"
            :title="!item.configured ? '请先点击「配置凭证」或预置环境变量' : ''"
            @click="handleSync(item)"
          >
            <LoaderCircle
              v-if="syncing[item.provider]"
              :size="14"
              class="spinning"
            />
            <CloudDownload v-else :size="14" />
            <span>{{ syncing[item.provider] ? "拉取中…" : "一键拉取 JSON 账单" }}</span>
          </button>

          <button
            type="button"
            class="secondary-btn compact-btn"
            :disabled="!item.configured || testingProvider === item.provider"
            @click="handleTest(item)"
          >
            <LoaderCircle
              v-if="testingProvider === item.provider"
              :size="14"
              class="spinning"
            />
            <PlugZap v-else :size="14" />
            <span>测试连通</span>
          </button>

          <button
            type="button"
            class="secondary-btn compact-btn"
            @click="toggleConfig(item.provider)"
          >
            <Settings2 :size="14" />
            <span>{{ expandedConfig[item.provider] ? "收起配置" : "配置凭证" }}</span>
          </button>
        </div>

        <p v-if="testResults[item.provider]" class="api-test-ok">
          <CheckCircle2 :size="14" /> {{ testResults[item.provider] }}
        </p>

        <div v-if="receipts[item.provider]" class="api-receipt">
          <div class="api-receipt-head">
            <strong>本次官方 API 同步回执</strong>
            <span v-if="receipts[item.provider]?.trace_id" class="mono">
              ID: {{ receipts[item.provider]?.trace_id }}
            </span>
          </div>
          <p class="api-receipt-msg">{{ receipts[item.provider]?.message }}</p>
          <div v-if="receipts[item.provider]?.status === 'needs_review'" class="api-review" role="status">
            <RouterLink
              v-if="receipts[item.provider]?.batch_id"
              :to="`/import/${encodeURIComponent(receipts[item.provider]?.batch_id ?? '')}`"
              class="primary-btn compact-btn"
            >
              去核对 {{ receipts[item.provider]?.needs_review_count }} 笔
            </RouterLink>
            <span v-else>未返回批次编号，请刷新后查看「同步与导入历史」。</span>
          </div>
          <ul v-if="receipts[item.provider]?.sample_records.length" class="api-sample-list">
            <li
              v-for="(rec, idx) in receipts[item.provider]?.sample_records"
              :key="idx"
            >
              <span>{{ rec.merchant }}</span>
              <span class="muted">
                {{ flows[rec.flow_type] }} · {{ categories[rec.category] }}
              </span>
              <strong>¥{{ yuan(rec.amount_fen) }}</strong>
            </li>
          </ul>
        </div>

        <form
          v-if="expandedConfig[item.provider]"
          class="api-config-form"
          @submit.prevent="handleSave(item.provider)"
        >
          <ol class="api-setup-steps">
            <li v-for="(step, idx) in item.setup_steps" :key="idx">{{ step }}</li>
          </ol>
          <a
            :href="item.setup_url"
            target="_blank"
            rel="noopener noreferrer"
            class="api-setup-link"
          >
            前往官方控制台获取免费沙箱密钥 <ExternalLink :size="12" />
          </a>

          <label class="api-field">
            <span>网关地址</span>
            <input v-model="forms[item.provider].gateway_url" type="url" required />
          </label>

          <template v-if="item.provider === 'alipay_openapi'">
            <label class="api-field">
              <span>沙箱 AppID</span>
              <input
                v-model="forms.alipay_openapi.app_id"
                type="text"
                placeholder="例如：9021000140000000"
              />
            </label>
            <label class="api-field">
              <span>RSA2 应用私钥（PKCS8 PEM）</span>
              <textarea
                v-model="forms.alipay_openapi.private_key"
                rows="3"
                placeholder="-----BEGIN PRIVATE KEY----- ..."
              />
            </label>
          </template>

          <template v-else-if="item.provider === 'plaid_sandbox'">
            <label class="api-field">
              <span>Plaid client_id</span>
              <input
                v-model="forms.plaid_sandbox.client_id"
                type="text"
                placeholder="Plaid Dashboard client_id"
              />
            </label>
            <label class="api-field">
              <span>Plaid sandbox secret</span>
              <input
                v-model="forms.plaid_sandbox.secret"
                type="password"
                placeholder="Plaid sandbox secret"
              />
            </label>
            <label class="api-field">
              <span>可选 access_token（沙箱留空将自动换取）</span>
              <input
                v-model="forms.plaid_sandbox.access_token"
                type="password"
                placeholder="access-sandbox-..."
              />
            </label>
          </template>

          <template v-else>
            <label class="api-field">
              <span>Stripe Secret Key（Test mode）</span>
              <input
                v-model="forms.stripe_api.secret"
                type="password"
                placeholder="sk_test_..."
              />
            </label>
          </template>

          <div class="api-form-foot">
            <span class="muted">
              <KeyRound :size="12" /> 密钥经 AES-GCM 加密存储，绝不明文回传
            </span>
            <button
              type="submit"
              class="primary-btn compact-btn"
              :disabled="savingProvider === item.provider"
            >
              {{ savingProvider === item.provider ? "保存中…" : "保存加密凭证" }}
            </button>
          </div>
        </form>
      </article>
    </div>

    <details class="api-research-details">
      <summary>数据源官方接口可行性调研（赛题 B 接口优先级说明）</summary>
      <p class="api-research-note">{{ feasibilityNote }}</p>
      <div class="api-research-table-wrap">
        <table class="api-research-table">
          <thead>
            <tr>
              <th>数据源</th>
              <th>官方个人账单接口</th>
              <th>本系统采用方案</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <td>支付宝开放平台</td>
              <td>支持（沙箱/应用 RSA2 签名调用 alipay.data.bill.accountlog.query）</td>
              <td>官方 JSON API 直连 + Playwright 导出 + 邮箱/目录监听</td>
            </tr>
            <tr>
              <td>Plaid Open Banking</td>
              <td>支持（OAuth + /transactions/sync 增量 JSON，含信用卡与储蓄卡）</td>
              <td>官方 JSON API 直连（含信用卡跨源对账）</td>
            </tr>
            <tr>
              <td>Stripe REST API</td>
              <td>支持（Bearer sk_test_... 直连 /v1/balance_transactions）</td>
              <td>官方 JSON API 直连 + Request-Id 审计存证</td>
            </tr>
            <tr>
              <td>微信支付</td>
              <td>仅商户号 APIv3（个人微信账单无开放 OAuth/JSON API）</td>
              <td>PC 微信桌面 RPA（查看详情→保存）+ 邮箱/目录监听</td>
            </tr>
            <tr>
              <td>国内商业银行</td>
              <td>仅企业银企直联（个人网银未向个人应用开放 API）</td>
              <td>加密 PDF 账单内存解密解析 + 银行卡跨源去重引擎</td>
            </tr>
          </tbody>
        </table>
      </div>
    </details>
  </section>
</template>

<style scoped>
.api-sync-section {
  background: var(--surface, #fff);
  border: 1px solid var(--border, #e2e8f0);
  border-radius: 16px;
  padding: 20px;
  margin-top: 20px;
}

.api-section-head {
  margin-bottom: 16px;
}

.api-title-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}

.api-title-row h2 {
  margin: 0;
  font-size: 1.12rem;
}

.api-badge {
  font-size: 0.75rem;
  font-weight: 600;
  color: #1d4ed8;
  background: #eff6ff;
  border: 1px solid #bfdbfe;
  border-radius: 999px;
  padding: 2px 10px;
}

.api-subtitle {
  margin: 6px 0 0;
  color: var(--muted, #64748b);
  font-size: 0.88rem;
}

.api-card-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(290px, 1fr));
  gap: 14px;
}

.api-card {
  border: 1px solid var(--border, #e2e8f0);
  border-radius: 12px;
  padding: 16px;
  display: flex;
  flex-direction: column;
  gap: 10px;
  background: var(--bg-soft, #f8fafc);
}

.api-card-top {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 8px;
}

.api-card-title {
  display: flex;
  align-items: center;
  gap: 10px;
}

.api-card-title strong {
  display: block;
  font-size: 0.96rem;
}

.api-card-title small {
  color: var(--muted, #64748b);
  font-size: 0.76rem;
}

.api-status-pill {
  font-size: 0.74rem;
  font-weight: 600;
  padding: 2px 8px;
  border-radius: 999px;
  white-space: nowrap;
}

.api-status-pill.preset {
  background: #ecfdf5;
  color: #047857;
  border: 1px solid #a7f3d0;
}

.api-status-pill.ready {
  background: #eff6ff;
  color: #1d4ed8;
  border: 1px solid #bfdbfe;
}

.api-status-pill.unconfigured {
  background: #fffbeb;
  color: #b45309;
  border: 1px solid #fde68a;
}

.api-desc {
  margin: 0;
  font-size: 0.83rem;
  color: var(--muted, #475569);
  line-height: 1.45;
}

.api-meta-list {
  margin: 0;
  display: grid;
  gap: 4px;
  font-size: 0.78rem;
}

.api-meta-list > div {
  display: flex;
  justify-content: space-between;
  gap: 8px;
}

.api-meta-list dt {
  color: var(--muted, #64748b);
}

.api-meta-list dd {
  margin: 0;
  text-align: right;
  word-break: break-all;
}

.mono {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}

.api-controls {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.api-month-input,
.api-acct-select {
  font-size: 0.82rem;
  padding: 5px 8px;
  border-radius: 8px;
  border: 1px solid var(--border, #cbd5e1);
  background: #fff;
  max-width: 100%;
}

.api-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.api-test-ok {
  margin: 0;
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 0.8rem;
  color: #047857;
}

.api-receipt {
  background: #fff;
  border: 1px solid #bfdbfe;
  border-radius: 8px;
  padding: 10px;
  font-size: 0.8rem;
}

.api-receipt-head {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 4px;
}

.api-receipt-msg {
  margin: 0 0 6px;
  color: #1e293b;
}

.api-review {
  margin: 6px 0;
}

.api-sample-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  gap: 4px;
}

.api-sample-list li {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  border-top: 1px dashed #e2e8f0;
  padding-top: 4px;
}

.api-config-form {
  background: #fff;
  border: 1px solid var(--border, #e2e8f0);
  border-radius: 10px;
  padding: 12px;
  display: grid;
  gap: 10px;
}

.api-setup-steps {
  margin: 0;
  padding-left: 18px;
  font-size: 0.78rem;
  color: #475569;
  display: grid;
  gap: 3px;
}

.api-setup-link {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 0.78rem;
  color: #2563eb;
  text-decoration: none;
}

.api-field {
  display: grid;
  gap: 4px;
  font-size: 0.8rem;
}

.api-field input,
.api-field textarea {
  padding: 6px 8px;
  border: 1px solid var(--border, #cbd5e1);
  border-radius: 6px;
  font-size: 0.82rem;
  font-family: inherit;
}

.api-form-foot {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.api-research-details {
  margin-top: 14px;
  border-top: 1px solid var(--border, #e2e8f0);
  padding-top: 12px;
  font-size: 0.84rem;
}

.api-research-details summary {
  cursor: pointer;
  font-weight: 600;
  color: #334155;
}

.api-research-note {
  margin: 8px 0;
  color: #475569;
  line-height: 1.5;
}

.api-research-table-wrap {
  overflow-x: auto;
}

.api-research-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.8rem;
}

.api-research-table th,
.api-research-table td {
  border: 1px solid #e2e8f0;
  padding: 6px 8px;
  text-align: left;
}

.api-research-table th {
  background: #f8fafc;
}
</style>
