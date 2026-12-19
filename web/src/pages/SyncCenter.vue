<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from "vue";
import {
  AlertTriangle,
  ArrowUpRight,
  Check,
  CheckCircle2,
  Clock,
  Copy,
  KeyRound,
  LoaderCircle,
  Play,
  RefreshCw,
  RotateCcw,
  ShieldCheck,
  Trash2,
  Wifi,
  WifiOff,
  X,
} from "@lucide/vue";
import type { Source } from "../api";
import {
  bindAndStartLocalAgent,
  clearFailedSyncHistory,
  createMonthlySyncRuns,
  createSyncRun,
  createSyncToken,
  deleteSyncHistoryRun,
  getLocalAgentStatus,
  installLocalAgentDeps,
  listSyncConnectors,
  listSyncRuns,
  listSyncTokens,
  patchSyncConnector,
  revokeSyncToken,
  stopLocalAgent,
} from "../api/sync";
import type {
  LocalAgentStatus,
  SyncConnectorItem,
  SyncRunItem,
  SyncRunStatus,
  SyncTokenCreated,
  SyncTokenItem,
} from "../api/sync";
import PlatformLogo from "../components/PlatformLogo.vue";
import MonthlyReminderBanner from "../components/MonthlyReminderBanner.vue";
import MailSyncPanel from "../components/MailSyncPanel.vue";
import BrowserWatchPanel from "../components/BrowserWatchPanel.vue";
import DesktopSyncPanel from "../components/DesktopSyncPanel.vue";
import { sources } from "../format";
import { notify } from "../motion";
import { auth, errorText, withCsrfRetry } from "../session";
import { syncErrorHint, syncRunPeriod, syncRunText } from "../utils/syncRunText";

function defaultPreviousMonth(): string {
  const now = new Date();
  const y = now.getMonth() === 0 ? now.getFullYear() - 1 : now.getFullYear();
  const m = now.getMonth() === 0 ? 12 : now.getMonth();
  return `${y}-${String(m).padStart(2, "0")}`;
}

function currentMonthStr(): string {
  const now = new Date();
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}`;
}

function formatDateTime(iso: string | null): string {
  if (!iso) return "暂无记录";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

const statusMeta: Record<SyncRunStatus, { label: string; tone: string }> = {
  queued: { label: "等待助手认领", tone: "info" },
  waiting_login: { label: "等待本人操作", tone: "warn" },
  running: { label: "取件上传中", tone: "info" },
  needs_review: { label: "待核对", tone: "warn" },
  completed: { label: "已入账", tone: "ok" },
  failed: { label: "失败", tone: "err" },
};

const triggerLabels = {
  manual: "手动触发",
  schedule: "定期任务",
  realtime: "实时采集",
} as const;

const connectorStatusLabels = {
  online: "已连接",
  waiting_login: "等待登录",
  offline: "离线",
} as const;

const loading = ref(true);
const refreshing = ref(false);
const historyError = ref("");
const historyDeleteError = ref("");
const deletingHistory = ref(false);
const deletableFailureCount = ref(0);
const advanced = ref(false);
const desktopBusy = ref(false);
const fallback = ref(false);
function toggleFallback(event: Event) {
  fallback.value = (event.currentTarget as HTMLDetailsElement).open;
}
let historyVersion = 0;
let historyRequest: AbortController | undefined;
let advancedVersion = 0;
let mounted = true;
const error = ref("");
const agentOnline = ref(false);
const agentLastSeenAt = ref<string | null>(null);
const connectors = ref<SyncConnectorItem[]>([]);
const runs = ref<SyncRunItem[]>([]);
const tokens = ref<SyncTokenItem[]>([]);

const targetMonths = reactive<Record<string, string>>({
  alipay: defaultPreviousMonth(),
  wechat: currentMonthStr(),
});

const filterSource = ref<"" | Source>("");
const filterStatus = ref<"" | SyncRunStatus>("");

const triggering = ref<string>("");
const savingConnector = ref<string>("");

// 设备令牌弹窗与本机网页一键启动状态
const showTokenModal = ref(false);
const tokenName = ref("我的 Windows 电脑");
const tokenExpiryDays = ref<string>("90");
const creatingToken = ref(false);
const tokenError = ref("");
const revokingId = ref("");
const newlyCreatedToken = ref<SyncTokenCreated | null>(null);
const copiedKey = ref("");
const localAgent = ref<LocalAgentStatus | null>(null);
const pasteToken = ref("");
const bindingLocalAgent = ref(false);
const installingDeps = ref(false);
const stoppingLocalAgent = ref(false);

let pollTimer: number | undefined;

const hasActiveRun = computed(() =>
  runs.value.some((r) =>
    r.status === "queued" || r.status === "waiting_login" || r.status === "running",
  ),
);

const activeTokens = computed(() =>
  tokens.value.filter((t) => !t.revoked_at && !t.expired),
);

const bindCommand = computed(() => {
  if (!newlyCreatedToken.value) return "";
  const origin =
    window.location.origin.includes("5173") || window.location.origin.includes("5174")
      ? "http://127.0.0.1:8000"
      : window.location.origin;
  return `cd agent && pip install -e . && python -m bill_sync_agent.main --bind-token ${newlyCreatedToken.value.plain_token} --backend-url ${origin} --daemon`;
});

function schedulePolling() {
  if (pollTimer !== undefined) {
    window.clearTimeout(pollTimer);
    pollTimer = undefined;
  }
  const interval = hasActiveRun.value ? 3000 : 15000;
  pollTimer = window.setTimeout(() => {
    void loadAll(true);
  }, interval);
}

async function loadHistory(silent = false) {
  if (!mounted || !auth.session) return;
  const request = ++historyVersion;
  historyRequest?.abort();
  const reader = new AbortController();
  historyRequest = reader;
  if (!silent) refreshing.value = true;
  try {
    const result = await listSyncRuns({
      source: filterSource.value || undefined,
      status: filterStatus.value || undefined,
      limit: 40,
    }, reader.signal);
    if (!mounted || request !== historyVersion) return;
    runs.value = result.items;
    deletableFailureCount.value = result.deletable_failure_count ?? 0;
    historyError.value = "";
  } catch (cause) {
    if (mounted && request === historyVersion)
      historyError.value = cause instanceof DOMException && cause.name === "TimeoutError"
        ? "读取同步历史超时，页面会继续查询。"
        : errorText(cause);
  } finally {
    if (mounted && request === historyVersion) {
      historyRequest = undefined;
      loading.value = false;
      refreshing.value = false;
      schedulePolling();
    }
  }
}

async function deleteFailedHistory(run?: SyncRunItem) {
  const userId = auth.session?.user.id;
  const source = filterSource.value;
  const count = deletableFailureCount.value;
  if (!userId || deletingHistory.value || refreshing.value || (run ? !run.can_delete : !count)) return;
  const scope = source ? sources[source] : "全部平台";
  if (!window.confirm(run
    ? `删除这条${sources[run.source]}失败记录？它将从同步与导入历史中移除。`
    : `清理${scope}的 ${count} 条失败记录？范围包含当前列表未显示的失败记录。`
  )) return;

  deletingHistory.value = true;
  historyDeleteError.value = "";
  try {
    const deleted = await withCsrfRetry(async (token) => {
      if (auth.session?.user.id !== userId) throw new Error("登录账号已切换。");
      if (!run) return (await clearFailedSyncHistory(source, token)).deleted_count;
      await deleteSyncHistoryRun(run.id, token);
      return 1;
    });
    if (!mounted || auth.session?.user.id !== userId) return;
    if (run) runs.value = runs.value.filter((item) => item.id !== run.id);
    else if (deleted) runs.value = runs.value.filter((item) => !item.can_delete || (source && item.source !== source));
    if (source === filterSource.value) deletableFailureCount.value = Math.max(0, deletableFailureCount.value - deleted);
    notify(deleted ? `已清理 ${deleted} 条失败记录` : "没有可清理的失败记录");
    await loadHistory(true);
  } catch (cause) {
    if (!mounted || auth.session?.user.id !== userId) return;
    historyDeleteError.value = errorText(cause);
    await loadHistory(true);
  } finally {
    if (auth.session?.user.id === userId) deletingHistory.value = false;
  }
}

async function loadAdvanced(silent = false) {
  if (!mounted || !advanced.value || !auth.session) return;
  const request = ++advancedVersion;
  try {
    const [conn, tok, agent] = await Promise.all([
      listSyncConnectors(),
      listSyncTokens(),
      getLocalAgentStatus().catch(() => null),
    ]);
    if (!mounted || request !== advancedVersion) return;
    agentOnline.value = conn.agent_online;
    agentLastSeenAt.value = conn.agent_last_seen_at;
    connectors.value = conn.items;
    tokens.value = tok.items;
    localAgent.value = agent;
    if (!silent) error.value = "";
  } catch (cause) {
    if (!mounted || request !== advancedVersion) return;
    agentOnline.value = false;
    if (!silent) error.value = errorText(cause);
  }
}

async function loadAll(silent = false) {
  await Promise.all([loadHistory(silent), loadAdvanced(silent)]);
}

function toggleAdvanced(event: Event) {
  advanced.value = (event.currentTarget as HTMLDetailsElement).open;
  if (advanced.value) void loadAdvanced();
  else {
    advancedVersion++;
    newlyCreatedToken.value = null;
    pasteToken.value = "";
    error.value = "";
  }
}

watch(() => auth.session?.user.id, () => {
  historyVersion++;
  historyRequest?.abort();
  historyRequest = undefined;
  advancedVersion++;
  window.clearTimeout(pollTimer);
  runs.value = [];
  deletableFailureCount.value = 0;
  deletingHistory.value = false;
  historyDeleteError.value = "";
  connectors.value = [];
  tokens.value = [];
  agentOnline.value = false;
  agentLastSeenAt.value = null;
  localAgent.value = null;
  showTokenModal.value = false;
  newlyCreatedToken.value = null;
  pasteToken.value = "";
  error.value = tokenError.value = historyError.value = "";
  if (auth.session) void loadAll();
}, { flush: "sync" });

onMounted(() => {
  void loadHistory();
});

onBeforeUnmount(() => {
  mounted = false;
  historyRequest?.abort();
  window.clearTimeout(pollTimer);
});

async function triggerSync(source: Source, monthOverride?: string | null, endOverride?: string | null) {
  if (desktopBusy.value || triggering.value) return;
  triggering.value = source;
  error.value = "";
  try {
    const chosenMonth =
      monthOverride !== undefined ? monthOverride : targetMonths[source] || null;
    if (source === "wechat" && !chosenMonth) {
      error.value = "请先选择微信账单账期。";
      return;
    }
    if (source === "alipay" && chosenMonth && endOverride) {
      const requestId = crypto.randomUUID();
      await withCsrfRetry((token) => createMonthlySyncRuns({
        source, request_id: requestId, start_month: chosenMonth, end_month: endOverride,
      }, token));
    } else {
      await withCsrfRetry((token) => createSyncRun({ source, target_month: chosenMonth }, token));
    }
    notify(
      agentOnline.value
        ? `已下发${sources[source]}同步任务，本地助手即将开始执行`
        : `已创建${sources[source]}同步任务，请启动本机桌面助手以自动认领`,
    );
    await loadAll(true);
  } catch (e) {
    error.value = errorText(e);
  } finally {
    triggering.value = "";
  }
}

async function updateConnector(
  item: SyncConnectorItem,
  patch: { enabled?: boolean; auto_confirm?: boolean },
) {
  savingConnector.value = item.source;
  error.value = "";
  try {
    await withCsrfRetry((token) =>
      patchSyncConnector(item.source, patch, token),
    );
    notify(
      patch.auto_confirm !== undefined
        ? patch.auto_confirm
          ? `${sources[item.source]}已开启无异常自动入账`
          : `${sources[item.source]}已改为导入后人工核对`
        : patch.enabled
          ? `${sources[item.source]}自动同步已启用`
          : `${sources[item.source]}自动同步已停用`,
    );
    await loadAll(true);
  } catch (e) {
    error.value = errorText(e);
  } finally {
    savingConnector.value = "";
  }
}

function openTokenModal() {
  tokenError.value = "";
  newlyCreatedToken.value = null;
  copiedKey.value = "";
  showTokenModal.value = true;
}

function closeTokenModal() {
  if (creatingToken.value) return;
  showTokenModal.value = false;
}

async function submitCreateToken() {
  const cleaned = tokenName.value.trim();
  if (!cleaned) {
    tokenError.value = "请输入设备名称，例如「我的 Windows 电脑」。";
    return;
  }
  creatingToken.value = true;
  tokenError.value = "";
  try {
    const days = tokenExpiryDays.value ? Number(tokenExpiryDays.value) : null;
    const created = await withCsrfRetry((token) =>
      createSyncToken(cleaned, token, days),
    );
    newlyCreatedToken.value = created;
    notify("已生成新的设备同步令牌，请及时复制保存");
    await loadAll(true);
  } catch (e) {
    tokenError.value = errorText(e);
  } finally {
    creatingToken.value = false;
  }
}

async function handleRevokeToken(tok: SyncTokenItem) {
  revokingId.value = tok.id;
  tokenError.value = "";
  try {
    await withCsrfRetry((token) => revokeSyncToken(tok.id, token));
    notify(`已吊销设备令牌「${tok.name}」`);
    await loadAll(true);
  } catch (e) {
    tokenError.value = errorText(e);
  } finally {
    revokingId.value = "";
  }
}

async function copyText(text: string, key: string) {
  try {
    await navigator.clipboard.writeText(text);
    copiedKey.value = key;
    notify("已复制到剪贴板");
    window.setTimeout(() => {
      if (copiedKey.value === key) copiedKey.value = "";
    }, 2000);
  } catch {
    notify("复制失败，请手动选中文本复制");
  }
}

async function handleBindLocalAgent(options: {
  plainToken?: string;
  autoCreate?: boolean;
}) {
  if (bindingLocalAgent.value) return;
  const trimmed = (options.plainToken ?? pasteToken.value).trim();
  if (!options.autoCreate && !trimmed) {
    tokenError.value = "请先粘贴 mbl_sync_ 开头的设备令牌。";
    return;
  }
  bindingLocalAgent.value = true;
  tokenError.value = "";
  error.value = "";
  try {
    const res = await withCsrfRetry((token) =>
      bindAndStartLocalAgent(
        options.autoCreate
          ? { auto_create_token: true, token_name: tokenName.value.trim() || "本机网页一键助手" }
          : { plain_token: trimmed },
        token,
      ),
    );
    localAgent.value = res;
    pasteToken.value = "";
    notify(res.message || "本机桌面助手已自动绑定并启动，几秒后将显示在线");
    // 2 秒后刷新心跳状态，让顶部徽章立刻变绿
    window.setTimeout(() => {
      void loadAll(true);
    }, 2000);
    await loadAll(true);
  } catch (e) {
    const msg = errorText(e);
    if (showTokenModal.value) tokenError.value = msg;
    else error.value = msg;
  } finally {
    bindingLocalAgent.value = false;
  }
}

async function handleInstallAndStartLocalAgent() {
  if (installingDeps.value || bindingLocalAgent.value) return;
  installingDeps.value = true;
  error.value = "";
  try {
    notify("正在自动安装桌面采集助手依赖，请稍候…");
    const installed = await withCsrfRetry((token) => installLocalAgentDeps(token));
    localAgent.value = installed;
    installingDeps.value = false;
    await handleBindLocalAgent({ autoCreate: true });
  } catch (e) {
    error.value = errorText(e);
    installingDeps.value = false;
  }
}

async function handleStopLocalAgent() {
  if (stoppingLocalAgent.value) return;
  stoppingLocalAgent.value = true;
  error.value = "";
  try {
    const res = await withCsrfRetry((token) => stopLocalAgent(token));
    localAgent.value = res;
    notify("本机桌面助手已停止");
    await loadAll(true);
  } catch (e) {
    error.value = errorText(e);
  } finally {
    stoppingLocalAgent.value = false;
  }
}
</script>

<template>
  <section class="sync-center">
    <header class="page-head">
      <div>
        <h1>账单同步</h1>
        <p>选择账期，从电脑微信、支付宝或平安网银获取账单。核对后再入账。</p>
      </div>
    </header>

    <DesktopSyncPanel
      :runs="runs"
      :busy="installingDeps || bindingLocalAgent || stoppingLocalAgent || !!triggering || !!savingConnector"
      @busy="desktopBusy = $event"
      @changed="loadAll(true)"
    />
    <details class="experimental-desktop-section" @toggle="toggleFallback">
      <summary class="experimental-summary">
        <div>
          <strong>备用方式 · 导入已导出的账单</strong>
          <small class="muted">无需助手，可选文件、拖入文件或监听专用文件夹。收起即停止监听。</small>
        </div>
        <span>{{ fallback ? "收起" : "展开" }}</span>
      </summary>
      <BrowserWatchPanel v-if="fallback" :runs="runs" @uploaded="loadHistory(true)" />
    </details>

    <section class="history-section" aria-label="同步与导入历史">
      <div class="history-head">
        <div>
          <h2>同步与导入历史</h2>
          <p>查看解析进度、核对待入账的交易，或打开已处理的批次。</p>
        </div>
        <div class="history-filters">
          <button type="button" class="secondary-btn" :disabled="refreshing" @click="loadHistory()">
            <RefreshCw :size="15" :class="{ spinning: refreshing }" /> 刷新
          </button>
          <button
            type="button"
            class="secondary-btn"
            :disabled="refreshing || deletingHistory || !deletableFailureCount"
            @click="deleteFailedHistory()"
          >
            <Trash2 :size="15" /> 清理失败记录
          </button>
          <select
            v-model="filterSource"
            aria-label="按平台筛选同步记录"
            @change="deletableFailureCount = 0; loadHistory()"
          >
            <option value="">全部平台</option>
            <option value="alipay">支付宝</option>
            <option value="wechat">微信支付</option>
            <option value="bank">银行账单</option>
          </select>
          <select
            v-model="filterStatus"
            aria-label="按状态筛选同步记录"
            @change="loadHistory()"
          >
            <option value="">全部状态</option>
            <option value="queued">等待助手认领</option>
            <option value="waiting_login">等待本人操作</option>
            <option value="running">取件上传中</option>
            <option value="needs_review">待核对</option>
            <option value="completed">已处理</option>
            <option value="failed">失败</option>
          </select>
        </div>
      </div>

      <p v-if="historyError" class="alert error" role="alert">历史暂时无法刷新：{{ historyError }}</p>
      <p v-if="historyDeleteError" class="alert error" role="alert">{{ historyDeleteError }}</p>
      <div v-if="loading" class="empty-state">正在读取导入历史…</div>
      <div v-else-if="!runs.length && !historyError" class="empty-state history-empty">
        <strong>{{ filterSource || filterStatus ? "没有匹配的导入记录" : "还没有导入记录" }}</strong>
        <span>{{ filterSource || filterStatus ? "试试更换筛选条件。" : "点击上方的微信或支付宝按钮后，处理进度会显示在这里。" }}</span>
      </div>

      <ul v-else-if="runs.length" class="run-list">
        <li v-for="run in runs" :key="run.id" class="run-row">
          <PlatformLogo :source="run.source" :size="30" />
          <div class="run-main">
            <div class="run-title-line">
              <strong>{{ sources[run.source] }}</strong>
              <span class="run-month">{{ syncRunPeriod(run) }}</span>
              <span class="run-trigger">{{ run.browser_upload ? "网页导入" : triggerLabels[run.trigger_type] }}</span>
              <span class="run-status" :class="statusMeta[run.status].tone">
                <LoaderCircle
                  v-if="run.status === 'running' || run.status === 'queued'"
                  :size="13"
                  class="spinning"
                />
                <Clock v-else-if="run.status === 'waiting_login'" :size="13" />
                <AlertTriangle
                  v-else-if="run.status === 'needs_review' || run.status === 'failed'"
                  :size="13"
                />
                <CheckCircle2 v-else :size="13" />
                {{ run.status === "failed" && run.error_code?.endsWith("_TIMEOUT") && syncErrorHint(run.error_code) ? "已超时" : run.status === "completed" && !run.imported_count ? "无新增入账" : statusMeta[run.status].label }}
              </span>
            </div>
            <p class="run-detail">
              <span v-if="run.fetched_count > 0" class="run-counts">
                拉取 {{ run.fetched_count }} 笔 · 新增 {{ run.imported_count }} 笔 · 跳过重复
                {{ run.skipped_duplicate_count }} 笔
                <template v-if="run.needs_review_count > 0">
                  · 待核对 {{ run.needs_review_count }} 笔
                </template>
              </span>
              <span class="run-msg">{{ syncRunText(run) }}</span>
            </p>
            <small class="run-time">
              发起于 {{ formatDateTime(run.created_at) }}
              <template v-if="run.finished_at"> · 结束于 {{ formatDateTime(run.finished_at) }}</template>
              <span v-if="run.status === 'failed' && syncErrorHint(run.error_code)" class="run-code">
                错误码 {{ run.error_code }}
              </span>
            </small>
          </div>
          <div class="run-actions">
            <RouterLink
              v-if="run.import_batch_id && run.status === 'needs_review'"
              :to="`/import/${run.import_batch_id}`"
              class="primary-btn compact-btn"
            >
              前往核对 <ArrowUpRight :size="15" />
            </RouterLink>
            <RouterLink
              v-else-if="run.import_batch_id"
              :to="`/import/${run.import_batch_id}`"
              class="secondary-btn compact-btn"
            >
              查看批次 <ArrowUpRight :size="15" />
            </RouterLink>
            <button
              v-if="run.status === 'failed' && run.can_delete"
              type="button"
              class="danger-text-btn"
              :disabled="refreshing || deletingHistory"
              @click="deleteFailedHistory(run)"
            >
              <Trash2 :size="14" /> 删除
            </button>
            <button
              v-if="run.status === 'failed' && run.source !== 'bank' && !run.browser_upload && advanced && agentOnline && run.error_code !== 'SYNC_MONTHLY_QUEUE_REPLACED'"
              type="button"
              class="secondary-btn compact-btn"
              :disabled="desktopBusy || triggering === run.source"
              @click="triggerSync(run.source, run.target_month ?? undefined, run.target_end_month)"
            >
              <RotateCcw :size="14" /> 按高级设置重试
            </button>
          </div>
        </li>
      </ul>
    </section>
    <MonthlyReminderBanner />

    <details class="experimental-desktop-section" @toggle="toggleAdvanced">
      <summary class="experimental-summary">
        <div>
          <strong>高级选项 · 桌面助手</strong>
          <small class="muted">管理助手和连接器。下方高级采集按连接器设置入账，不影响上方按钮的人工核对。</small>
        </div>
        <span>{{ advanced ? "收起" : "展开" }}</span>
      </summary>
      <div v-if="advanced" :key="auth.session?.user.id" class="experimental-body">
        <h2>桌面采集助手</h2>
        <div class="sync-head-actions">
          <span class="agent-pill" :class="{ online: agentOnline }">
            <Wifi v-if="agentOnline" :size="15" />
            <WifiOff v-else :size="15" />
            <span>{{ agentOnline ? "桌面助手在线" : "桌面助手未启动" }}</span>
            <small v-if="agentLastSeenAt">· {{ formatDateTime(agentLastSeenAt) }}</small>
          </span>
          <button
            v-if="localAgent?.available && !localAgent.running && (localAgent.missing_deps?.length ?? 0) > 0"
            type="button"
            class="primary-btn"
            :disabled="desktopBusy || installingDeps || bindingLocalAgent"
            @click="handleInstallAndStartLocalAgent"
          >
            <LoaderCircle v-if="installingDeps || bindingLocalAgent" :size="15" class="spinning" />
            <Play v-else :size="15" />
            {{
              installingDeps
                ? "正在安装依赖…"
                : bindingLocalAgent
                  ? "正在启动助手…"
                  : "一键安装依赖并启动"
            }}
          </button>
          <button
            v-else-if="localAgent?.available && !localAgent.running"
            type="button"
            class="primary-btn"
            :disabled="desktopBusy || bindingLocalAgent"
            @click="handleBindLocalAgent({ autoCreate: true })"
          >
            <Play :size="15" />
            {{ bindingLocalAgent ? "正在启动助手…" : "一键启动自动采集助手" }}
          </button>
          <button
            v-else-if="localAgent?.available && localAgent.running"
            type="button"
            class="secondary-btn"
            :disabled="desktopBusy || stoppingLocalAgent"
            @click="handleStopLocalAgent"
          >
            {{ stoppingLocalAgent ? "停止中…" : `停止助手 (PID ${localAgent.pid})` }}
          </button>
          <button
            type="button"
            class="secondary-btn"
            :disabled="refreshing"
            @click="loadAll(false)"
          >
            <RefreshCw :size="15" :class="{ spinning: refreshing }" /> 刷新
          </button>
          <button type="button" class="secondary-btn" @click="openTokenModal">
            <KeyRound :size="15" /> 设备令牌
            <span v-if="activeTokens.length" class="token-badge">{{ activeTokens.length }}</span>
          </button>
        </div>
        <div v-if="error" class="alert error" role="alert">{{ error }}</div>
        <section v-reveal class="connector-grid" aria-label="自动采集账单连接器">
          <article
            v-for="item in connectors"
            :key="item.source"
            class="connector-card"
            :class="{ disabled: !item.enabled }"
          >
            <div class="connector-top">
              <div class="connector-title">
                <PlatformLogo :source="item.source" :size="36" />
                <div>
                  <h2>{{ sources[item.source] }}</h2>
                  <small>
                    {{
                      item.source === "alipay"
                        ? "Playwright 自动化 · 扫码登录后自动按月导出 CSV"
                        : "PC 微信自动打开「微信支付 → 账单流水文件 → 查看详情」并保存"
                    }}
                  </small>
                </div>
              </div>
              <span class="status-chip" :class="item.agent_status">
                {{ connectorStatusLabels[item.agent_status] }}
              </span>
            </div>

            <div class="connector-meta">
              <div>
                <span>最近同步账期</span>
                <strong>{{ item.last_synced_month || "尚未同步" }}</strong>
              </div>
              <div>
                <span>最近完成时间</span>
                <strong>{{ formatDateTime(item.last_synced_at) }}</strong>
              </div>
            </div>

            <div class="connector-controls">
              <label class="month-picker">
                <span>目标账期</span>
                <input
                  v-model="targetMonths[item.source]"
                  type="month"
                  :aria-label="`${sources[item.source]}目标账期`"
                  :aria-describedby="item.source === 'wechat' ? 'wechat-period-hint' : undefined"
                />
              </label>
              <button
                type="button"
                class="primary-btn trigger-btn"
                :disabled="desktopBusy || !item.enabled || !agentOnline || triggering === item.source"
                :title="!agentOnline ? '请先点击上方「一键启动自动采集助手」' : ''"
                @click="triggerSync(item.source)"
              >
                <LoaderCircle
                  v-if="triggering === item.source"
                  :size="16"
                  class="spinning"
                />
                <Play v-else :size="15" />
                <span>{{ triggering === item.source ? "正在提交…" : "按高级设置采集" }}</span>
              </button>
            </div>
            <p v-if="item.source === 'wechat'" id="wechat-period-hint" class="period-hint">
              请确认电脑微信已收到该月账单卡片。高级采集是否直接入账取决于下方开关。
            </p>

            <div class="connector-switches">
              <label class="toggle-row">
                <span>
                  <strong>启用自动同步</strong>
                  <small>{{ item.source === "alipay" ? "允许支付宝采集；定期任务需单独运行常驻助手" : "允许微信采集；定期检查需单独运行常驻助手" }}</small>
                </span>
                <span class="switch">
                  <input
                    type="checkbox"
                    :checked="item.enabled"
                    :disabled="desktopBusy || savingConnector === item.source"
                    @change="
                      updateConnector(item, {
                        enabled: ($event.target as HTMLInputElement).checked,
                      })
                    "
                  />
                  <span></span>
                </span>
              </label>
              <label class="toggle-row">
                <span>
                  <strong>无异常自动入账</strong>
                  <small>检测到重复文件、疑似重复或字段缺失时自动转待核对</small>
                </span>
                <span class="switch">
                  <input
                    type="checkbox"
                    :checked="item.auto_confirm"
                    :disabled="desktopBusy || savingConnector === item.source"
                    @change="
                      updateConnector(item, {
                        auto_confirm: ($event.target as HTMLInputElement).checked,
                      })
                    "
                  />
                  <span></span>
                </span>
              </label>
            </div>
          </article>
        </section>

        <div v-if="!agentOnline" class="helper-banner">
          <ShieldCheck :size="18" />
          <div>
            <strong>
              {{
                (localAgent?.missing_deps?.length ?? 0) > 0
                  ? `检测到缺少 ${localAgent?.missing_deps?.length} 个桌面采集依赖（${localAgent?.missing_deps?.join("、")}）`
                  : "桌面自动采集助手尚未启动"
              }}
            </strong>
            <p v-if="localAgent?.available">
              直接点击上方
              <strong>{{ (localAgent.missing_deps?.length ?? 0) > 0 ? "「一键安装依赖并启动」" : "「一键启动自动采集助手」" }}</strong>
              即可自动连接；若需自动点击 PC 微信窗口，请从桌面双击项目根目录 <code>start_all.bat</code> 启动服务。
            </p>
            <p v-else>
              当前为远程或生产环境：请在本机运行 <code>bill-sync-agent</code> 并使用上方「设备令牌」绑定，或展开上方「备用方式」导入文件。
            </p>
          </div>
        </div>

        <details v-if="localAgent?.log_tail?.length" class="agent-log-details">
          <summary>查看桌面助手运行日志（最近 {{ localAgent.log_tail.length }} 行）</summary>
          <div class="agent-log-box">
            <pre>{{ localAgent.log_tail.join("\n") }}</pre>
          </div>
        </details>
        <MailSyncPanel v-if="localAgent?.available" @fetched="loadHistory(true)" />
      </div>
    </details>
  </section>

  <!-- 设备令牌管理弹窗 -->
  <div
    v-if="showTokenModal"
    class="modal-backdrop"
    role="dialog"
    aria-modal="true"
    aria-labelledby="sync-token-title"
    @click.self="closeTokenModal"
  >
    <section class="edit-dialog token-dialog">
      <div class="dialog-head">
        <div>
          <h2 id="sync-token-title">桌面助手设备令牌</h2>
          <p>令牌仅用于本地助手上报与投递账单，可随时吊销；服务端仅保存加密哈希。</p>
        </div>
        <button type="button" class="icon-btn" aria-label="关闭弹窗" @click="closeTokenModal">
          <X :size="18" />
        </button>
      </div>

      <form class="token-create-form" @submit.prevent="submitCreateToken">
        <input
          v-model="tokenName"
          type="text"
          maxlength="64"
          placeholder="设备名称，例如：我的 Windows 电脑"
          :disabled="creatingToken"
          required
        />
        <select
          v-model="tokenExpiryDays"
          aria-label="令牌有效期"
          :disabled="creatingToken"
        >
          <option value="30">30 天有效</option>
          <option value="90">90 天有效</option>
          <option value="365">365 天有效</option>
          <option value="">永不过期</option>
        </select>
        <button type="submit" class="primary-btn" :disabled="creatingToken">
          {{ creatingToken ? "生成中…" : "生成新令牌" }}
        </button>
      </form>

      <p v-if="tokenError" class="form-error" role="alert">{{ tokenError }}</p>

      <div v-if="newlyCreatedToken" class="new-token-box">
        <div class="new-token-head">
          <strong>请立即复制保存（关闭后将无法再次查看明文）</strong>
          <button
            type="button"
            class="text-btn"
            @click="copyText(newlyCreatedToken.plain_token, 'plain')"
          >
            <Check v-if="copiedKey === 'plain'" :size="14" />
            <Copy v-else :size="14" />
            {{ copiedKey === "plain" ? "已复制" : "复制令牌" }}
          </button>
        </div>
        <code class="token-code">{{ newlyCreatedToken.plain_token }}</code>
        <div v-if="localAgent?.available" class="web-bind-cta">
          <button
            type="button"
            class="primary-btn"
            :disabled="desktopBusy || bindingLocalAgent"
            @click="handleBindLocalAgent({ plainToken: newlyCreatedToken.plain_token })"
          >
            <Play :size="15" />
            {{
              bindingLocalAgent
                ? "正在绑定并启动本机助手…"
                : "一键绑定并启动本机助手（免开 bat）"
            }}
          </button>
          <small class="muted">直接从网页绑定该令牌并在后台启动助手，无需打开命令行或 .bat 文件。</small>
        </div>
        <div class="new-token-head cmd-head">
          <span>若需在其他电脑手动绑定，也可复制命令：</span>
          <button type="button" class="text-btn" @click="copyText(bindCommand, 'cmd')">
            <Check v-if="copiedKey === 'cmd'" :size="14" />
            <Copy v-else :size="14" />
            {{ copiedKey === "cmd" ? "已复制" : "复制命令" }}
          </button>
        </div>
        <code class="token-code cmd-code">{{ bindCommand }}</code>
      </div>

      <!-- 直接粘贴已有令牌并在网页一键连接本机助手 -->
      <div v-if="localAgent?.available" class="paste-bind-box">
        <div class="paste-bind-head">
          <strong>直接粘贴令牌启动本机助手（无需 bat）</strong>
          <span v-if="localAgent.running" class="status-chip online">
            运行中 · PID {{ localAgent.pid }}
          </span>
        </div>
        <form
          class="paste-bind-form"
          @submit.prevent="handleBindLocalAgent({ plainToken: pasteToken })"
        >
          <input
            v-model="pasteToken"
            type="password"
            autocomplete="off"
            placeholder="粘贴刚刚复制的 mbl_sync_xxx 设备令牌"
            :disabled="desktopBusy || bindingLocalAgent"
          />
          <button type="submit" class="primary-btn" :disabled="desktopBusy || bindingLocalAgent">
            {{ bindingLocalAgent ? "绑定启动中…" : "粘贴并启动助手" }}
          </button>
        </form>
      </div>

      <div class="token-list-wrap">
        <h3>已创建设备（{{ tokens.length }}）</h3>
        <div v-if="!tokens.length" class="token-empty">还没有创建桌面同步令牌。</div>
        <ul v-else class="token-list">
          <li
            v-for="tok in tokens"
            :key="tok.id"
            class="token-item"
            :class="{ revoked: Boolean(tok.revoked_at) || tok.expired }"
          >
            <div>
              <strong>
                {{ tok.name }}
                <span v-if="tok.online" class="dot-online">在线</span>
                <span v-else-if="tok.revoked_at" class="dot-revoked">已吊销</span>
                <span v-else-if="tok.expired" class="dot-revoked">已过期</span>
              </strong>
              <small>
                前缀 <code>{{ tok.token_prefix }}…</code> · 有效期：{{
                  tok.expires_at ? formatDateTime(tok.expires_at) : "永不过期"
                }}
                · 最近活跃：{{ formatDateTime(tok.last_seen_at) }}
              </small>
            </div>
            <button
              v-if="!tok.revoked_at && !tok.expired"
              type="button"
              class="danger-text-btn"
              :disabled="revokingId === tok.id"
              @click="handleRevokeToken(tok)"
            >
              <Trash2 :size="14" /> {{ revokingId === tok.id ? "吊销中…" : "吊销" }}
            </button>
          </li>
        </ul>
      </div>
    </section>
  </div>
</template>

<style scoped>
.sync-center {
  width: min(100%, 1040px);
  margin: 0 auto;
}
.sync-head-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}
.agent-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 7px 12px;
  border-radius: 999px;
  font-size: 13px;
  background: #eef4fa;
  color: #516b84;
  border: 1px solid #cddceb;
}
.agent-pill.online {
  background: #e7f6ef;
  color: #166534;
  border-color: #b7e4cc;
}
.agent-pill small {
  color: inherit;
  opacity: 0.78;
}
.token-badge {
  display: inline-grid;
  place-items: center;
  min-width: 20px;
  height: 20px;
  padding: 0 5px;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.24);
  font-size: 12px;
}
.connector-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 18px;
  margin-top: 18px;
}
.connector-card {
  display: flex;
  flex-direction: column;
  gap: 16px;
  padding: 20px;
  border-radius: 16px;
  background: #ffffff;
  border: 1px solid #d7e4f1;
  box-shadow: 0 8px 24px rgba(20, 48, 82, 0.04);
}
.connector-card.disabled {
  opacity: 0.76;
}
.connector-top {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}
.connector-title {
  display: flex;
  align-items: center;
  gap: 12px;
}
.connector-title h2 {
  margin: 0;
  font-size: 17px;
  color: #16304b;
}
.connector-title small {
  display: block;
  margin-top: 3px;
  font-size: 12px;
  color: #5b748e;
}
.status-chip {
  flex: none;
  padding: 4px 10px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 600;
  background: #eef4fa;
  color: #55708a;
}
.status-chip.online {
  background: #e7f6ef;
  color: #166534;
}
.status-chip.waiting_login {
  background: #fef3c7;
  color: #92400e;
}
.connector-meta {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
  padding: 12px 14px;
  border-radius: 12px;
  background: #f5f9fd;
  border: 1px solid #e4eef7;
}
.connector-meta span {
  display: block;
  font-size: 12px;
  color: #5d7690;
}
.connector-meta strong {
  display: block;
  margin-top: 4px;
  font-size: 14px;
  color: #18324e;
}
.connector-controls {
  display: flex;
  align-items: flex-end;
  gap: 12px;
}
.month-picker {
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.month-picker span {
  font-size: 12px;
  color: #536e89;
}
.month-picker input {
  height: 42px;
  padding: 0 12px;
  border-radius: 10px;
  border: 1px solid #c9daec;
  background: #fff;
  color: #17304a;
}
.trigger-btn {
  height: 42px;
  white-space: nowrap;
}
.period-hint {
  margin: -4px 0 0;
  font-size: 12px;
  color: #536e89;
  line-height: 1.5;
}
.connector-switches {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding-top: 12px;
  border-top: 1px solid #e6eff8;
}
.toggle-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  cursor: pointer;
}
.toggle-row strong {
  display: block;
  font-size: 13px;
  color: #1c3652;
}
.toggle-row small {
  display: block;
  font-size: 12px;
  color: #617a94;
}
.toggle-row .switch {
  flex: none;
  display: grid;
  position: relative;
  place-items: center;
  width: 44px;
  height: 36px;
}
.helper-banner {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  margin-top: 18px;
  padding: 14px 16px;
  border-radius: 12px;
  background: #f2f7fc;
  border: 1px solid #cfe0f1;
  color: #26486b;
}
.helper-banner strong {
  display: block;
  font-size: 14px;
}
.helper-banner p {
  margin: 4px 0 0;
  font-size: 13px;
  line-height: 1.6;
  color: #496581;
}
.helper-banner code {
  padding: 1px 6px;
  border-radius: 6px;
  background: #e4effa;
  font-size: 12px;
}
.history-section {
  margin-top: 24px;
  border-top: 1px solid #cddceb;
  padding-top: 20px;
}
.history-head {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px;
  margin-bottom: 14px;
}
.history-head h2 {
  margin: 0;
  font-size: 18px;
  color: #16304b;
}
.history-head p {
  margin: 4px 0 0;
  font-size: 13px;
  color: #57718b;
}
.history-filters {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}
.history-filters select {
  height: 38px;
  padding: 0 10px;
  border-radius: 10px;
  border: 1px solid #c9daec;
  background: #fff;
  color: #193450;
}
.history-empty {
  border-block: 1px solid #dfebf6;
}
.run-list {
  list-style: none;
  padding: 0;
  margin: 0;
  border-top: 1px solid #dfebf6;
}
.run-row {
  display: grid;
  grid-template-columns: 32px minmax(0, 1fr) auto;
  align-items: center;
  gap: 14px;
  padding: 14px 10px;
  border-bottom: 1px solid #e3eef8;
}
.run-main {
  min-width: 0;
}
.run-title-line {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}
.run-title-line strong {
  color: #16304b;
}
.run-month,
.run-trigger {
  font-size: 12px;
  padding: 2px 8px;
  border-radius: 999px;
  background: #eef4fa;
  color: #4d6782;
}
.run-status {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 12px;
  font-weight: 600;
  padding: 2px 9px;
  border-radius: 999px;
}
.run-status.ok {
  background: #e7f6ef;
  color: #166534;
}
.run-status.warn {
  background: #fef3c7;
  color: #92400e;
}
.run-status.err {
  background: #fee2e2;
  color: #991b1b;
}
.run-status.info {
  background: #e6f0fb;
  color: #1d4ed8;
}
.run-detail {
  margin: 6px 0 4px;
  font-size: 13px;
  color: #36526f;
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.run-counts {
  font-weight: 500;
}
.run-msg {
  color: #546f89;
}
.run-code {
  display: block;
  overflow-wrap: anywhere;
  user-select: text;
}
.run-time {
  font-size: 12px;
  color: #6b839b;
}
.run-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}
.compact-btn {
  height: 34px;
  padding: 0 12px;
  font-size: 13px;
}
.token-dialog {
  width: min(94vw, 600px);
}
.token-create-form {
  display: flex;
  gap: 10px;
  margin-top: 14px;
}
.token-create-form input,
.token-create-form select {
  height: 42px;
  padding: 0 12px;
  border-radius: 10px;
  border: 1px solid #c9daec;
  background: #fff;
}
.token-create-form input {
  flex: 1;
}
.new-token-box {
  margin-top: 14px;
  padding: 14px;
  border-radius: 12px;
  background: #f4f9ff;
  border: 1px solid #bfd7f1;
}
.new-token-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 12px;
  color: #1e4268;
}
.cmd-head {
  margin-top: 10px;
}
.token-code {
  display: block;
  margin-top: 6px;
  padding: 8px 10px;
  border-radius: 8px;
  background: #10243a;
  color: #e6f2ff;
  font-size: 12px;
  word-break: break-all;
}
.cmd-code {
  font-size: 11px;
}
.token-list-wrap {
  margin-top: 18px;
}
.token-list-wrap h3 {
  margin: 0 0 10px;
  font-size: 14px;
  color: #1b3653;
}
.token-empty {
  font-size: 13px;
  color: #617a94;
  padding: 12px 0;
}
.token-list {
  list-style: none;
  padding: 0;
  margin: 0;
  border-top: 1px solid #e4eef7;
}
.token-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 4px;
  border-bottom: 1px solid #e4eef7;
}
.token-item.revoked {
  opacity: 0.6;
}
.token-item strong {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 14px;
  color: #17304a;
}
.token-item small {
  display: block;
  margin-top: 3px;
  font-size: 12px;
  color: #5b748e;
}
.dot-online,
.dot-revoked {
  font-size: 11px;
  padding: 1px 7px;
  border-radius: 999px;
  font-weight: 600;
}
.dot-online {
  background: #e7f6ef;
  color: #166534;
}
.dot-revoked {
  background: #f1f5f9;
  color: #64748b;
}
.danger-text-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  border: 0;
  background: transparent;
  color: #b91c1c;
  font-size: 13px;
  cursor: pointer;
  padding: 6px 8px;
  border-radius: 8px;
}
.danger-text-btn:hover {
  background: #fee2e2;
}
.web-bind-cta {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin: 10px 0 6px;
  padding: 10px 12px;
  border-radius: 10px;
  background: #f0fdf4;
  border: 1px solid #bbf7d0;
}
.web-bind-cta button {
  align-self: flex-start;
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.paste-bind-box {
  margin-top: 12px;
  padding: 12px 14px;
  border-radius: 12px;
  background: #f8fafc;
  border: 1px solid var(--line, #e2e8f0);
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.paste-bind-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 13px;
}
.paste-bind-form {
  display: flex;
  gap: 8px;
}
.paste-bind-form input {
  flex: 1;
  min-width: 0;
  padding: 8px 10px;
  border-radius: 8px;
  border: 1px solid var(--line, #cbd5e1);
  background: #fff;
  font: inherit;
}
.spinning {
  animation: spin 1s linear infinite;
}
.experimental-desktop-section {
  margin-top: 20px;
  border: 1px dashed var(--line, #cbd5e1);
  border-radius: 14px;
  background: var(--surface, #fff);
  padding: 12px 16px;
}
.experimental-summary {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  cursor: pointer;
  list-style: none;
}
.experimental-summary small {
  display: block;
  margin-top: 2px;
}
.experimental-body {
  margin-top: 14px;
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.experimental-toolbar {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
}
.agent-log-details {
  margin-top: 12px;
  font-size: 13px;
}
.agent-log-details summary {
  cursor: pointer;
  color: var(--muted, #64748b);
}
.agent-log-box {
  background: #0f172a;
  color: #e2e8f0;
  border-radius: 10px;
  padding: 12px;
  font-size: 12px;
}
.agent-log-box pre {
  margin: 8px 0 0;
  white-space: pre-wrap;
  word-break: break-all;
  max-height: 220px;
  overflow-y: auto;
}
@keyframes spin {
  from {
    transform: rotate(0deg);
  }
  to {
    transform: rotate(360deg);
  }
}
@media (max-width: 780px) {
  .connector-grid {
    grid-template-columns: 1fr;
  }
  .run-row {
    grid-template-columns: 28px minmax(0, 1fr);
  }
  .run-actions {
    grid-column: 1 / -1;
    justify-content: flex-end;
  }
  .token-create-form {
    flex-direction: column;
  }
}
</style>
