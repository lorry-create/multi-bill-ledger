<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import {
  ArrowDownRight,
  ArrowUpRight,
  Download,
  ChevronLeft,
  ChevronRight,
  Plus,
  Wallet,
  ChevronDown,
} from "@lucide/vue";
import { api, isDemo } from "../api";
import { listReconciliations } from "../api/reconciliation";
import type {
  BudgetStatus,
  Category,
  MonthlyReport,
  ResolvedCategory,
  Transaction,
} from "../api";
import { categories, download, parseYuan, yuan } from "../format";
import { csrf, errorText, withCsrfRetry } from "../session";
import "../styles/monthly-statement.css";
import { ringPath, trendScale } from "../utils/statementChart";
import ChartSurface from "../components/ChartSurface.vue";
import LedgerLake from "../components/LedgerLake.vue";
import AnimatedAmount from "../components/AnimatedAmount.vue";
import RollingAmount from "../components/RollingAmount.vue";
import MonthlyReminderBanner from "../components/MonthlyReminderBanner.vue";
import { notify } from "../motion";

const router = useRouter();
const route = useRoute();
const dedupStats = ref<{ count: number; savedFen: number } | null>(null);
const currentMonth = new Date()
  .toLocaleDateString("sv-SE", { timeZone: "Asia/Shanghai" })
  .slice(0, 7);
function validMonth(value: unknown): value is string {
  return (
    typeof value === "string" && /^[1-9]\d{3}-(0[1-9]|1[0-2])$/.test(value)
  );
}
const month = computed(() =>
  validMonth(route.query.month) ? route.query.month : currentMonth,
);
const monthHeading = computed(
  () => `${month.value.slice(0, 4)} 年 ${Number(month.value.slice(5))} 月`,
);
const yearMonths = computed(() =>
  Array.from({ length: 12 }, (_, i) => month.value.slice(0, 5) + String(i + 1).padStart(2, "0")),
);
function selectMonth(value: string) {
  if (validMonth(value) && value !== month.value)
    router.replace({ query: { ...route.query, month: value } });
}
function pickMonth(event: Event) {
  const input = event.target as HTMLInputElement;
  if (validMonth(input.value)) selectMonth(input.value);
  else input.value = month.value;
}
type IncomePart = {
  key: string;
  label: string;
  category: Category;
  amount_fen: number;
  color: string;
};
const report = ref<MonthlyReport | null>(null),
  incomeParts = ref<IncomePart[]>([]),
  confirmedActivity = ref(false),
  loading = ref(false),
  error = ref(""),
  budgetCategory = ref<ResolvedCategory>("dining"),
  budgetAmount = ref(""),
  budgetOpen = ref(false),
  budgetError = ref(""),
  saving = ref(false),
  exporting = ref(false),
  exportRetryable = ref(false);
let reportRequest = 0;
onUnmounted(() => {
  reportRequest++;
});

const budgetCategoryOptions = Object.entries(categories).filter(
  ([key]) => key !== "pending",
) as [ResolvedCategory, string][];

function fillBudgetAmount(category: ResolvedCategory) {
  const existing = report.value?.budgets.find((b) => b.category === category);
  budgetAmount.value = existing ? (existing.budget_fen / 100).toFixed(2) : "";
}

function openBudget(category: ResolvedCategory = budgetCategory.value) {
  budgetCategory.value = category;
  budgetError.value = "";
  fillBudgetAmount(category);
  budgetOpen.value = true;
}

watch(budgetCategory, (category) => {
  if (budgetOpen.value) {
    budgetError.value = "";
    fillBudgetAmount(category);
  }
});

function onReportKeydown(event: KeyboardEvent) {
  if (event.key === "Escape") clearInspection();
  if (event.key === "Escape" && budgetOpen.value && !saving.value) {
    budgetOpen.value = false;
  }
}

onMounted(() => window.addEventListener("keydown", onReportKeydown));
onUnmounted(() => window.removeEventListener("keydown", onReportKeydown));
const activeCategory = ref<Category | null>(null);
const activeIncome = ref<string | null>(null);
const trendMode = ref<"daily" | "weekly">("weekly");
const activeTrendIndex = ref<number | null>(null);
type Tooltip = {
  x: number;
  y: number;
  title: string;
  color: string;
  rows: { label: string; value: string }[];
};
const tooltip = ref<Tooltip | null>(null);
function placeTooltip(
  event: PointerEvent,
  title: string,
  color: string,
  rows: Tooltip["rows"],
) {
  if (event.pointerType === "touch") return;
  const width = 218;
  const height = 60 + rows.length * 26;
  const x = event.clientX + width + 24 < window.innerWidth
    ? event.clientX + 15 : event.clientX - width - 15;
  const y = event.clientY >= height + 24
    ? event.clientY - height - 8 : event.clientY + 15;
  tooltip.value = {
    x: Math.max(8, x),
    y: Math.max(8, y),
    title,
    color,
    rows,
  };
}
function showCategoryTooltip(
  event: PointerEvent,
  item: (typeof chartSegments.value)[number],
) {
  activeCategory.value = item.category;
  placeTooltip(event, categories[item.category], item.color, [
    { label: "支出", value: yuan(item.amount_fen) },
    { label: "占比", value: `${item.percent.toFixed(1)}%` },
  ]);
}
function isTouchSelection(event: MouseEvent) {
  return (event as PointerEvent).pointerType === "touch" ||
    (event.detail > 0 && window.matchMedia("(hover: none)").matches);
}
function selectSegment(event: MouseEvent, category: Category) {
  if (isTouchSelection(event)) {
    activeCategory.value = category;
    return;
  }
  goCategory(category, "expense");
}
function showTrendTooltip(event: PointerEvent, index: number) {
  activeTrendIndex.value = index;
  const item = trendData.value[index];
  if (!item) return;
  placeTooltip(event, item.range, "#326fca", [
    { label: "收入", value: yuan(item.income_fen) },
    { label: "支出", value: yuan(item.gross_expense_fen) },
    { label: "退款", value: yuan(item.refund_fen) },
  ]);
}
function hideTooltip() {
  tooltip.value = null;
}
function clearInspection() {
  hideTooltip();
  activeTrendIndex.value = null;
  activeCategory.value = null;
  activeIncome.value = null;
}
function resetHover() {
  if (tooltip.value) clearInspection();
}
onMounted(() => window.addEventListener("scroll", resetHover, true));
onUnmounted(() => window.removeEventListener("scroll", resetHover, true));
function leaveCategory(event?: PointerEvent) {
  hideTooltip();
  if (event?.pointerType !== "touch") activeCategory.value = null;
}
function shiftMonth(delta: number) {
  const [year, part] = month.value.split("-").map(Number);
  const next = new Date(year, part - 1 + delta, 1);
  selectMonth(
    `${next.getFullYear()}-${String(next.getMonth() + 1).padStart(2, "0")}`,
  );
}
const trendData = computed(() => {
  const days = report.value?.daily_trend ?? [];
  if (trendMode.value === "daily")
    return days.map((day) => ({
      ...day,
      label: String(Number(day.date.slice(-2))),
      range: day.date,
    }));
  const weeks = [];
  for (let i = 0; i < days.length; i += 7) {
    const group = days.slice(i, i + 7);
    weeks.push({
      date: group[0].date,
      label: `${i + 1}–${i + group.length}日`,
      range: `${group[0].date} — ${group[group.length - 1].date}`,
      income_fen: group.reduce((sum, day) => sum + day.income_fen, 0),
      gross_expense_fen: group.reduce(
        (sum, day) => sum + day.gross_expense_fen,
        0,
      ),
      refund_fen: group.reduce((sum, day) => sum + day.refund_fen, 0),
    });
  }
  return weeks;
});
const inspectedTrend = computed(() => {
  if (activeTrendIndex.value !== null) return trendData.value[activeTrendIndex.value];
  return report.value && { label: "全月合计", ...report.value.totals };
});
const trendPeak = computed(() =>
  Math.max(
    0,
    ...trendData.value.map((x) =>
      Math.max(x.income_fen, x.gross_expense_fen, x.refund_fen),
    ),
  ),
);
const scale = computed(() => trendScale(trendPeak.value));
const maxTrend = computed(() => scale.value.ceiling);
function axisAmount(fen: number) {
  const value = fen / 100;
  if (value >= 10000)
    return new Intl.NumberFormat("zh-CN", {
      notation: "compact",
      maximumSignificantDigits: 4,
    }).format(value);
  return value.toLocaleString("zh-CN", { maximumFractionDigits: 2 });
}
const categoryTotal = computed(
  () =>
    report.value?.expense_by_category.reduce((n, x) => n + x.amount_fen, 0) ??
    0,
);
const categoryColors: Record<Category, string> = {
  dining: "#1448a3",
  shopping: "#1fa5b2",
  transport: "#4587ee",
  housing: "#4255a1",
  entertainment: "#7461d6",
  health: "#47b391",
  education: "#3690cf",
  salary: "#265ed1",
  other: "#527392",
  pending: "#8b9fb7",
};
function incomeSource(item: Transaction): Omit<IncomePart, "amount_fen"> {
  const text = `${item.merchant} ${item.description}`;
  if (item.category === "salary" || item.category === "other") {
    if (/副业|兼职|接单|自由职业/.test(text))
      return {
        key: `${item.category}-side-job`,
        label: "副业收入",
        category: item.category,
        color: "#048eab",
      };
    if (/奖金|绩效|年终奖/.test(text))
      return {
        key: `${item.category}-bonus`,
        label: "奖金",
        category: item.category,
        color: "#7354ca",
      };
  }
  return {
    key: item.category,
    label: categories[item.category],
    category: item.category,
    color: categoryColors[item.category],
  };
}
const chartSegments = computed(() => {
  let offset = 0;
  return (report.value?.expense_by_category ?? [])
    .filter((x) => x.amount_fen > 0)
    .sort((left, right) => right.amount_fen - left.amount_fen)
    .map((x) => {
      const percent = categoryTotal.value
        ? (x.amount_fen / categoryTotal.value) * 100
        : 0;
      const segment = {
        ...x,
        percent,
        offset,
        path: ringPath(offset, percent),
        color: categoryColors[x.category],
      };
      offset += percent;
      return segment;
    });
});
const inspectedCategory = computed(() =>
  chartSegments.value.find((x) => x.category === activeCategory.value),
);
const inspectedAmount = computed(() =>
  inspectedCategory.value?.amount_fen ?? report.value?.totals.gross_expense_fen ?? 0,
);
const incomePieCenter = 90;
const incomePieRadius = 80;
const incomeShareFormatter = new Intl.NumberFormat("zh-CN", {
  style: "percent",
  maximumFractionDigits: 1,
});

function incomePiePoint(share: number, radius = incomePieRadius) {
  const angle = share * 2 * Math.PI - Math.PI / 2;
  return {
    x: incomePieCenter + radius * Math.cos(angle),
    y: incomePieCenter + radius * Math.sin(angle),
  };
}

const incomeSlices = computed(() => {
  const parts = incomeParts.value.filter((part) => part.amount_fen > 0);
  const total = parts.reduce((sum, part) => sum + part.amount_fen, 0);
  let offset = 0;
  return parts.map((part, index) => {
    const share = part.amount_fen / total;
    const start = incomePiePoint(offset);
    offset += share;
    const shift = incomePiePoint(offset - share / 2, parts.length > 1 ? 4 : 0);
    const end = incomePiePoint(index === parts.length - 1 ? 1 : offset);
    // A full circle needs two arcs because a single SVG arc with identical endpoints is empty.
    const arc = `A ${incomePieRadius} ${incomePieRadius}`;
    const path =
      parts.length === 1
        ? `M ${start.x} ${start.y} ${arc} 0 0 1 ${incomePieCenter} ${incomePieCenter + incomePieRadius} ${arc} 0 0 1 ${start.x} ${start.y} Z`
        : `M ${incomePieCenter} ${incomePieCenter} L ${start.x} ${start.y} ${arc} 0 ${share > 0.5 ? 1 : 0} 1 ${end.x} ${end.y} Z`;
    return {
      ...part,
      path,
      divider: parts.length === 1 ? "" : `M90 90L${start.x} ${start.y}`,
      percent: share * 100,
      shareText: incomeShareFormatter.format(share),
      shiftX: `${shift.x - incomePieCenter}px`,
      shiftY: `${shift.y - incomePieCenter}px`,
      labelPoint:
        parts.length > 1 && share >= 0.105
          ? incomePiePoint(offset - share / 2, share < .16 ? 57 : 50)
          : null,
    };
  });
});

function showIncomeTooltip(
  event: PointerEvent,
  part: (typeof incomeSlices.value)[number],
) {
  activeIncome.value = part.key;
  placeTooltip(event, part.label, part.color, [
    { label: "收入", value: yuan(part.amount_fen) },
    { label: "占比", value: part.shareText },
  ]);
}
function selectIncome(event: MouseEvent, part: IncomePart) {
  if (isTouchSelection(event)) {
    activeIncome.value = part.key;
    return;
  }
  goCategory(part.category, "income");
}
function leaveIncome(event?: PointerEvent | FocusEvent) {
  if (!(event instanceof PointerEvent && event.pointerType === "touch")) activeIncome.value = null;
  hideTooltip();
}
const budgetByCategory = computed(
  () => new Map(report.value?.budgets.map((item) => [item.category, item])),
);
function budgetWidth(budget: BudgetStatus) {
  if (budget.budget_fen === 0) return budget.over_fen > 0 ? 100 : 0;
  return Math.min(
    100,
    Math.max(0, (budget.spent_fen / budget.budget_fen) * 100),
  );
}
function budgetLevel(budget: BudgetStatus) {
  if (budget.over_fen > 0) return "over";
  if (budget.budget_fen > 0 && budget.spent_fen >= budget.budget_fen * 0.9)
    return "near";
  return "normal";
}
function budgetLabel(budget?: BudgetStatus) {
  if (!budget) return "未设预算";
  if (budget.over_fen > 0) return `超出 ${yuan(budget.over_fen)}`;
  if (budget.remaining_fen === 0)
    return budget.budget_fen === 0 ? "零额度" : "已用完";
  if (budgetLevel(budget) === "near")
    return `接近额度 · 余 ${yuan(budget.remaining_fen)}`;
  return `剩余 ${yuan(budget.remaining_fen)}`;
}
function changeTrendMode(mode: "daily" | "weekly") {
  trendMode.value = mode;
  activeTrendIndex.value = null;
  hideTooltip();
}
function monthDates(value: string) {
  const [year, part] = value.split("-").map(Number);
  return {
    date_from: `${value}-01`,
    date_to: `${value}-${new Date(year, part, 0).getDate()}`,
  };
}
const monthlyLedger = computed(() => ({
  path: "/transactions",
  query: { ...monthDates(month.value), exclude_reconciled: "true" },
}));
async function load() {
  const request = ++reportRequest;
  const requestedMonth = month.value;
  loading.value = true;
  activeIncome.value = null;
  error.value = "";
  exportRetryable.value = false;
  try {
    const nextReport = await api.getMonthlyReport({
      query: { month: requestedMonth },
    });
    if (request !== reportRequest) return;
    const dates = monthDates(requestedMonth);
    // 收入、支出均为零时，也可能已经确认了还款或转账。
    const hasReportActivity =
      nextReport.totals.income_fen > 0 ||
      nextReport.totals.gross_expense_fen > 0 ||
      nextReport.totals.refund_fen > 0;
    const hasConfirmed =
      hasReportActivity ||
      (
        await api.listTransactions({
          query: { ...dates, page: 1, page_size: 1 },
        })
      ).total > 0;
    if (request !== reportRequest) return;
    let page = 1;
    const totals = new Map<string, IncomePart>();
    while (nextReport.totals.income_fen > 0) {
      const result = await api.listTransactions({
        query: {
          ...dates,
          flow_type: "income",
          exclude_reconciled: true,
          page,
          page_size: 100,
        },
      });
      if (request !== reportRequest) return;
      for (const item of result.items) {
        const source = incomeSource(item);
        const existing = totals.get(source.key);
        totals.set(source.key, {
          ...source,
          amount_fen: (existing?.amount_fen ?? 0) + item.amount_fen,
        });
      }
      if (page * 100 >= result.total) break;
      page++;
    }
    if (request !== reportRequest) return;
    confirmedActivity.value = hasConfirmed;
    report.value = nextReport;
    incomeParts.value = [...totals.values()]
      .sort((a, b) => b.amount_fen - a.amount_fen);
    void listReconciliations({ status: "confirmed", month: month.value })
      .then((res) => {
        if (request !== reportRequest) return;
        let saved = 0;
        for (const item of res.items) {
          saved += item.primary_txn.amount_fen * (item.excluded_txn_ids.length || 1);
        }
        dedupStats.value = { count: res.items.length, savedFen: saved };
      })
      .catch(() => {
        if (request === reportRequest) dedupStats.value = null;
      });
  } catch (e) {
    if (request === reportRequest) {
      report.value = null;
      error.value = errorText(e);
    }
  } finally {
    if (request === reportRequest) loading.value = false;
  }
}
watch(
  month,
  () => {
    activeCategory.value = null;
    clearInspection();
    if (route.path === "/report") load();
  },
  { immediate: true },
);
async function saveBudget() {
  const amount = parseYuan(budgetAmount.value, true);
  if (amount === null) {
    budgetError.value = "请输入有效的预算金额，最多两位小数。";
    return;
  }
  saving.value = true;
  budgetError.value = "";
  try {
    await withCsrfRetry(() =>
      api.putBudget(
        {
          body: {
            month: month.value,
            category: budgetCategory.value,
            amount_fen: amount,
          },
        },
        csrf(),
      ),
    );
    budgetOpen.value = false;
    await load();
    notify("本月类别预算已保存");
  } catch (e) {
    budgetError.value = errorText(e);
  } finally {
    saving.value = false;
  }
}
async function exportPdf() {
  if (isDemo) {
    exportRetryable.value = false;
    error.value = "合成数据演示不提供 PDF，请连接真实后端导出。";
    return;
  }
  if (exporting.value || !/^\d{4}-\d{2}$/.test(month.value)) {
    return;
  }
  const exportedMonth = month.value;
  exporting.value = true;
  error.value = "";
  exportRetryable.value = false;
  try {
    download(
      await api.exportMonthlyPdf({ query: { month: exportedMonth } }),
      `收支月报_${exportedMonth}.pdf`,
    );
    notify("收支月报已导出");
  } catch (e) {
    const err = e as {
      status?: number;
      payload?: { error?: { code?: string } };
    };
    exportRetryable.value =
      err?.payload?.error?.code === "EXPORT_UNAVAILABLE" || err?.status === 503;
    error.value = errorText(e);
  } finally {
    exporting.value = false;
  }
}
function goCategory(category: Category, flow_type?: "income" | "expense") {
  router.push({
    path: monthlyLedger.value.path,
    query: { ...monthlyLedger.value.query, category, flow_type },
  });
}
</script>
<template>
  <article class="monthly-statement" :aria-busy="loading">
    <header class="statement-mast">
      <div class="statement-title">
        <h1>
          <label
            >{{ monthHeading }}<ChevronDown :size="18" aria-hidden="true" />
            <input
              type="month"
              aria-label="选择月份"
              :value="month"
              @change="pickMonth"
            />
          </label>
        </h1>
        <span>收支月报</span>
      </div>
      <div class="year-strip" role="group" aria-label="快速选择月份">
        <button v-for="(value, index) in yearMonths" :key="index" type="button"
          :aria-label="value.slice(0, 4) + '年' + (index + 1) + '月'"
          :aria-pressed="month === value"
          :aria-current="currentMonth === value ? 'date' : undefined"
          @click="selectMonth(value)">{{ index + 1 }}月</button>
      </div>
      <div class="statement-actions">
        <div class="month-arrows">
          <button type="button" aria-label="上个月" @click="shiftMonth(-1)">
            <ChevronLeft :size="17" />
          </button>
          <button type="button" aria-label="下个月" @click="shiftMonth(1)">
            <ChevronRight :size="17" />
          </button>
        </div>
        <button
          class="secondary-btn"
          :disabled="exporting || loading || !report"
          @click="exportPdf"
        >
          <Download :size="16" /> {{ exporting ? "导出中…" : "导出月报" }}
        </button>
      </div>
    </header>
    <div v-if="error" class="alert error" role="alert">
      <span>{{ error }}</span>
      <button
        v-if="exportRetryable || !report"
        type="button"
        class="text-btn"
        :disabled="exporting"
        @click="exportRetryable ? exportPdf() : load()"
      >
        重试
      </button>
    </div>
    <div v-if="loading" class="statement-spread statement-loading" role="status">
      <span class="sr-only">正在读取月报…</span>
      <div aria-hidden="true"></div>
      <div aria-hidden="true"></div>
    </div>
    <template v-else-if="report">
      <div v-if="!confirmedActivity" class="statement-empty">
        <LedgerLake class="statement-empty-art" />
        <div>
          <h2>本月还没有已确认的账单</h2>
          <p>导入文件或截图，核对后即可查看本月收支。</p>
        </div>
        <div class="statement-actions">
          <RouterLink class="primary-btn" to="/import"><Plus :size="16" />导入账单</RouterLink>
          <RouterLink class="secondary-btn" to="/sync">自动同步</RouterLink>
        </div>
      </div>
      <template v-if="confirmedActivity">
        <div class="statement-spread">
          <section v-flow-in-view class="statement-balance" aria-label="月度收支汇总">
            <LedgerLake class="balance-landscape" />
            <div class="balance-heading">
              <h2>本月收支差额</h2>
              <RouterLink :to="monthlyLedger">本月明细<ChevronRight :size="14" /></RouterLink>
            </div>
            <strong
              class="statement-amount"
              :class="{
                'wide-amount': Math.abs(report.totals.balance_fen) >= 100000,
                'compact-amount': Math.abs(report.totals.balance_fen) >= 100000000,
              }"
              ><AnimatedAmount :value="report.totals.balance_fen"
            /></strong>
            <dl>
              <div>
                <dt><ArrowUpRight :size="16" />收入</dt>
                <dd>{{ yuan(report.totals.income_fen) }}</dd>
              </div>
              <div>
                <dt><ArrowDownRight :size="16" />净支出</dt>
                <dd>{{ yuan(report.totals.net_expense_fen) }}</dd>
              </div>
            </dl>
            <p>仅统计已确认账单，净支出已扣除退款。</p>
          </section>
          <section class="trend-panel statement-trend">
            <div class="panel-heading">
              <div>
                <h2>收支走势</h2>
              </div>
              <div class="chart-switch" role="group" aria-label="趋势时间范围">
                <button
                  :class="{ active: trendMode === 'daily' }"
                  :aria-pressed="trendMode === 'daily'"
                  @click="changeTrendMode('daily')"
                >
                  按日
                </button>
                <button
                  :class="{ active: trendMode === 'weekly' }"
                  :aria-pressed="trendMode === 'weekly'"
                  @click="changeTrendMode('weekly')"
                >
                  按周
                </button>
              </div>
            </div>
            <div class="statement-plot">
              <div class="statement-scale" aria-label="纵轴金额（元）">
                <small v-for="tick in scale.ticks" :key="tick"
                  :style="{ bottom: (tick / maxTrend) * 100 + '%' }"
                >{{ tick ? axisAmount(tick) : "0 元" }}</small>
              </div>
              <div class="statement-chart-scroll">
                <div
                  :key="trendMode"
                  class="trend-chart"
                  :style="{ '--grid-count': Math.max(1, scale.ticks.length - 1) }"
                  :class="{ weekly: trendMode === 'weekly' }"
                  aria-label="收入、毛支出与退款柱状图"
                >
                  <div
                    v-for="(day, index) in trendData"
                    :key="day.date"
                    class="trend-day"
                    :style="{ '--bar-index': index % 7 }"
                    role="button"
                    tabindex="0"
                    :aria-label="`${day.range} 收入 ${yuan(day.income_fen)}，支出 ${yuan(day.gross_expense_fen)}，退款 ${yuan(day.refund_fen)}`"
                    @pointerenter="showTrendTooltip($event, index)"
                    @pointermove="showTrendTooltip($event, index)"
                    @pointerleave="resetHover"
                    @blur="clearInspection"
                    @focus="activeTrendIndex = index"
                    @click="activeTrendIndex = index"
                    @keydown.enter="activeTrendIndex = index"
                    @keydown.space.prevent="activeTrendIndex = index"
                  >
                    <span class="trend-bars"
                      ><i
                        v-flow-in-view
                        class="income-bar"
                        :data-lit="day.income_fen > 0"
                        :style="{
                          height: `${(day.income_fen / maxTrend) * 100}%`,
                        }"
                      ></i
                      ><i
                        v-flow-in-view
                        class="expense-bar"
                        :data-lit="day.gross_expense_fen > 0"
                        :style="{
                          height: `${(day.gross_expense_fen / maxTrend) * 100}%`,
                        }"
                      ></i
                      ><i
                        v-flow-in-view
                        class="refund-bar"
                        :data-lit="day.refund_fen > 0"
                        :style="{
                          height: `${(day.refund_fen / maxTrend) * 100}%`,
                        }"
                      ></i></span
                    ><small
                      v-if="
                        trendMode === 'weekly' ||
                        Number(day.date.slice(-2)) % 5 === 0 ||
                        day.date.endsWith('01')
                      "
                      >{{ day.label }}</small
                    >
                  </div>
                </div>
              </div>
            </div>
            <div
              v-if="inspectedTrend"
              class="trend-inspector statement-inspector"
              aria-live="polite"
            >
              <strong>{{ inspectedTrend.label }}{{ activeTrendIndex !== null && trendMode === "daily" ? "日" : "" }}</strong>
              <div class="chart-key">
                <span
                  ><i class="income-key"></i>收入
                  <b>{{ yuan(inspectedTrend.income_fen) }}</b></span
                ><span
                  ><i class="expense-key"></i>支出
                  <b>{{ yuan(inspectedTrend.gross_expense_fen) }}</b></span
                ><span
                  ><i class="refund-key"></i>退款
                  <b>{{ yuan(inspectedTrend.refund_fen) }}</b></span
                >
              </div>
            </div>
          </section>
        </div>
        <div class="statement-distributions">
          <section class="statement-block category-panel">
            <div class="panel-heading">
              <div>
                <h2>支出去向</h2>
                <p>按毛支出统计，不含转账与还款。</p>
              </div>
            </div>
            <div v-if="categoryTotal" class="category-content">
              <div v-reveal="{ type: 'chart' }" v-flow-in-view class="donut" @pointerleave="leaveCategory">
                <svg viewBox="0 0 180 180" role="group" aria-label="支出类别环形图">
                  <defs>
                    <linearGradient
                      v-for="item in chartSegments"
                      :key="item.category"
                      :id="`ink-${item.category}`"
                      x1="20"
                      y1="15"
                      x2="145"
                      y2="170"
                      gradientUnits="userSpaceOnUse"
                    >
                      <stop
                        offset="0"
                        :stop-color="`color-mix(in srgb, ${item.color}, white 26%)`"
                      />
                      <stop offset=".45" :stop-color="item.color" />
                      <stop
                        offset="1"
                        :stop-color="`color-mix(in srgb, ${item.color}, #0c2b69 26%)`"
                      />
                    </linearGradient>
                    <clipPath id="expense-surface-clip">
                      <path v-for="item in chartSegments" :key="item.category"
                        class="ring-profile" clip-rule="evenodd" :d="item.path"
                        :class="{ active: activeCategory === item.category }" />
                    </clipPath>
                  </defs>
                  <g class="statement-chart-depth" transform="translate(0 3)" aria-hidden="true" pointer-events="none">
                    <path v-for="item in chartSegments" :key="item.category"
                      class="ring-profile" fill-rule="evenodd" :d="item.path"
                      :class="{ active: activeCategory === item.category }"
                      :fill="`color-mix(in srgb, ${item.color}, #122f63 42%)`" />
                  </g>
                  <path
                    v-for="item in chartSegments"
                    :key="item.category"
                    class="donut-segment ring-profile"
                    :class="{
                      muted: activeCategory && activeCategory !== item.category,
                      active: activeCategory === item.category,
                    }"
                    fill-rule="evenodd"
                    :d="item.path"
                    :fill="`url(#ink-${item.category})`"
                    role="button"
                    tabindex="0"
                    :aria-label="`${categories[item.category]} ${yuan(item.amount_fen)}，占 ${item.percent.toFixed(1)}%`"
                    @pointerenter="showCategoryTooltip($event, item)"
                    @pointermove="showCategoryTooltip($event, item)"
                    @pointerleave="leaveCategory"
                    @focus="activeCategory = item.category"
                    @blur="leaveCategory()"
                    @click="selectSegment($event, item.category)"
                    @keydown.enter="goCategory(item.category, 'expense')"
                    @keydown.space.prevent="goCategory(item.category, 'expense')"
                  />
                  <ChartSurface clip="expense-surface-clip" />
                </svg>
                <div class="donut-hole" aria-live="polite" aria-atomic="true">
                  <div class="statement-center-label">
                    <span :key="inspectedCategory?.category ?? 'total'">{{
                      inspectedCategory
                        ? categories[inspectedCategory.category]
                        : "毛支出"
                    }}</span>
                  </div>
                  <strong
                    :style="{ '--amount-length': yuan(inspectedAmount).length }"
                  >
                    <RollingAmount :value="inspectedAmount" />
                  </strong>
                  <div class="statement-center-share">
                    <small
                      v-if="inspectedCategory"
                      :key="inspectedCategory.category"
                    >
                      {{ inspectedCategory.percent.toFixed(1) }}%
                    </small>
                    <small v-else key="count">{{ chartSegments.length }} 个类别</small>
                  </div>
                </div>
              </div>
              <div class="category-legend statement-legend" aria-label="类别支出明细">
                <button
                  v-for="item in chartSegments"
                  :key="item.category"
                  :style="{ '--part-color': item.color, '--part-width': item.percent + '%' }"
                  :class="{ active: activeCategory === item.category }"
                  @pointerenter="showCategoryTooltip($event, item)"
                  @pointermove="showCategoryTooltip($event, item)"
                  @pointerleave="leaveCategory"
                  @focus="activeCategory = item.category"
                  @blur="activeCategory = null"
                  @click="goCategory(item.category, 'expense')"
                >
                  <i :style="{ background: item.color }"></i
                  ><span
                    >{{ categories[item.category]
                    }}<em v-if="item.category !== 'pending'">{{
                      budgetLabel(budgetByCategory.get(item.category))
                    }}</em></span
                  ><strong>{{ yuan(item.amount_fen) }}</strong
                  ><small>{{ item.percent.toFixed(1) }}%</small
                  ><ChevronRight :size="14" aria-hidden="true" />
                </button>
              </div>
            </div>
            <div v-else class="empty-state">
              <strong>本月还没有支出</strong
              ><span>确认入账后，这里会显示类别分布。</span>
            </div>
            <button
              v-if="chartSegments.length"
              class="text-btn statement-largest"
              @click="goCategory(chartSegments[0].category, 'expense')"
            >
              最大支出 · {{ categories[chartSegments[0].category] }}
              {{ chartSegments[0].percent.toFixed(1) }}%
              <ChevronRight :size="14" />
            </button>
          </section>
          <section class="statement-block income-panel">
            <div class="panel-heading">
              <div>
                <h2>收入构成</h2>
                <p>按已确认账单区分工资、副业及奖金等收入来源</p>
              </div>
            </div>
            <div v-if="incomeSlices.length" class="statement-income-breakdown">
              <div
                v-flow-in-view
                v-reveal="{ type: 'chart' }"
                class="statement-pie-stage"
                @pointerleave="leaveIncome"
              >
                <svg
                  class="statement-income-pie"
                  viewBox="0 0 180 180"
                  role="group"
                  aria-label="收入构成饼图"
                >
                  <defs>
                    <linearGradient
                      v-for="part in incomeSlices"
                      :key="part.key"
                      :id="`income-pie-${part.key}`"
                      gradientUnits="userSpaceOnUse"
                      x1="39"
                      y1="18"
                      x2="126"
                      y2="167"
                    >
                      <stop
                        offset="0"
                        :stop-color="`color-mix(in srgb, ${part.color}, white 26%)`"
                      />
                      <stop offset=".45" :stop-color="part.color" />
                      <stop
                        offset="1"
                        :stop-color="`color-mix(in srgb, ${part.color}, #0c2b69 26%)`"
                      />
                    </linearGradient>
                    <clipPath id="income-surface-clip">
                      <path
                        v-for="part in incomeSlices"
                        :key="part.key"
                        class="statement-income-clip"
                        :class="{ active: activeIncome === part.key, narrow: part.percent < 16 }"
                        :style="{
                          '--slice-x': part.shiftX,
                          '--slice-y': part.shiftY,
                        }"
                        :d="part.path"
                      />
                    </clipPath>
                  </defs>
                  <g
                    class="statement-chart-depth"
                    transform="translate(0 3.5)"
                    aria-hidden="true"
                    pointer-events="none"
                  >
                    <path
                      v-for="part in incomeSlices"
                      :key="part.key"
                      class="statement-income-depth"
                      :class="{ active: activeIncome === part.key }"
                      :style="{ '--slice-x': part.shiftX, '--slice-y': part.shiftY }"
                      :d="part.path"
                      :fill="`color-mix(in srgb, ${part.color}, #15385e 38%)`"
                    />
                  </g>
                  <path
                    v-for="part in incomeSlices"
                    :key="part.key"
                    class="statement-income-slice"
                    :class="{
                      active: activeIncome === part.key,
                      muted: activeIncome && activeIncome !== part.key,
                    }"
                    :style="{ '--slice-x': part.shiftX, '--slice-y': part.shiftY }"
                    :d="part.path"
                    :fill="`url(#income-pie-${part.key})`"
                    role="button"
                    tabindex="0"
                    :aria-label="`${part.label} ${yuan(part.amount_fen)}，占 ${part.shareText}，查看${categories[part.category]}分类明细`"
                    @pointerenter="showIncomeTooltip($event, part)"
                    @pointermove="showIncomeTooltip($event, part)"
                    @pointerleave="leaveIncome"
                    @focus="activeIncome = part.key"
                    @blur="leaveIncome"
                    @click="selectIncome($event, part)"
                    @keydown.enter="goCategory(part.category, 'income')"
                    @keydown.space.prevent="goCategory(part.category, 'income')"
                  />
                  <ChartSurface clip="income-surface-clip" />
                  <g
                    class="statement-income-edges"
                    aria-hidden="true"
                    pointer-events="none"
                  >
                    <path
                      v-for="part in incomeSlices"
                      :key="part.key"
                      class="statement-income-edge"
                      :d="part.divider"
                    />
                  </g>
                  <g
                    v-if="incomeSlices.length === 1"
                    class="statement-income-labels"
                    aria-hidden="true"
                  >
                    <text class="statement-income-center-name" x="90" y="74">
                      {{ incomeSlices[0].label }}
                    </text>
                    <text class="statement-income-center-share" x="90" y="111">
                      {{ incomeSlices[0].shareText }}
                    </text>
                  </g>
                  <g v-else class="statement-income-labels" aria-hidden="true">
                    <template v-for="part in incomeSlices" :key="part.key">
                      <text
                        v-if="part.labelPoint"
                        class="statement-income-slice-share"
                        :class="{ active: activeIncome === part.key }"
                        :style="{
                          '--slice-x': part.shiftX,
                          '--slice-y': part.shiftY,
                        }"
                        :x="part.labelPoint.x"
                        :y="part.labelPoint.y"
                        dominant-baseline="central"
                      >
                        {{ part.shareText }}
                      </text>
                    </template>
                  </g>
                </svg>
              </div>
              <div class="statement-income-legend" aria-label="收入来源明细">
                <button
                  v-for="part in incomeSlices"
                  :key="part.key"
                  :style="{ '--part-color': part.color, '--part-width': part.percent + '%' }"
                  class="statement-income-item"
                  :class="{ active: activeIncome === part.key }"
                  type="button"
                  :aria-label="`${part.label} ${yuan(part.amount_fen)}，占 ${part.shareText}，查看${categories[part.category]}分类明细`"
                  @pointerenter="showIncomeTooltip($event, part)"
                  @pointermove="showIncomeTooltip($event, part)"
                  @pointerleave="leaveIncome"
                  @focus="activeIncome = part.key"
                  @blur="leaveIncome"
                  @click="goCategory(part.category, 'income')"
                >
                  <i :style="{ background: part.color }" aria-hidden="true"></i>
                  <span>{{ part.label }}</span>
                  <strong>{{ yuan(part.amount_fen) }}</strong>
                  <small>{{ part.shareText }}</small>
                  <ChevronRight :size="13" aria-hidden="true" />
                </button>
              </div>
            </div>
            <div v-else class="empty-state">
              <strong>本月没有收入明细</strong
              ><span>收入账单确认后会在这里展示来源。</span>
            </div>
            <p v-if="incomeSlices.length" class="statement-income-total">
              <span>收入合计</span
              ><strong>{{ yuan(report.totals.income_fen) }}</strong>
            </p>
          </section>
        </div>
      </template>
      <div class="statement-bottom budget-only">
        <section class="statement-block budget-panel">
          <div class="panel-heading">
            <div>
              <h2>类别预算</h2>
              <p>按净支出使用额度，退款计入到账月份。</p>
            </div>
            <button class="secondary-btn" @click="openBudget()">
              <Plus :size="16" /> 设置预算
            </button>
          </div>
          <div v-if="!report.budgets.length" class="budget-empty">
            <Wallet :size="22" aria-hidden="true" /><strong
              >本月还没有设置预算</strong
            >
          </div>
          <div v-else class="statement-budgets">
            <div
              v-for="budget in report.budgets"
              :key="budget.category"
              class="statement-budget"
              :data-level="budgetLevel(budget)"
            >
              <button
                class="budget-detail"
                @click="goCategory(budget.category)"
              >
                <strong>{{ categories[budget.category] }}</strong>
                <span class="budget-status"
                  >{{ budgetLabel(budget) }}<ChevronRight :size="13"
                /></span>
                <span class="budget-track" aria-hidden="true"
                  ><i v-if="budget.spent_fen > 0" v-flow-in-view :style="{ width: budgetWidth(budget) + '%' }"></i
                ></span>
                <small
                  >净支出 {{ yuan(budget.spent_fen) }} · 额度
                  {{ yuan(budget.budget_fen) }}</small
                >
              </button>
            </div>
          </div>
        </section>

      </div>
      <MonthlyReminderBanner v-if="!isDemo" :month="month" />
      <div
        v-if="dedupStats && dedupStats.count > 0"
        style="display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;padding:10px 14px;margin-bottom:14px;border-radius:10px;border:1px solid #bbf7d0;background:#f0fdf4;color:#166534;font-size:13px;"
        role="status"
      >
        <span>
          跨源去重已生效：本月已剔除 <strong>{{ dedupStats.count }}</strong> 组跨来源重复/互转，避免重复计账
          <strong>{{ yuan(dedupStats.savedFen) }}</strong>
        </span>
        <RouterLink to="/reconciliation" style="color:#15803d;font-weight:600;">查看对账明细 →</RouterLink>
      </div>
    </template>
  </article>
  <div
    v-if="budgetOpen"
    class="modal-backdrop"
    @click.self="!saving && (budgetOpen = false)"
  >
    <section
      class="edit-dialog budget-dialog"
      role="dialog"
      aria-modal="true"
      aria-label="设置预算"
    >
      <div class="dialog-head">
        <div>
          <h2>设置月度预算</h2>
          <p>{{ month }} · 按类别管理计划金额</p>
        </div>
        <button
          class="icon-btn"
          aria-label="关闭"
          :disabled="saving"
          @click="budgetOpen = false"
        >
          ×
        </button>
      </div>
      <div v-if="budgetError" class="alert error" role="alert">
        {{ budgetError }}
      </div>
      <div class="edit-grid">
        <label
          >类别<select v-model="budgetCategory">
            <option
              v-for="[key, label] in budgetCategoryOptions"
              :key="key"
              :value="key"
            >
              {{ label }}
            </option>
          </select></label
        ><label
          >预算金额（元）<input
            v-model="budgetAmount"
            inputmode="decimal"
            placeholder="如 800.00"
        /></label>
      </div>
      <div class="dialog-actions">
        <button
          class="secondary-btn"
          :disabled="saving"
          @click="budgetOpen = false"
        >
          取消</button
        ><button class="primary-btn" :disabled="saving" @click="saveBudget">
          {{ saving ? "保存中…" : "保存预算" }}
        </button>
      </div>
    </section>
  </div>
  <Teleport to="body">
    <div
      v-if="tooltip"
      class="chart-cursor-tooltip report-tooltip"
      :style="{ left: `${tooltip.x}px`, top: `${tooltip.y}px` }"
      role="status"
    >
      <div class="cursor-tooltip-title">
        <i :style="{ background: tooltip.color }"></i
        ><strong>{{ tooltip.title }}</strong>
      </div>
      <div
        v-for="row in tooltip.rows"
        :key="row.label"
        class="cursor-tooltip-row"
      >
        <span>{{ row.label }}</span
        ><strong>{{ row.value }}</strong>
      </div>
    </div>
  </Teleport>
</template>
