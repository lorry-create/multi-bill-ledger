<script setup lang="ts">
import { computed, nextTick, onUnmounted, reactive, ref, watch } from "vue";
import { useRoute } from "vue-router";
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
  getReconciliationImpact,
  listReconciliationAudits,
  listReconciliations,
  matchSourceLabels,
  relationDescriptions,
  relationLabels,
  scanReconciliations,
  type ManualReconciliationInput,
  type ReconciliationAuditItem,
  type ReconciliationCounts,
  type ReconciliationImpact,
  type ReconciliationItem,
  type ReconciliationRelationType,
  type ReconciliationScanResponse,
  type ReconciliationStatus,
  type ReconciliationTxnSummary,
} from "../api/reconciliation";
import { categories, dateTime, flows, sources, yuan } from "../format";
import { notify } from "../motion";
import { ApiError, isDemo } from "../api";
import { auth, errorText, withCsrfRetry } from "../session";
import PlatformLogo from "../components/PlatformLogo.vue";
import ReconciliationImpactPreview from "../components/ReconciliationImpactPreview.vue";
import ManualReconciliationForm from "../components/ManualReconciliationForm.vue";

const route = useRoute();
const selectedLink = computed(() => typeof route.query.link === "string" &&
  /^[A-Za-z0-9_-]{1,128}$/.test(route.query.link) ? route.query.link : "");
const linkedMonth = computed(() => typeof route.query.month === "string" &&
  /^[1-9]\d{3}-(0[1-9]|1[0-2])$/.test(route.query.month) ? route.query.month : "");
const linkedTab = computed<ReconciliationStatus>(() => route.query.status === "confirmed" ? "confirmed" : "pending");
const activeTab = ref<ReconciliationStatus>(linkedTab.value);
const monthFilter = ref(linkedMonth.value);
let loadSequence = 0;
let lastFocused = "";
let pageOpen = true;
onUnmounted(() => {
  pageOpen = false;
  ++loadSequence;
  invalidatePreview(null);
});
const relationFilter = ref<"" | ReconciliationRelationType>("");

const items = ref<ReconciliationItem[]>([]);
const selectedAlternative = ref<Record<string, string>>({});
const ambiguityGroups = computed(() => {
  const groups = new Map<string, ReconciliationItem[]>();
  for (const item of items.value) {
    const group = item.ambiguity_group;
    if (!group) continue;
    const alternatives = groups.get(group) ?? [];
    alternatives.push(item);
    groups.set(group, alternatives);
  }
  return groups;
});
const visibleItems = computed(() => {
  const visited = new Set<string>();
  return items.value.flatMap((item) => {
    const group = item.ambiguity_group;
    if (!group) return [item];
    if (visited.has(group)) return [];
    visited.add(group);
    const selected = ambiguityGroups.value.get(group)?.find(
      (candidate) => candidate.id === selectedAlternative.value[group],
    );
    return [selected ?? item];
  });
});
const counts = ref<ReconciliationCounts>({
  pending: 0,
  confirmed: 0,
  dismissed: 0,
  reverted: 0,
});
const loading = ref(false);
const scanning = ref(false);
const busyId = ref<string | null>(null);
const batchConfirming = ref(false);
type BatchStop = { pair: string; message: string; uncertain: boolean };
const batchNeedsRefresh = ref(false);
const batchReceipt = ref<{
  confirmed: number;
  notAttempted: number;
  stopped: BatchStop | null;
} | null>(null);
const showManualBox = ref(false);
const manualSubmitting = ref(false);
const manualRevision = ref(0);
const error = ref("");
const lastScan = ref<ReconciliationScanResponse | null>(null);

const selectedRelation = reactive<Record<string, ReconciliationRelationType>>({});
const openAuditId = ref<string | null>(null);
const auditLogs = reactive<Record<string, ReconciliationAuditItem[]>>({});
const auditLoadingId = ref<string | null>(null);

type PreviewKey = {
  account: string;
  id: string;
  version: number;
  month: string;
  relation: ReconciliationRelationType;
  view: number;
};
type PreviewState =
  | { key: PreviewKey; status: "loading" }
  | { key: PreviewKey; status: "ready"; impact: ReconciliationImpact }
  | { key: PreviewKey; status: "unavailable"; notice: string };
const preview = ref<PreviewState | null>(null);
const previewTimeoutMs = 8000;
let previewSequence = 0;
let previewController: AbortController | null = null;
let previewTimer: ReturnType<typeof setTimeout> | undefined;
const changedPreview = "对账条件已变化，请重新预览。";
const expiredPreview = "预览已过期，请重新预览后再确认。";
const uncertainDecision = "未能确认操作结果。请先核对最新记录，不要重复提交。";
const monthPattern = /^[1-9]\d{3}-(0[1-9]|1[0-2])$/;

function impactMonth(item: ReconciliationItem): string {
  const months = item.affected_months.filter((month) => monthPattern.test(month));
  if (months.includes(monthFilter.value)) return monthFilter.value;
  return months.includes(item.month_index) ? item.month_index : (months[0] ?? "");
}

function impactKey(item: ReconciliationItem): PreviewKey | null {
  const account = auth.session?.user.id;
  const month = impactMonth(item);
  if (!account || !month || activeTab.value !== "pending" || item.status !== "pending" ||
    !isAlternativeSelected(item)) return null;
  return {
    account, id: item.id, version: item.version, month,
    relation: selectedRelation[item.id] ?? item.relation_type, view: loadSequence,
  };
}

function samePreviewKey(a: PreviewKey | null, b: PreviewKey): boolean {
  return a !== null && a.account === b.account && a.id === b.id && a.version === b.version &&
    a.month === b.month && a.relation === b.relation && a.view === b.view;
}

function previewFor(item: ReconciliationItem): PreviewState | null {
  return preview.value?.key.id === item.id && preview.value.key.account === auth.session?.user.id
    ? preview.value
    : null;
}

function clearPreviewRequest() {
  ++previewSequence;
  previewController?.abort();
  previewController = null;
  if (previewTimer !== undefined) clearTimeout(previewTimer);
  previewTimer = undefined;
}

function invalidatePreview(notice: string | null = changedPreview) {
  clearPreviewRequest();
  const existing = preview.value;
  preview.value = notice && existing ? { key: existing.key, status: "unavailable", notice } : null;
}

function isAlternativeSelected(item: ReconciliationItem): boolean {
  return !item.ambiguity_group || selectedAlternative.value[item.ambiguity_group] === item.id;
}

function chooseAlternative(item: ReconciliationItem, id: string) {
  const group = item.ambiguity_group;
  if (!group || (id && !ambiguityGroups.value.get(group)?.some((candidate) => candidate.id === id))) return;
  if (selectedAlternative.value[group] === id) return;
  invalidatePreview(null);
  selectedAlternative.value[group] = id;
}

function impactResponseMatches(impact: ReconciliationImpact, key: PreviewKey): boolean {
  const monetaryFields = (fields: ReconciliationImpact["net_expense"] | null | undefined) =>
    !!fields && [fields.before_fen, fields.delta_fen, fields.after_fen].every(Number.isSafeInteger);
  return !!impact && impact.link_id === key.id && impact.month === key.month &&
    impact.relation_type === key.relation && impact.version === key.version &&
    typeof impact.preview_token === "string" && impact.preview_token.trim().length > 0 &&
    monetaryFields(impact.net_expense) && monetaryFields(impact.income);
}

function previewErrorText(e: unknown, deciding = false): string {
  if (e instanceof ApiError) {
    const code = e.payload?.error?.code;
    if (e.status === 401) return errorText(e); // Existing session expiry handling.
    if (code === "RECONCILIATION_PREVIEW_STALE" || code === "VERSION_CONFLICT") return expiredPreview;
    if (e.status === 409) return "对账记录存在冲突，请刷新待确认列表后核对。";
    if (e.status === 404) return "找不到该组或此服务未提供预览，请刷新待确认列表。";
    if (e.status === 422) return "预览条件不再适用，请刷新待确认列表后重试。";
    if (code === "MONTHLY_REPORT_INCOMPLETE") return "该月数据暂无法完整读取，未显示试算金额。";
  }
  return deciding ? uncertainDecision : "暂时无法获取预览，可重新预览。";
}

async function openImpact(item: ReconciliationItem) {
  if (busyId.value || batchConfirming.value || scanning.value || manualSubmitting.value || loading.value) return;
  const key = impactKey(item);
  if (!key || previewFor(item)?.status === "loading") return;
  clearPreviewRequest();
  const sequence = previewSequence;
  const controller = new AbortController();
  previewController = controller;
  preview.value = { key, status: "loading" };
  const stillCurrent = () => previewSequence === sequence &&
    samePreviewKey(impactKey(items.value.find((candidate) => candidate.id === key.id) ?? item), key) &&
    items.value.some((candidate) => candidate.id === key.id);
  previewTimer = setTimeout(() => {
    if (stillCurrent()) invalidatePreview("预览请求超时，未取得试算金额，可重新预览。");
  }, previewTimeoutMs);
  try {
    const impact = await getReconciliationImpact(
      key.id, { month: key.month, expected_version: key.version, relation_type: key.relation }, controller.signal,
    );
    if (!stillCurrent()) return;
    if (!impactResponseMatches(impact, key)) {
      preview.value = { key, status: "unavailable", notice: "预览结果不完整或不再匹配，未显示试算金额。" };
      return;
    }
    preview.value = { key, status: "ready", impact };
  } catch (e) {
    if (!stillCurrent()) return;
    const notice = previewErrorText(e);
    if (!stillCurrent()) return;
    if (e instanceof ApiError && (e.status === 404 || e.status === 409 || e.status === 422)) {
      await load(notice);
    } else {
      preview.value = { key, status: "unavailable", notice };
    }
  } finally {
    if (previewSequence === sequence) {
      if (previewTimer !== undefined) clearTimeout(previewTimer);
      previewTimer = undefined;
      previewController = null;
    }
  }
}

function dismissImpact(item: ReconciliationItem) {
  invalidatePreview(null);
  void nextTick(() => {
    if (typeof document !== "undefined") document.getElementById("preview-trigger-" + item.id)?.focus();
  });
}

function previewNotice(item: ReconciliationItem): string {
  const state = previewFor(item);
  return state?.status === "unavailable" ? state.notice : "";
}

const readyImpact = (item: ReconciliationItem): ReconciliationImpact | null => {
  const state = previewFor(item);
  const current = items.value.find((candidate) => candidate.id === item.id);
  return current && state?.status === "ready" && samePreviewKey(impactKey(current), state.key) ? state.impact : null;
};

watch(() => auth.session?.user.id, () => {
  selectedAlternative.value = {};
  batchReceipt.value = null;
  showManualBox.value = false;
  invalidatePreview(null);
}, { flush: "sync" });
watch(() => {
  const state = preview.value;
  const current = state && items.value.find((item) => item.id === state.key.id);
  return current ? JSON.stringify(impactKey(current)) : null;
}, () => {
  const state = preview.value;
  if (!state || state.status === "unavailable") return;
  const current = items.value.find((item) => item.id === state.key.id);
  if (!current || !samePreviewKey(impactKey(current), state.key)) invalidatePreview();
}, { flush: "sync" });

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

function alternativeLabel(item: ReconciliationItem): string {
  const describe = (txn: ReconciliationTxnSummary) => [
    sourceLabel(txn.source), txn.account_label, txn.merchant, formatTxnTime(txn.occurred_at, txn.time_precision),
  ].filter(Boolean).join(" ");
  return `${describe(item.primary_txn)} ↔ ${describe(item.secondary_txn)} · ${item.confidence} 分`;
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

async function load(previewNotice = changedPreview) {
  const request = ++loadSequence;
  invalidatePreview(previewNotice);
  loading.value = true;
  error.value = "";
  try {
    const res = await listReconciliations({
      status: activeTab.value,
      month: monthFilter.value || undefined,
      relation_type: relationFilter.value || undefined,
    });
    if (request !== loadSequence) return;
    items.value = res.items;
    counts.value = res.counts;
    batchNeedsRefresh.value = false;
    for (const item of res.items) {
      if (!selectedRelation[item.id]) {
        selectedRelation[item.id] = item.relation_type;
      }
    }
  } catch (e) {
    if (request === loadSequence) error.value = errorText(e);
  } finally {
    if (request === loadSequence) loading.value = false;
  }
  if (request !== loadSequence || !selectedLink.value || lastFocused === selectedLink.value) return;
  await nextTick();
  if (request !== loadSequence) return;
  const row = document.getElementById("reconcile-link-" + selectedLink.value);
  if (row) {
    lastFocused = selectedLink.value;
    row.focus({ preventScroll: true });
    row.scrollIntoView({ block: "nearest" });
  }
}

async function runScan() {
  if (scanning.value || busyId.value || batchConfirming.value || manualSubmitting.value) return;
  invalidatePreview();
  scanning.value = true;
  error.value = "";
  try {
    const res = await withCsrfRetry((token) =>
      scanReconciliations(
        {
          month: monthFilter.value || null,
          use_ai: false,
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
    notify(
      `已扫描 ${res.scanned_transactions} 笔流水，新增 ${res.created_candidates} 个待核对配对`,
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
  if (busyId.value || batchConfirming.value || scanning.value || manualSubmitting.value) return;
  if (item.status === "pending" && !isAlternativeSelected(item)) return;
  const guarded = action === "confirm" && item.status === "pending" &&
    (!!item.ambiguity_group || !!previewFor(item));
  const impact = guarded ? readyImpact(item) : null;
  if (guarded && !impact) return;
  const owner = auth.session?.user.id;
  const superseded = new Error(expiredPreview);
  if (!guarded) invalidatePreview();
  busyId.value = item.id;
  error.value = "";
  try {
    const chosenRelation = impact?.relation_type ?? selectedRelation[item.id] ?? item.relation_type;
    await withCsrfRetry((token) => {
      if (impact && (auth.session?.user.id !== owner ||
        readyImpact(item)?.preview_token !== impact.preview_token)) throw superseded;
      return decideReconciliation(
        item.id,
        {
          action,
          relation_type: action === "confirm" ? chosenRelation : undefined,
          expected_version: impact?.version ?? item.version,
          ...(impact ? { expected_preview: { month: impact.month, token: impact.preview_token } } : {}),
        },
        token,
      );
    });
    if (impact && auth.session?.user.id !== owner) return;
    if (impact && previewFor(item)) invalidatePreview(null);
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
    if (!impact) {
      if (e instanceof ApiError && e.payload?.error?.code === "RECONCILIATION_AMBIGUOUS") {
        await load();
        error.value = "该笔流水出现了备选配对，请选择后预览再确认。";
      } else {
        error.value = errorText(e);
      }
    } else if (auth.session?.user.id === owner) {
      const notice = e === superseded ? expiredPreview : previewErrorText(e, true);
      if (auth.session?.user.id === owner) {
        if (previewFor(item)) invalidatePreview(notice);
        await load(notice);
        if (auth.session?.user.id === owner && !previewFor(item)) error.value = notice;
      }
    }
  } finally {
    busyId.value = null;
  }
}

const highConfidencePending = computed(() =>
  activeTab.value === "pending"
    ? items.value.filter((x) => x.status === "pending" && x.confidence >= 85 && !x.ambiguity_group)
    : [],
);

function decisionRejected(e: unknown): e is ApiError {
  return e instanceof ApiError && e.status >= 400 && e.status < 500 && e.status !== 408;
}

async function confirmHighConfidence() {
  if (
    batchConfirming.value || batchNeedsRefresh.value || busyId.value || loading.value ||
    scanning.value || manualSubmitting.value || !highConfidencePending.value.length
  ) return;
  const owner = auth.session?.user.id;
  if (!owner) return;
  const stillHere = () => pageOpen && auth.session?.user.id === owner;
  const plan = highConfidencePending.value.map((item) => ({
    item,
    relation: selectedRelation[item.id] ?? item.relation_type,
  }));
  invalidatePreview();
  batchConfirming.value = true;
  batchReceipt.value = null;
  error.value = "";
  let confirmed = 0;
  let stopped: BatchStop | null = null;
  try {
    for (const { item, relation } of plan) {
      if (!stillHere()) return;
      try {
        await withCsrfRetry((token) => {
          if (!stillHere()) throw new Error(uncertainDecision);
          return decideReconciliation(item.id, {
            action: "confirm",
            relation_type: relation,
            expected_version: item.version,
          }, token);
        });
        confirmed++;
      } catch (e) {
        if (!stillHere()) return;
        const rejected = decisionRejected(e);
        stopped = {
          pair: alternativeLabel(item),
          message: rejected ? errorText(e) : uncertainDecision,
          uncertain: !rejected,
        };
        break;
      }
    }
    if (!stillHere()) return;
    batchReceipt.value = {
      confirmed,
      notAttempted: plan.length - confirmed - (stopped ? 1 : 0),
      stopped,
    };
    batchNeedsRefresh.value = true;
    if (!stopped) notify(`已批量确认 ${confirmed} 组对账关联`);
    await load();
  } finally {
    batchConfirming.value = false;
  }
}

async function submitManualLink(payload: ManualReconciliationInput) {
  if (isDemo || manualSubmitting.value || busyId.value || batchConfirming.value || scanning.value || loading.value) return;
  const owner = auth.session?.user.id;
  if (!owner) return;
  const stillHere = () => pageOpen && auth.session?.user.id === owner;
  invalidatePreview();
  manualSubmitting.value = true;
  error.value = "";
  try {
    const link = await withCsrfRetry((token) => {
      if (!stillHere()) throw new Error(uncertainDecision);
      return createManualReconciliation(payload, token);
    });
    if (!stillHere()) return;
    showManualBox.value = false;
    notify("已完成手动对账关联，相关月报已重算");
    activeTab.value = "confirmed";
    if (monthFilter.value && !link.affected_months.includes(monthFilter.value)) {
      monthFilter.value = link.month_index;
    }
    relationFilter.value = "";
    await load();
  } catch (e) {
    if (!stillHere()) return;
    if (!decisionRejected(e)) {
      error.value = uncertainDecision;
      manualRevision.value++;
    } else {
      error.value = errorText(e);
      if (e.status === 404 || e.status === 409) manualRevision.value++;
    }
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

watch([linkedMonth, linkedTab, selectedLink], () => {
  if (linkedMonth.value === monthFilter.value && linkedTab.value === activeTab.value && !relationFilter.value) {
    void load();
    return;
  }
  monthFilter.value = linkedMonth.value;
  activeTab.value = linkedTab.value;
  relationFilter.value = "";
});
watch([activeTab, monthFilter, relationFilter], () => {
  void load();
}, { immediate: true });
</script>

<template>
  <div class="reconcile-page">
    <header class="page-head reconcile-head">
      <div>
        <h1>跨来源待对账</h1>
        <p class="muted">
          自动识别微信 / 支付宝与银行卡之间的同笔消费（R1）、内部转账/还款（R3）及跨来源退款（R4），确认后月报、预算与 PDF 仅计一次，随时可撤销。
        </p>
      </div>
      <div class="reconcile-head-actions">
        <button
          v-if="highConfidencePending.length > 0"
          type="button"
          class="primary-btn"
          :disabled="batchConfirming || batchNeedsRefresh || loading || !!busyId || manualSubmitting || scanning"
          @click="confirmHighConfidence"
        >
          <CheckCircle2 :size="15" />
          {{ batchConfirming ? "批量确认中…" : `一键确认高置信 (${highConfidencePending.length})` }}
        </button>
        <button
          v-if="!isDemo"
          type="button"
          class="secondary-btn"
          :disabled="manualSubmitting"
          @click="showManualBox = !showManualBox"
        >
          {{ showManualBox ? "收起手动关联" : "手动关联" }}
        </button>
        <label class="month-picker">
          <span>账期</span>
          <input v-model="monthFilter" type="month" aria-label="按月份筛选待对账" />
          <button
            v-if="monthFilter"
            type="button"
            class="link-clear"
            @click="monthFilter = ''"
          >
            全部
          </button>
        </label>
        <button
          type="button"
          class="primary-btn scan-btn"
          :disabled="scanning || batchConfirming || manualSubmitting || !!busyId"
          @click="runScan"
        >
          <ScanSearch :size="16" />
          {{ scanning ? "正在扫描分析…" : "智能扫描对账" }}
        </button>
      </div>
    </header>

    <div class="engine-banner">
      <span class="engine-pill">
        <Sparkles :size="14" /> 本地规则匹配，不向模型发送账单
      </span>
      <RouterLink :to="{ path: '/report', query: { month: monthFilter || linkedMonth || undefined } }" class="engine-link">返回月报核对金额 →</RouterLink>
    </div>

    <div v-if="lastScan" class="alert info scan-summary" role="status">
      <strong>最近一次扫描：</strong>
      共检查 {{ lastScan.scanned_transactions }} 笔已确认账单，新增
      {{ lastScan.created_candidates }} 组、刷新 {{ lastScan.updated_candidates }} 组候选；
      当前规则引擎已完成匹配。
    </div>

    <div v-if="error" class="alert error" role="alert">{{ error }}</div>

    <section v-if="batchReceipt" class="alert info batch-receipt" role="status" aria-label="批量确认回执">
      <strong>批量确认回执</strong>
      <div class="batch-receipt-counts">
        <span>已确认 {{ batchReceipt.confirmed }} 组</span>
        <span>失败 {{ batchReceipt.stopped && !batchReceipt.stopped.uncertain ? 1 : 0 }} 组</span>
        <span>未执行 {{ batchReceipt.notAttempted }} 组</span>
        <span v-if="batchReceipt.stopped?.uncertain">待核实 1 组</span>
      </div>
      <p v-if="batchReceipt.stopped">
        {{ batchReceipt.stopped.pair }} · {{ batchReceipt.stopped.message }}
      </p>
      <button v-if="batchNeedsRefresh || batchReceipt.stopped?.uncertain"
        type="button" class="text-btn" :disabled="loading || batchConfirming" @click="load()">
        刷新对账列表
      </button>
    </section>

    <ManualReconciliationForm
      v-if="showManualBox"
      :key="manualRevision"
      :initial-month="monthFilter"
      :busy="manualSubmitting"
      :disabled="batchConfirming || scanning || !!busyId || loading"
      @confirm="submitManualLink"
    />

    <section class="reconcile-toolbar">
      <div class="reconcile-tabs" role="tablist" aria-label="对账状态">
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
          <option value="">全部场景（R1 / R3 / R4）</option>
          <option value="r1_same_expense">R1 同笔消费</option>
          <option value="r3_internal_transfer">R3 内部转账/还款</option>
          <option value="r4_refund_dedupe">R4 跨来源退款</option>
        </select>
      </label>
    </section>

    <p v-if="selectedLink && !loading && !error && activeTab === 'confirmed' && !items.some((item) => item.id === selectedLink)"
      class="muted" role="status">当前筛选下未找到该关联。它可能已撤销，也可切换标签查看本月其他记录。</p>

    <div v-if="loading" class="empty-card muted">正在加载对账记录…</div>

    <div v-else-if="!items.length" class="empty-card">
      <ArrowLeftRight :size="28" class="empty-icon" />
      <h2 v-if="activeTab === 'pending'">
        {{ totalCount === 0 ? "尚未发现待对账候选" : "当前筛选下没有待确认候选" }}
      </h2>
      <h2 v-else>当前分类下暂无记录</h2>
      <p class="muted">
        <template v-if="activeTab === 'pending'">
          导入微信/支付宝账单和银行卡流水后，点击右上角「智能扫描对账」，系统会自动找出同金额、时间吻合的跨来源记录供你核对。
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
        <ScanSearch :size="16" />立即扫描全部账单
      </button>
    </div>

    <div v-else class="reconcile-list">
      <article v-for="item in visibleItems" :key="item.ambiguity_group || item.id" :id="'reconcile-link-' + item.id" class="reconcile-card"
        :class="{ 'is-linked': item.id === selectedLink }" tabindex="-1">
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

        <div v-if="item.ambiguity_group" class="ambiguity-choice">
          <strong>存在多个可能的配对</strong>
          <p class="muted">这些配对共享流水，已从批量确认中排除。对照两侧的商户与时间，选择一个配对后查看试算。</p>
          <label>
            <span>备选配对</span>
            <select
              :value="selectedAlternative[item.ambiguity_group] ?? ''"
              :disabled="!!busyId || batchConfirming || scanning || manualSubmitting"
              @change="chooseAlternative(item, ($event.target as HTMLSelectElement).value)"
            >
              <option value="">请选择配对</option>
              <option v-for="alternative in ambiguityGroups.get(item.ambiguity_group)" :key="alternative.id" :value="alternative.id">
                {{ alternativeLabel(alternative) }}
              </option>
            </select>
          </label>
        </div>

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
                <option value="r1_same_expense">R1 同笔消费</option>
                <option value="r3_internal_transfer">R3 内部转账/还款</option>
                <option value="r4_refund_dedupe">R4 跨来源退款</option>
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
                :id="'preview-trigger-' + item.id"
                type="button"
                class="ghost-btn"
                :aria-controls="previewFor(item) ? 'preview-panel-' + item.id : undefined"
                :aria-expanded="!!previewFor(item)"
                :aria-label="(previewFor(item) ? '重新预览' : '预览本组影响') + ' · ' + relationLabels[selectedRelation[item.id] ?? item.relation_type]"
                :disabled="!isAlternativeSelected(item) || !impactMonth(item) || !!busyId || batchConfirming || scanning || manualSubmitting || previewFor(item)?.status === 'loading'"
                @click="openImpact(item)"
              >
                {{ previewFor(item) ? "重新预览" : "预览本组影响" }}
              </button>
              <button
                type="button"
                :class="item.confidence < 65 ? 'primary-btn' : 'secondary-btn'"
                :disabled="busyId === item.id || !isAlternativeSelected(item)"
                @click="decide(item, 'dismiss')"
              >
                <Unlink :size="15" />保留独立
              </button>
              <button
                type="button"
                :class="item.confidence < 65 ? 'secondary-btn' : 'primary-btn'"
                :disabled="!!busyId || batchConfirming || scanning || manualSubmitting || ((!!item.ambiguity_group || !!previewFor(item)) && !readyImpact(item))"
                @click="decide(item, 'confirm')"
              >
                <CheckCircle2 :size="15" />
                {{ busyId === item.id ? "处理中…" : item.ambiguity_group || previewFor(item) ? "按此预览确认" : "确认关联" }}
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

        <div
          v-if="item.status === 'pending' && previewFor(item)"
          :id="'preview-panel-' + item.id"
          class="impact-preview"
          :aria-labelledby="'preview-title-' + item.id"
          role="region"
        >
          <h3 :id="'preview-title-' + item.id">若确认本组关联</h3>
          <p v-if="previewFor(item)?.status === 'loading'" class="muted" role="status">
            正在计算本组影响，尚未修改账本。
          </p>
          <p v-else-if="previewFor(item)?.status === 'unavailable'" class="muted" role="status">
            {{ previewNotice(item) }}
          </p>
          <ReconciliationImpactPreview v-else-if="readyImpact(item)" :impact="readyImpact(item)!" />
          <button
            class="ghost-btn"
            type="button"
            :disabled="busyId === item.id"
            @click="dismissImpact(item)"
          >
            退出预览
          </button>
        </div>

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
.batch-receipt {
  display: grid;
  gap: 6px;
  justify-items: start;
}
.batch-receipt p { margin: 0; }
.batch-receipt-counts { display: flex; flex-wrap: wrap; gap: 6px 16px; }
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

.month-picker input {
  border: none;
  background: transparent;
  font: inherit;
  color: inherit;
}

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

.reconcile-card.is-linked { outline: 2px solid #5284c3; outline-offset: 3px; }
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

.ambiguity-choice {
  display: grid;
  gap: 0.4rem;
  padding: 0.75rem;
  border: 1px solid #e5c778;
  border-radius: 0.5rem;
  background: #fff8e5;
}
.ambiguity-choice p { margin: 0; }
.ambiguity-choice label { display: grid; gap: 0.35rem; min-width: 0; }
.ambiguity-choice select { width: 100%; min-width: 0; padding: 0.4rem; }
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

.impact-preview {
  margin-top: 12px;
  padding: 12px;
  background: var(--paper-soft, #f5f7fa);
  border-radius: 12px;
  min-width: 0;
  overflow-wrap: anywhere;
}
.impact-preview h3 {
  margin: 0 0 6px;
  font-size: 1rem;
}
.impact-preview > .ghost-btn {
  margin-top: 6px;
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
