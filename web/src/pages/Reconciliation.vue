<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from "vue";
import {
  ArrowLeftRight,
  CheckCircle2,
  History,
  RotateCcw,
  ScanSearch,
  Sparkles,
  Unlink,
} from "@lucide/vue";
import {
  auditActionLabels,
  createManualReconciliation,
  decideReconciliation,
  listReconciliationAudits,
  listReconciliations,
  matchSourceLabels,
  relationDescriptions,
  relationLabels,
  scanReconciliations,
  type ReconciliationAuditItem,
  type ReconciliationCounts,
  type ReconciliationItem,
  type ReconciliationRelationType,
  type ReconciliationScanResponse,
  type ReconciliationStatus,
} from "../api/reconciliation";
import { categories, dateTime, flows, sources, yuan } from "../format";
import { notify } from "../motion";
import { errorText, withCsrfRetry } from "../session";
import PlatformLogo from "../components/PlatformLogo.vue";

const activeTab = ref<ReconciliationStatus>("pending");
const monthFilter = ref("");
const relationFilter = ref<"" | ReconciliationRelationType>("");
const useAi = ref(true);

const items = ref<ReconciliationItem[]>([]);
const counts = ref<ReconciliationCounts>({
  pending: 0,
  confirmed: 0,
  dismissed: 0,
  reverted: 0,
});
const aiEnabled = ref(false);
const aiModel = ref<string | null>(null);
const loading = ref(false);
const scanning = ref(false);
const busyId = ref<string | null>(null);
const batchConfirming = ref(false);
const showManualBox = ref(false);
const manualSubmitting = ref(false);
const manualForm = reactive({
  primary_txn_id: "",
  secondary_txn_id: "",
  relation_type: "r1_same_expense" as ReconciliationRelationType,
  note: "",
});
const error = ref("");
const lastScan = ref<ReconciliationScanResponse | null>(null);

const selectedRelation = reactive<Record<string, ReconciliationRelationType>>({});
const openAuditId = ref<string | null>(null);
const auditLogs = reactive<Record<string, ReconciliationAuditItem[]>>({});
const auditLoadingId = ref<string | null>(null);

const tabs: { key: ReconciliationStatus; label: string }[] = [
  { key: "pending", label: "待确认" },
  { key: "confirmed", label: "已关联" },
  { key: "dismissed", label: "保留独立" },
  { key: "reverted", label: "已撤销" },
];

const totalCount = computed(
  () =>
    counts.value.pending +
    counts.value.confirmed +
    counts.value.dismissed +
    counts.value.reverted,
);

function formatTxnTime(occurredAt: string, precision: "datetime" | "date"): string {
  if (precision === "date") {
    return `${occurredAt.slice(0, 10)} · 当日记账`;
  }
  return dateTime(occurredAt);
}

function sourceLabel(source: "wechat" | "alipay" | "bank"): string {
  return sources[source] ?? source;
}

function categoryLabel(cat: string): string {
  return (categories as Record<string, string>)[cat] ?? cat;
}

function flowLabel(flow: string): string {
  return (flows as Record<string, string>)[flow] ?? flow;
}

function isExcluded(item: ReconciliationItem, txnId: string): boolean {
  if (item.status === "confirmed") {
    return item.excluded_txn_ids.includes(txnId);
  }
  const rel = selectedRelation[item.id] ?? item.relation_type;
  if (rel === "r3_internal_transfer") return true;
  return txnId === item.secondary_txn.id;
}

async function load() {
  loading.value = true;
  error.value = "";
  try {
    const res = await listReconciliations({
      status: activeTab.value,
      month: monthFilter.value || undefined,
      relation_type: relationFilter.value || undefined,
    });
    items.value = res.items;
    counts.value = res.counts;
    aiEnabled.value = res.ai_enabled;
    aiModel.value = res.ai_model;
    for (const item of res.items) {
      if (!selectedRelation[item.id]) {
        selectedRelation[item.id] = item.relation_type;
      }
    }
  } catch (e) {
    error.value = errorText(e);
  } finally {
    loading.value = false;
  }
}

async function runScan() {
  if (scanning.value) return;
  scanning.value = true;
  error.value = "";
  try {
    const res = await withCsrfRetry((token) =>
      scanReconciliations(
        {
          month: monthFilter.value || null,
          use_ai: aiEnabled.value && useAi.value,
        },
        token,
      ),
    );
    lastScan.value = res;
    activeTab.value = "pending";
    counts.value = res.counts;
    items.value = res.items;
    for (const item of res.items) {
      selectedRelation[item.id] = item.relation_type;
    }
    const aiText = res.ai_evaluated
      ? `，DeepSeek 复核 ${res.ai_evaluated} 组`
      : "";
    notify(
      `已扫描 ${res.scanned_transactions} 笔流水，新增 ${res.created_candidates} 组待对账候选${aiText}`,
    );
  } catch (e) {
    error.value = errorText(e);
  } finally {
    scanning.value = false;
  }
}

async function decide(
  item: ReconciliationItem,
  action: "confirm" | "dismiss" | "revert",
) {
  if (busyId.value) return;
  busyId.value = item.id;
  error.value = "";
  try {
    const chosenRelation = selectedRelation[item.id] ?? item.relation_type;
    await withCsrfRetry((token) =>
      decideReconciliation(
        item.id,
        {
          action,
          relation_type: action === "confirm" ? chosenRelation : undefined,
          expected_version: item.version,
        },
        token,
      ),
    );
    if (action === "confirm") {
      notify(
        `已确认关联（${relationLabels[chosenRelation]}），涉及月份 ${item.affected_months.join("、")} 的月报与预算已自动重算`,
      );
    } else if (action === "dismiss") {
      notify("已标记保留独立，两笔账单将分别计入统计");
    } else {
      notify(
        `已撤销关联，涉及月份 ${item.affected_months.join("、")} 的月报统计已还原`,
      );
    }
    if (openAuditId.value === item.id) {
      delete auditLogs[item.id];
      openAuditId.value = null;
    }
    await load();
  } catch (e) {
    error.value = errorText(e);
  } finally {
    busyId.value = null;
  }
}

const highConfidencePending = computed(() =>
  activeTab.value === "pending" ? items.value.filter((x) => x.confidence >= 85) : [],
);

async function confirmHighConfidence() {
  if (batchConfirming.value || !highConfidencePending.value.length) return;
  batchConfirming.value = true;
  error.value = "";
  let okCount = 0;
  try {
    for (const item of highConfidencePending.value) {
      const chosenRelation = selectedRelation[item.id] ?? item.relation_type;
      await withCsrfRetry((token) =>
        decideReconciliation(
          item.id,
          {
            action: "confirm",
            relation_type: chosenRelation,
            expected_version: item.version,
          },
          token,
        ),
      );
      okCount += 1;
    }
    notify(`已批量确认 ${okCount} 组高置信度（≥85%）对账关联`);
    await load();
  } catch (e) {
    error.value = errorText(e);
    if (okCount > 0) await load();
  } finally {
    batchConfirming.value = false;
  }
}

async function submitManualLink() {
  if (manualSubmitting.value) return;
  if (!manualForm.primary_txn_id.trim() || !manualForm.secondary_txn_id.trim()) {
    error.value = "请填写主记录与从记录交易 ID";
    return;
  }
  manualSubmitting.value = true;
  error.value = "";
  try {
    await withCsrfRetry((token) =>
      createManualReconciliation(
        {
          primary_txn_id: manualForm.primary_txn_id.trim(),
          secondary_txn_id: manualForm.secondary_txn_id.trim(),
          relation_type: manualForm.relation_type,
          note: manualForm.note.trim() || undefined,
        },
        token,
      ),
    );
    manualForm.primary_txn_id = "";
    manualForm.secondary_txn_id = "";
    manualForm.note = "";
    showManualBox.value = false;
    notify("已完成手动对账关联，相关月报已重算");
    activeTab.value = "confirmed";
    await load();
  } catch (e) {
    error.value = errorText(e);
  } finally {
    manualSubmitting.value = false;
  }
}

async function toggleAudits(linkId: string) {
  if (openAuditId.value === linkId) {
    openAuditId.value = null;
    return;
  }
  openAuditId.value = linkId;
  if (auditLogs[linkId]) return;
  auditLoadingId.value = linkId;
  try {
    auditLogs[linkId] = await listReconciliationAudits(linkId);
  } catch (e) {
    error.value = errorText(e);
  } finally {
    auditLoadingId.value = null;
  }
}

watch([activeTab, monthFilter, relationFilter], () => {
  void load();
});

onMounted(() => {
  void load();
});
</script>

<template>
  <div class="reconcile-page">
    <header class="page-head reconcile-head">
      <div>
        <h1>待对账</h1>
        <p class="muted">
          核对不同平台的重复交易。确认关联后，月报和预算会自动去重。
        </p>
      </div>
      <div class="reconcile-head-actions">
        <button
          v-if="highConfidencePending.length > 0"
          type="button"
          class="primary-btn"
          :disabled="batchConfirming"
          @click="confirmHighConfidence"
        >
          <CheckCircle2 :size="15" />
          {{ batchConfirming ? "批量确认中…" : `一键确认高置信 (${highConfidencePending.length})` }}
        </button>
        <button
          type="button"
          class="secondary-btn"
          @click="showManualBox = !showManualBox"
        >
          {{ showManualBox ? "收起手动关联" : "手动关联" }}
        </button>
        <label class="month-picker">
          <span>账期</span>
          <span class="scope-month">
            <span aria-hidden="true">{{ monthFilter || "全部月份" }}</span>
            <input v-model="monthFilter" type="month" aria-label="按月份筛选待对账" />
          </span>
          <button
            v-if="monthFilter"
            type="button"
            class="link-clear" aria-label="清除账期筛选"
            @click="monthFilter = ''"
          >
            全部
          </button>
        </label>
        <label v-if="aiEnabled" class="ai-toggle">
          <input v-model="useAi" type="checkbox" />
          <Sparkles :size="15" />
          <span>DeepSeek 语义复核</span>
        </label>
        <button
          type="button"
          class="primary-btn scan-btn"
          :disabled="scanning"
          @click="runScan"
        >
          <ScanSearch :size="16" />
          {{ scanning ? "正在扫描…" : "智能扫描对账" }}
        </button>
      </div>
    </header>

    <div class="engine-banner">
      <span class="engine-pill" :class="{ active: aiEnabled && useAi }">
        <Sparkles :size="14" />
        <template v-if="aiEnabled && useAi">
          扫描时使用 DeepSeek（{{ aiModel || "deepseek-chat" }}）复核脱敏字段
        </template>
        <template v-else>本次扫描仅使用本地规则</template>
      </span>
      <RouterLink :to="{ path: '/report', query: { month: monthFilter || undefined } }" class="engine-link">
        查看{{ monthFilter ? "所选月份的" : "" }}月报
      </RouterLink>
    </div>

    <div v-if="lastScan" class="alert info scan-summary" role="status">
      <strong>最近一次扫描：</strong>
      共检查 {{ lastScan.scanned_transactions }} 笔已确认账单，新增
      {{ lastScan.created_candidates }} 组、刷新 {{ lastScan.updated_candidates }} 组候选；
      <template v-if="lastScan.ai_evaluated > 0">
        DeepSeek 已复核 {{ lastScan.ai_evaluated }} 组并生成中文研判理由。
      </template>
      <template v-else-if="lastScan.ai_fallback_reason">
        {{ lastScan.ai_fallback_reason }}。
      </template>
      <template v-else>
        当前规则引擎已完成匹配。
      </template>
    </div>

    <div v-if="error" class="alert error" role="alert">{{ error }}</div>

    <form
      v-if="showManualBox"
      style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;padding:12px 14px;margin-bottom:14px;border:1px solid #cbd5e1;border-radius:10px;background:#f8fafc;"
      @submit.prevent="submitManualLink"
    >
      <input v-model="manualForm.primary_txn_id" type="text" placeholder="主记录交易 ID（保留分类）" style="flex:1 1 180px;padding:6px 10px;" />
      <input v-model="manualForm.secondary_txn_id" type="text" placeholder="从记录交易 ID（待排除重复）" style="flex:1 1 180px;padding:6px 10px;" />
      <select v-model="manualForm.relation_type" style="padding:6px 10px;">
        <option value="r1_same_expense">同笔消费</option>
        <option value="r3_internal_transfer">内部转账或还款</option>
        <option value="r4_refund_dedupe">跨来源退款</option>
      </select>
      <input v-model="manualForm.note" type="text" placeholder="备注（可选）" style="flex:1 1 140px;padding:6px 10px;" />
      <button type="submit" class="primary-btn" :disabled="manualSubmitting">
        {{ manualSubmitting ? "关联中…" : "确认手动关联" }}
      </button>
    </form>

    <section class="reconcile-toolbar">
      <div class="reconcile-tabs" role="tablist" aria-label="对账状态" :style="{ '--tab-index': tabs.findIndex(tab => tab.key === activeTab) }">
        <button
          v-for="tab in tabs"
          :key="tab.key"
          type="button"
          role="tab"
          :aria-selected="activeTab === tab.key"
          :class="{ active: activeTab === tab.key }"
          @click="activeTab = tab.key"
        >
          {{ tab.label }}
          <span class="tab-badge">{{ counts[tab.key] }}</span>
        </button>
      </div>
      <label class="relation-filter">
        <span>场景</span>
        <select v-model="relationFilter">
          <option value="">全部场景</option>
          <option value="r1_same_expense">同笔消费</option>
          <option value="r3_internal_transfer">内部转账或还款</option>
          <option value="r4_refund_dedupe">跨来源退款</option>
        </select>
      </label>
    </section>

    <div v-if="loading" class="empty-card muted">正在加载对账记录…</div>

    <div v-else-if="!items.length" class="empty-card">
      <div v-flow-in-view class="reconcile-empty-art" aria-hidden="true">
        <span class="source-sheet"><PlatformLogo source="wechat" :size="28" /><i></i><i></i><i></i></span>
        <span class="match-path"><ArrowLeftRight :size="22" /><i></i><i></i><i></i></span>
        <span class="source-sheet"><PlatformLogo source="bank" :size="28" /><i></i><i></i><i></i></span>
      </div>
      <h2 v-if="activeTab === 'pending'">
        {{ totalCount === 0 ? "暂无待核对的交易" : "当前筛选下没有待核对的交易" }}
      </h2>
      <h2 v-else>当前分类下暂无记录</h2>
      <p class="muted">
        <template v-if="activeTab === 'pending'">
          导入不同平台的账单后，扫描金额相同、时间相近的交易，逐笔确认是否重复。
        </template>
        <template v-else>
          切换顶部状态标签或清空账期筛选即可查看其它对账记录。
        </template>
      </p>
      <button
        v-if="activeTab === 'pending'"
        type="button"
        class="primary-btn"
        :disabled="scanning"
        @click="runScan"
      >
        <ScanSearch :size="16" />{{ scanning ? "正在扫描…" : monthFilter ? "扫描 " + monthFilter + " 的账单" : "扫描全部账单" }}
      </button>
    </div>

    <div v-else class="reconcile-list">
      <article v-for="(item, index) in items" :key="item.id" v-reveal="{ delay: index * 60 }" v-flow-in-view class="reconcile-card">
        <header class="card-top">
          <div class="card-badges">
            <span class="badge relation" :class="item.relation_type">
              {{ relationLabels[item.relation_type] }}
            </span>
            <span class="badge source" :class="item.match_source">
              <Sparkles v-if="item.match_source === 'deepseek'" :size="13" />
              {{ matchSourceLabels[item.match_source] }}
            </span>
            <span
              class="badge confidence"
              :class="{
                high: item.confidence >= 85,
                mid: item.confidence >= 65 && item.confidence < 85,
                low: item.confidence < 65,
              }"
            >
              匹配度 {{ item.confidence }}%
            </span>
          </div>
          <div class="card-meta muted">
            影响月份：{{ item.affected_months.join(" / ") }}
          </div>
        </header>

        <div class="pair-grid">
          <div
            class="txn-box"
            :class="{ excluded: isExcluded(item, item.primary_txn.id) }"
          >
            <div class="txn-box-head">
              <span class="txn-source">
                <PlatformLogo :source="item.primary_txn.source" :size="18" />
                <strong>{{ sourceLabel(item.primary_txn.source) }}</strong>
                <span v-if="item.primary_txn.account_label" class="acc-pill">
                  {{ item.primary_txn.account_label }}
                </span>
              </span>
              <span class="role-pill" :class="{ muted: isExcluded(item, item.primary_txn.id) }">
                {{
                  isExcluded(item, item.primary_txn.id)
                    ? "确认后不计收支"
                    : "保留为主记账"
                }}
              </span>
            </div>
            <div class="txn-main">
              <div>
                <div class="txn-merchant">
                  {{ item.primary_txn.merchant || "未填写商户" }}
                </div>
                <div class="txn-desc muted">
                  {{ flowLabel(item.primary_txn.flow_type) }} ·
                  {{ categoryLabel(item.primary_txn.category) }}
                  <template v-if="item.primary_txn.description">
                    · {{ item.primary_txn.description }}
                  </template>
                </div>
              </div>
              <div class="txn-amount">
                {{ yuan(item.primary_txn.amount_fen) }}
              </div>
            </div>
            <div class="txn-time muted">
              {{ formatTxnTime(item.primary_txn.occurred_at, item.primary_txn.time_precision) }}
            </div>
          </div>

          <div class="pair-connector" aria-hidden="true">
            <ArrowLeftRight :size="18" />
          </div>

          <div
            class="txn-box"
            :class="{ excluded: isExcluded(item, item.secondary_txn.id) }"
          >
            <div class="txn-box-head">
              <span class="txn-source">
                <PlatformLogo :source="item.secondary_txn.source" :size="18" />
                <strong>{{ sourceLabel(item.secondary_txn.source) }}</strong>
                <span v-if="item.secondary_txn.account_label" class="acc-pill">
                  {{ item.secondary_txn.account_label }}
                </span>
              </span>
              <span class="role-pill" :class="{ muted: isExcluded(item, item.secondary_txn.id) }">
                {{
                  isExcluded(item, item.secondary_txn.id)
                    ? "确认后排除重复计入"
                    : "保留为主记账"
                }}
              </span>
            </div>
            <div class="txn-main">
              <div>
                <div class="txn-merchant">
                  {{ item.secondary_txn.merchant || "未填写商户" }}
                </div>
                <div class="txn-desc muted">
                  {{ flowLabel(item.secondary_txn.flow_type) }} ·
                  {{ categoryLabel(item.secondary_txn.category) }}
                  <template v-if="item.secondary_txn.description">
                    · {{ item.secondary_txn.description }}
                  </template>
                </div>
              </div>
              <div class="txn-amount">
                {{ yuan(item.secondary_txn.amount_fen) }}
              </div>
            </div>
            <div class="txn-time muted">
              {{ formatTxnTime(item.secondary_txn.occurred_at, item.secondary_txn.time_precision) }}
            </div>
          </div>
        </div>

        <div class="reason-panel">
          <div class="reason-text">
            <strong>匹配理由：</strong>{{ item.reason }}
          </div>
          <div v-if="item.ai_reason && item.rule_reason && item.ai_reason !== item.rule_reason" class="effect-hint muted">
            <strong>规则依据：</strong>{{ item.rule_reason }}
          </div>
          <div v-if="item.confidence < 65" style="color:#b45309;font-size:13px;font-weight:600;">
            提示：当前匹配度偏低（{{ item.confidence }}%）或 AI 判定为独立交易，建议优先点「保留独立」。
          </div>
          <div v-if="item.signals.length" class="signal-chips">
            <span v-for="sig in item.signals" :key="sig" class="signal-chip">
              {{ sig }}
            </span>
          </div>
          <div class="effect-hint muted">
            统计口径：{{
              relationDescriptions[selectedRelation[item.id] ?? item.relation_type]
            }}
          </div>
        </div>

        <footer class="card-actions">
          <div class="card-actions-left">
            <label
              v-if="item.status !== 'confirmed'"
              class="relation-select"
            >
              <span>确认场景</span>
              <select v-model="selectedRelation[item.id]">
                <option value="r1_same_expense">同笔消费</option>
                <option value="r3_internal_transfer">内部转账或还款</option>
                <option value="r4_refund_dedupe">跨来源退款</option>
              </select>
            </label>
            <button
              type="button"
              class="ghost-btn"
              @click="toggleAudits(item.id)"
            >
              <History :size="15" />
              {{ openAuditId === item.id ? "收起日志" : "操作日志" }}
            </button>
          </div>
          <div class="card-actions-right">
            <template v-if="item.status === 'pending'">
              <button
                type="button"
                :class="item.confidence < 65 ? 'primary-btn' : 'secondary-btn'"
                :disabled="busyId === item.id"
                @click="decide(item, 'dismiss')"
              >
                <Unlink :size="15" />保留独立
              </button>
              <button
                type="button"
                :class="item.confidence < 65 ? 'secondary-btn' : 'primary-btn'"
                :disabled="busyId === item.id"
                @click="decide(item, 'confirm')"
              >
                <CheckCircle2 :size="15" />
                {{ busyId === item.id ? "处理中…" : "确认关联" }}
              </button>
            </template>
            <template v-else-if="item.status === 'confirmed'">
              <button
                type="button"
                class="secondary-btn"
                :disabled="busyId === item.id"
                @click="decide(item, 'revert')"
              >
                <RotateCcw :size="15" />
                {{ busyId === item.id ? "撤销中…" : "撤销关联" }}
              </button>
            </template>
            <template v-else>
              <button
                type="button"
                class="primary-btn"
                :disabled="busyId === item.id"
                @click="decide(item, 'confirm')"
              >
                <CheckCircle2 :size="15" />重新关联
              </button>
            </template>
          </div>
        </footer>

        <div v-if="openAuditId === item.id" class="audit-drawer">
          <div v-if="auditLoadingId === item.id" class="muted">加载操作日志中…</div>
          <ul v-else-if="auditLogs[item.id]?.length" class="audit-list">
            <li v-for="log in auditLogs[item.id]" :key="log.id">
              <span class="audit-action">{{ auditActionLabels[log.action] || log.action }}</span>
              <span class="muted">
                {{ log.from_status ? `${log.from_status} → ${log.to_status}` : log.to_status }}
              </span>
              <span v-if="log.note" class="audit-note">· {{ log.note }}</span>
              <time class="muted audit-time">{{ dateTime(log.created_at) }}</time>
            </li>
          </ul>
          <div v-else class="muted">暂无操作日志</div>
        </div>
      </article>
    </div>
  </div>
</template>

<style scoped>
.reconcile-page {
  display: flex;
  flex-direction: column;
  gap: 18px;
}

.reconcile-head {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 0;
}

.reconcile-head-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}

.month-picker {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  background: var(--surface, #fff);
  border: 1px solid var(--line, #e2e8f0);
  border-radius: 10px;
  padding: 6px 10px;
  font-size: 0.88rem;
}

.month-picker { min-height: 42px; }
.scope-month { position: relative; color: #1b559d; padding: 4px; font-weight: 600; }
.scope-month input { position: absolute; inset: 0; opacity: 0; width: 100%; height: 100%; min-width: 0; cursor: pointer; }
.scope-month input::-webkit-calendar-picker-indicator { position: absolute; inset: 0; width: 100%; height: 100%; cursor: pointer; }
.scope-month:focus-within { outline: 2px solid #326fca; border-radius: 5px; }
.empty-card h2 { margin: 10px 0 0; font-size: 21px; }
.empty-card p { margin: 0 0 12px; text-wrap: balance; }


.link-clear {
  border: none;
  background: transparent;
  color: var(--accent, #2563eb);
  cursor: pointer;
  font-size: 0.82rem;
  padding: 0 2px;
}

.ai-toggle {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 7px 12px;
  border-radius: 10px;
  border: 1px solid var(--line, #e2e8f0);
  background: var(--surface, #fff);
  font-size: 0.88rem;
  cursor: pointer;
}

.scan-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.engine-banner {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 10px 14px;
  border-radius: 12px;
  background: var(--surface-subtle, #f8fafc);
  border: 1px solid var(--line, #e2e8f0);
  font-size: 0.88rem;
}

.engine-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--muted, #64748b);
}

.engine-pill.active {
  color: #0f766e;
  font-weight: 500;
}

.engine-link {
  color: var(--accent, #2563eb);
  text-decoration: none;
  font-weight: 500;
}

.engine-link:hover {
  text-decoration: underline;
}

.scan-summary {
  background: #eff6ff;
  border: 1px solid #bfdbfe;
  color: #1e40af;
  padding: 10px 14px;
  border-radius: 10px;
  font-size: 0.9rem;
}

.reconcile-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.reconcile-tabs {
  display: inline-flex;
  flex-wrap: wrap;
  gap: 6px;
  background: var(--surface-subtle, #f1f5f9);
  padding: 4px;
  border-radius: 12px;
}

.reconcile-tabs button {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  border: none;
  background: transparent;
  padding: 7px 14px;
  border-radius: 9px;
  font-size: 0.9rem;
  cursor: pointer;
  color: var(--muted, #475569);
}

.reconcile-tabs button.active {
  background: var(--surface, #fff);
  color: var(--ink, #0f172a);
  font-weight: 600;
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.08);
}

.tab-badge {
  background: rgba(15, 23, 42, 0.08);
  padding: 1px 7px;
  border-radius: 999px;
  font-size: 0.78rem;
}

.relation-filter {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 0.88rem;
}

.relation-filter select,
.relation-select select {
  padding: 6px 10px;
  border-radius: 8px;
  border: 1px solid var(--line, #cbd5e1);
  background: var(--surface, #fff);
  font: inherit;
}

.empty-card {
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
  gap: 10px;
  padding: 48px 24px;
  border-radius: 16px;
  background: var(--surface, #fff);
  border: 1px solid var(--line, #e2e8f0);
}

.empty-icon {
  color: var(--muted, #94a3b8);
}

.reconcile-list {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.reconcile-card {
  background: var(--surface, #fff);
  border: 1px solid var(--line, #e2e8f0);
  border-radius: 16px;
  padding: 18px;
  display: flex;
  flex-direction: column;
  gap: 14px;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04);
}

.card-top {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.card-badges {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.badge {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 3px 10px;
  border-radius: 999px;
  font-size: 0.8rem;
  font-weight: 600;
}

.badge.relation.r1_same_expense {
  background: #eff6ff;
  color: #1d4ed8;
}

.badge.relation.r3_internal_transfer {
  background: #f5f3ff;
  color: #6d28d9;
}

.badge.relation.r4_refund_dedupe {
  background: #ecfdf5;
  color: #047857;
}

.badge.source.deepseek {
  background: #f0fdfa;
  color: #0f766e;
  border: 1px solid #99f6e4;
}

.badge.source.rule {
  background: #f1f5f9;
  color: #475569;
}

.badge.source.manual {
  background: #fef3c7;
  color: #b45309;
}

.badge.confidence.high {
  background: #dcfce7;
  color: #15803d;
}

.badge.confidence.mid {
  background: #fef9c3;
  color: #a16207;
}

.badge.confidence.low {
  background: #fee2e2;
  color: #b91c1c;
}

.pair-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto minmax(0, 1fr);
  gap: 12px;
  align-items: stretch;
}

.pair-connector {
  display: flex;
  align-items: center;
  justify-content: center;
  color: var(--muted, #94a3b8);
}

.txn-box {
  border: 1px solid var(--line, #e2e8f0);
  border-radius: 12px;
  padding: 12px 14px;
  display: flex;
  flex-direction: column;
  gap: 8px;
  background: var(--surface-subtle, #fafbfc);
}

.txn-box.excluded {
  border-style: dashed;
  background: #f8fafc;
}

.txn-box-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 0.85rem;
}

.txn-source {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.acc-pill {
  background: #e2e8f0;
  color: #334155;
  padding: 1px 7px;
  border-radius: 999px;
  font-size: 0.75rem;
}

.role-pill {
  font-size: 0.76rem;
  font-weight: 600;
  color: #047857;
}

.role-pill.muted {
  color: #64748b;
  font-weight: 500;
}

.txn-main {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}

.txn-merchant {
  font-weight: 600;
  font-size: 0.98rem;
}

.txn-desc {
  font-size: 0.84rem;
  margin-top: 2px;
  word-break: break-word;
}

.txn-amount {
  font-weight: 700;
  font-size: 1.05rem;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.txn-box.excluded .txn-amount {
  color: #64748b;
}

.txn-time {
  font-size: 0.8rem;
}

.reason-panel {
  background: #f8fafc;
  border: 1px solid var(--line, #e2e8f0);
  border-radius: 10px;
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: 0.88rem;
}

.signal-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.signal-chip {
  background: #fff;
  border: 1px solid #cbd5e1;
  border-radius: 999px;
  padding: 2px 9px;
  font-size: 0.76rem;
  color: #334155;
}

.effect-hint {
  font-size: 0.8rem;
}

.card-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding-top: 4px;
}

.card-actions-left,
.card-actions-right {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.relation-select {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 0.85rem;
}

.ghost-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  border: 1px solid transparent;
  background: transparent;
  color: var(--muted, #475569);
  padding: 6px 10px;
  border-radius: 8px;
  cursor: pointer;
  font-size: 0.85rem;
}

.ghost-btn:hover {
  background: var(--surface-subtle, #f1f5f9);
}

.card-actions-right button {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}

.audit-drawer {
  border-top: 1px dashed var(--line, #cbd5e1);
  padding-top: 10px;
  font-size: 0.84rem;
}

.audit-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.audit-list li {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.audit-action {
  font-weight: 600;
}

.audit-time {
  margin-left: auto;
  font-size: 0.78rem;
}

@media (max-width: 820px) {
  .pair-grid {
    grid-template-columns: 1fr;
  }
  .pair-connector {
    transform: rotate(90deg);
  }
}
</style>
