<script setup lang="ts">
import { computed } from "vue";
import type { ReconciliationImpact } from "../api/reconciliation";

const props = defineProps<{ impact: ReconciliationImpact }>();
const rows = computed(() => [
  { key: "net", label: "净支出", amount: props.impact.net_expense },
  { key: "income", label: "收入", amount: props.impact.income },
]);
const wholeYuan = new Intl.NumberFormat("zh-CN");

function formatAmount(fen: number, forceSign = false): string {
  // The page only passes validated safe-integer fen. Format cents exactly,
  // even at Number.MAX_SAFE_INTEGER, without recomputing any accounting total.
  const magnitude = BigInt(Math.abs(fen));
  const sign = fen < 0 ? "−" : forceSign && fen > 0 ? "+" : "";
  return sign + "¥" + wholeYuan.format(magnitude / 100n) + "." + String(magnitude % 100n).padStart(2, "0");
}

function effectText(key: string, label: string, delta: number): string {
  if (delta === 0) return `本月${label}不变`;
  const relation = props.impact.relation_type;
  if (key === "net" && relation === "r1_same_expense" && delta < 0)
    return "移除重复消费，不是省钱";
  if (key === "net" && relation === "r4_refund_dedupe" && delta > 0)
    return "移除重复退款抵扣，不是新消费";
  return `本月${label}${delta > 0 ? "调增" : "调减"}`;
}
</script>

<template>
  <p class="impact-intro" role="status">
    {{ impact.month }} · 仅预览本月，尚未修改账本。
  </p>
  <dl class="impact-rows">
    <div v-for="{ key, label, amount } in rows" :key="key" class="impact-row">
      <dt>{{ label }}</dt>
      <dd class="impact-numbers"><span>当前</span><strong>{{ formatAmount(amount.before_fen) }}</strong></dd>
      <dd class="impact-numbers"><span>调整</span><strong>{{ formatAmount(amount.delta_fen, true) }}</strong></dd>
      <dd class="impact-numbers"><span>确认后</span><strong>{{ formatAmount(amount.after_fen) }}</strong></dd>
      <dd class="impact-explanation">{{ effectText(key, label, amount.delta_fen) }}</dd>
    </div>
  </dl>
</template>

<style scoped>
.impact-intro {
  margin: 0 0 8px;
  color: var(--muted);
}
.impact-rows {
  display: grid;
  gap: 8px;
  margin: 0;
}
.impact-row {
  display: grid;
  grid-template-columns: minmax(4em, .7fr) repeat(3, minmax(0, 1fr));
  align-items: start;
  gap: 4px 12px;
  border-radius: 8px;
  padding: 8px;
  background: var(--surface, #fff);
}
.impact-row dt {
  font-weight: 700;
}
.impact-row dd {
  margin: 0;
}
.impact-numbers {
  display: grid;
  gap: 2px;
  min-width: 0;
  font-variant-numeric: tabular-nums;
  overflow-wrap: anywhere;
}
.impact-numbers > span, .impact-explanation {
  color: var(--muted);
  font-size: 0.85rem;
}
.impact-explanation {
  grid-column: 2 / -1;
}
@media (max-width: 540px) {
  .impact-row {
    grid-template-columns: minmax(0, 1fr);
  }
  .impact-numbers {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: 10px;
  }
  .impact-numbers > :first-child {
    flex: 0 0 auto;
  }
  .impact-explanation {
    grid-column: 1;
  }
}
</style>
