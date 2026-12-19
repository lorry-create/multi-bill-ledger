<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref } from "vue";
import { api } from "../api";
import type { Source, Transaction } from "../api";
import { listAccounts, type AccountItem } from "../api/accounts";
import { relationLabels, type ManualReconciliationInput, type ReconciliationRelationType } from "../api/reconciliation";
import { dateTime, flows, sources, toLocalInput, yuan } from "../format";
import { errorText } from "../session";

const props = defineProps<{ initialMonth: string; busy: boolean; disabled: boolean }>();
const emit = defineEmits<{ confirm: [payload: ManualReconciliationInput] }>();
const pageSize = 10;
const period = props.initialMonth || new Date().toLocaleDateString("sv-SE", { timeZone: "Asia/Shanghai" }).slice(0, 7);
const [year, month] = period.split("-").map(Number);
const filters = reactive({
  date_from: `${period}-01`,
  date_to: `${period}-${new Date(year, month, 0).getDate()}`,
  source: "" as Source | "",
  account_id: "",
});
let applied = { ...filters };
let request = 0;
let mounted = true;
onUnmounted(() => { mounted = false; request++; });
const accounts = ref<AccountItem[]>([]);
const accountsUnavailable = ref(false);
const rows = ref<Transaction[]>([]);
const page = ref(1);
const total = ref(0);
const loading = ref(false);
const error = ref("");
const primary = ref<Transaction | null>(null);
const secondary = ref<Transaction | null>(null);
const relation = ref<ReconciliationRelationType>("r1_same_expense");
const note = ref("");
const block = computed(() => props.busy || props.disabled);
const pageCount = computed(() => Math.max(1, Math.ceil(total.value / pageSize)));

async function loadPage(number: number) {
  const sequence = ++request;
  loading.value = true;
  error.value = "";
  rows.value = [];
  try {
    const result = await api.listTransactions({ query: {
      date_from: applied.date_from || undefined,
      date_to: applied.date_to || undefined,
      source: applied.source || undefined,
      account_id: applied.account_id || undefined,
      page: number,
      page_size: pageSize,
    } });
    if (sequence !== request) return;
    total.value = result.total;
    if (number > pageCount.value) {
      await loadPage(pageCount.value);
      return;
    }
    rows.value = result.items;
    page.value = number;
  } catch (e) {
    if (sequence !== request) return;
    error.value = errorText(e);
    total.value = 0;
  } finally {
    if (sequence === request) loading.value = false;
  }
}

function search() {
  if (block.value) return;
  if (filters.date_from && filters.date_to && filters.date_from > filters.date_to) {
    error.value = "开始日期不能晚于结束日期。";
    return;
  }
  applied = { ...filters };
  void loadPage(1);
}

onMounted(() => {
  void loadPage(1);
  void listAccounts().then((result) => {
    if (mounted) accounts.value = result.items;
  }).catch((e) => {
    if (!mounted) return;
    errorText(e);
    accountsUnavailable.value = true;
  });
});

function sourceAndAccount(txn: Transaction) {
  const account = accounts.value.find((item) => item.id === txn.account_id);
  return [sources[txn.source], account?.alias, account?.card_last4 ? `尾号 ${account.card_last4}` : ""]
    .filter(Boolean).join(" · ");
}
function displayTime(txn: Transaction) {
  return txn.time_precision === "date" ? toLocalInput(txn.occurred_at).slice(0, 10) : dateTime(txn.occurred_at);
}
function linked(txn: Transaction) {
  return !!(txn.reconciliation_link_id || txn.reconciliation_status);
}
function choose(txn: Transaction, side: "primary" | "secondary") {
  if (block.value || linked(txn)) return;
  const other = side === "primary" ? secondary : primary;
  if (other.value?.id === txn.id) return;
  const target = side === "primary" ? primary : secondary;
  target.value = txn;
}

const selected = computed(() => [
  { label: "主记录", txn: primary.value, excluded: relation.value === "r3_internal_transfer" },
  { label: "从记录", txn: secondary.value, excluded: true },
]);
const preview = computed(() => {
  if (!primary.value || !secondary.value) return [];
  const months = new Map<string, { month: string; net: number; income: number }>();
  for (const row of selected.value) {
    if (!row.txn) continue;
    const period = toLocalInput(row.txn.occurred_at).slice(0, 7);
    const totals = months.get(period) ?? { month: period, net: 0, income: 0 };
    months.set(period, totals);
    if (!row.excluded) continue;
    const { flow_type, amount_fen } = row.txn;
    if (flow_type === "expense") totals.net -= amount_fen;
    if (flow_type === "refund") totals.net += amount_fen;
    if (flow_type === "income") totals.income -= amount_fen;
  }
  return [...months.values()].sort((a, b) => a.month.localeCompare(b.month));
});
const signed = (amount: number) => `${amount > 0 ? "+" : ""}${yuan(amount)}`;

function confirm() {
  const a = primary.value;
  const b = secondary.value;
  if (block.value || !a || !b || a.id === b.id) return;
  emit("confirm", {
    primary_txn_id: a.id,
    secondary_txn_id: b.id,
    expected_versions: { primary: a.version, secondary: b.version },
    relation_type: relation.value,
    note: note.value.trim() || undefined,
  });
}
</script>

<template>
  <section class="manual-picker" aria-labelledby="manual-picker-title">
    <h2 id="manual-picker-title">从账单选择要关联的两笔交易</h2>
    <form class="manual-filters" @submit.prevent="search">
      <label>开始日期<input v-model="filters.date_from" type="date" :disabled="block" /></label>
      <label>结束日期<input v-model="filters.date_to" type="date" :disabled="block" /></label>
      <label>来源
        <select v-model="filters.source" :disabled="block">
          <option value="">全部来源</option>
          <option v-for="(label, key) in sources" :key="key" :value="key">{{ label }}</option>
        </select>
      </label>
      <label>银行卡账户
        <select v-model="filters.account_id" :disabled="block || accountsUnavailable">
          <option value="">全部账户</option>
          <option v-for="account in accounts" :key="account.id" :value="account.id">
            {{ account.alias }}{{ account.card_last4 ? ` · 尾号 ${account.card_last4}` : "" }}
          </option>
        </select>
      </label>
      <button type="submit" class="secondary-btn" :disabled="block || loading">筛选账单</button>
    </form>
    <p v-if="accountsUnavailable" class="muted" role="status">账户列表暂不可用，可按日期和来源筛选。</p>
    <p v-if="error" class="form-error" role="alert">{{ error }}</p>
    <p v-else-if="loading" class="muted" role="status">正在读取账单…</p>
    <p v-else-if="!rows.length" class="muted" role="status">当前筛选没有已确认的账单。</p>
    <ul v-else class="manual-results" aria-label="可选账单">
      <li v-for="txn in rows" :key="txn.id">
        <div>
          <strong>{{ txn.merchant }}</strong>
          <span class="muted">{{ sourceAndAccount(txn) }} · {{ displayTime(txn) }}</span>
          <span v-if="txn.description" class="muted">{{ txn.description }}</span>
        </div>
        <strong>{{ flows[txn.flow_type] }} {{ yuan(txn.amount_fen) }}</strong>
        <div class="manual-actions">
          <span v-if="linked(txn)" class="muted">已关联 · 撤销后可重选</span>
          <template v-else>
            <button type="button" class="secondary-btn" :disabled="block || secondary?.id === txn.id"
              :aria-pressed="primary?.id === txn.id" @click="choose(txn, 'primary')">设为主记录</button>
            <button type="button" class="secondary-btn" :disabled="block || primary?.id === txn.id"
              :aria-pressed="secondary?.id === txn.id" @click="choose(txn, 'secondary')">设为从记录</button>
          </template>
        </div>
      </li>
    </ul>
    <nav v-if="pageCount > 1 && !error" class="manual-actions pager" aria-label="账单分页">
      <button type="button" class="secondary-btn" :disabled="block || loading || page <= 1" @click="loadPage(page - 1)">上一页</button>
      <span class="muted">{{ page }} / {{ pageCount }} 页</span>
      <button type="button" class="secondary-btn" :disabled="block || loading || page >= pageCount" @click="loadPage(page + 1)">下一页</button>
    </nav>
    <div class="manual-picks" aria-label="已选择的账单">
      <div v-for="row in selected" :key="row.label">
        <span class="muted">{{ row.label }}</span>
        <template v-if="row.txn">
          <strong>{{ row.txn.merchant }} · {{ flows[row.txn.flow_type] }} {{ yuan(row.txn.amount_fen) }}</strong>
          <span class="muted">{{ sourceAndAccount(row.txn) }} · {{ displayTime(row.txn) }}</span>
          <span v-if="preview.length">{{ row.excluded ? "将排除出月报统计" : "保留原有统计口径" }}</span>
          <button type="button" class="text-btn" :disabled="block"
            @click="row.label === '主记录' ? primary = null : secondary = null">清除{{ row.label }}</button>
        </template>
        <span v-else>尚未选择</span>
      </div>
    </div>
    <div class="manual-filters">
      <label>关联类型
        <select v-model="relation" :disabled="block">
          <option v-for="(label, key) in relationLabels" :key="key" :value="key">{{ label }}</option>
        </select>
      </label>
      <label class="manual-note">备注（可选）<input v-model="note" type="text" maxlength="200" :disabled="block" /></label>
    </div>
    <section v-if="preview.length" class="manual-impact" aria-label="所选交易的月报调整预览">
      <strong>所选交易的月报调整</strong>
      <p v-for="item in preview" :key="item.month">
        {{ item.month }} · 净支出 {{ signed(item.net) }} · 收入 {{ signed(item.income) }}
      </p>
    </section>
    <button type="button" class="primary-btn" :disabled="block || !primary || !secondary" @click="confirm">
      {{ busy ? "关联中…" : "确认手动关联" }}
    </button>
  </section>
</template>

<style scoped>
.manual-picker {
  display: grid;
  justify-items: start;
  gap: 14px;
  padding: 16px;
  margin-bottom: 16px;
  border: 1px solid var(--line, #e2e8f0);
  border-radius: 12px;
  background: var(--surface, #fff);
}
.manual-picker h2 { margin: 0; font-size: 1.05rem; }
.manual-picker p { margin: 0; }
.manual-filters, .manual-actions { display: flex; flex-wrap: wrap; gap: 8px; align-items: end; }
.manual-filters label, .manual-picks > div, .manual-results li > div:first-child { display: grid; gap: 4px; min-width: 0; }
.manual-filters input, .manual-filters select {
  min-width: 0;
  padding: 6px 8px;
  border: 1px solid var(--line, #cbd5e1);
  border-radius: 6px;
  background: var(--surface, #fff);
  color: inherit;
}
.manual-results, .manual-picks { width: 100%; }
.manual-results { list-style: none; padding: 0; margin: 0; }
.manual-results li {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 8px 16px;
  padding: 10px 0;
  border-block-start: 1px solid var(--line, #e2e8f0);
  overflow-wrap: anywhere;
}
.manual-results li > div:first-child { flex: 1 1 13rem; }
.manual-actions button[aria-pressed="true"] { border-color: var(--accent, #2563eb); color: var(--accent, #2563eb); }
.manual-picks { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 15rem), 1fr)); gap: 10px; }
.manual-picks > div, .manual-impact { padding: 10px; border-radius: 8px; background: var(--surface-subtle, #f8fafc); }
.manual-picks button { justify-self: start; }
.manual-note { min-width: min(18rem, 100%); }
</style>
