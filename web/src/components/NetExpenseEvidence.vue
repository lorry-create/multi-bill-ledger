<script setup lang="ts">
import { computed, nextTick, ref, watch } from "vue";
import type { MonthlyReport, NetExpenseEvidenceSide } from "../api";
import { relationLabels } from "../api/reconciliation";
import { flows, sources, yuan } from "../format";

const props = defineProps<{
  month: string;
  finalFen: number;
  evidence?: MonthlyReport["net_expense_evidence"];
  unavailableReason?: string | null;
}>();

const dispositions: Record<NetExpenseEvidenceSide["disposition"], string> = {
  retained: "计入本月账目",
  excluded: "不计入 · 仅保留原始记录",
  outside_month: "其他账期 · 不计入本月",
  already_accounted: "已在另一组排除 · 此处不重复调整",
};
function validSide(side: NetExpenseEvidenceSide) {
  if (!side || !Object.hasOwn(dispositions, side.disposition) || !Number.isSafeInteger(side.delta_fen)) return false;
  if (side.disposition === "outside_month") return side.delta_fen === 0;
  return !!side.source && Object.hasOwn(sources, side.source) &&
    !!side.flow_type && Object.hasOwn(flows, side.flow_type) &&
    typeof side.date === "string" && side.date.slice(0, 7) === props.month &&
    /^\d{4}-\d{2}-\d{2}$/.test(side.date) && Number.isSafeInteger(side.amount_fen);
}

const snapshot = computed(() => {
  const data = props.evidence;
  if (!data || !Number.isSafeInteger(data.raw_net_expense_fen) ||
      !Number.isSafeInteger(data.adjustment_fen) || !Number.isSafeInteger(data.final_net_expense_fen) ||
      data.final_net_expense_fen !== props.finalFen || !Array.isArray(data.adjustments)) return null;
  if (!data.adjustments.every((item) => !!item && Object.hasOwn(relationLabels, item.relation_type) &&
      typeof item.link_id === "string" && Number.isSafeInteger(item.adjustment_fen) &&
      validSide(item.primary) && validSide(item.secondary))) return null;
  return data;
});
type Adjustment = NonNullable<MonthlyReport["net_expense_evidence"]>["adjustments"][number];
type BridgeStage = { key: string; title: string; from: number; to: number; amount: number; item?: Adjustment; index: number };

const selected = ref<string | null>(null);
const evidenceDetails = ref<HTMLDetailsElement | null>(null);
const evidenceOpen = ref(false);
const showLongList = ref(false);
const textLimit = 8;

// Compose positions only. Never derive a displayed total or substitute for
// the monthly report. An unclosed or unrepresentable path has no chart.
const bridge = computed(() => {
  const data = snapshot.value;
  if (!data) return null;
  let position = data.raw_net_expense_fen;
  let low = Math.min(0, position);
  let high = Math.max(0, position);
  let totalDelta = 0;
  const ids = new Set<string>();
  const stages: BridgeStage[] = [
    { key: "raw", title: "对账修正前", from: 0, to: position, amount: position, index: -1 },
  ];
  for (const [index, item] of data.adjustments.entries()) {
    const amount = item.adjustment_fen; // Server-signed effect for this relation.
    const to = position + amount;
    const sides = item.primary.delta_fen + item.secondary.delta_fen;
    totalDelta += amount;
    if (!item.link_id || ids.has(item.link_id) || !Number.isSafeInteger(totalDelta) ||
        !Number.isSafeInteger(to) || !Number.isSafeInteger(sides) || sides !== amount) return null;
    ids.add(item.link_id);
    stages.push({ key: "delta-" + item.link_id, title: relationLabels[item.relation_type], from: position, to, amount, item, index });
    low = Math.min(low, to);
    high = Math.max(high, to);
    position = to;
  }
  const span = high - low;
  if (!Number.isSafeInteger(span) || totalDelta !== data.adjustment_fen || position !== data.final_net_expense_fen) return null;
  stages.push({ key: "final", title: "最终净支出", from: 0, to: data.final_net_expense_fen, amount: data.final_net_expense_fen, index: -1 });
  const pct = (n: number) => span === 0 ? "50%" : ((n - low) / span * 100).toFixed(5) + "%";
  const valueZero = pct(0);
  const rows = stages.map((stage) => ({
    ...stage,
    direction: !stage.item ? "total" : stage.amount === 0 ? "flat" : stage.amount > 0 ? "up" : "down",
    left: pct(Math.min(stage.from, stage.to)),
    right: pct(Math.max(stage.from, stage.to)),
    end: pct(stage.to),
  }));
  return { rows, valueZero, textOnly: data.adjustments.length > textLimit };
});

watch(() => props.evidence, () => {
  selected.value = null;
  showLongList.value = false;
  evidenceOpen.value = false;
  if (evidenceDetails.value) evidenceDetails.value.open = false;
});
function evidenceId(index: number) {
  return "net-evidence-pair-" + index;
}
function onEvidenceToggle() {
  evidenceOpen.value = !!evidenceDetails.value?.open;
  if (!evidenceOpen.value) selected.value = null;
}
async function openStep(item: Adjustment, index: number) {
  if (!evidenceDetails.value) return;
  selected.value = item.link_id;
  evidenceDetails.value.open = true;
  evidenceOpen.value = true;
  await nextTick();
  if (selected.value !== item.link_id || !evidenceOpen.value) return;
  const current = document.getElementById(evidenceId(index));
  current?.focus({ preventScroll: true });
  current?.scrollIntoView({ block: "nearest" });
}
function cause(item: Adjustment) {
  const fen = item.adjustment_fen;
  if (!fen) return "本次不改变净支出。";
  const amount = yuan(Math.abs(fen));
  if (item.relation_type === "r4_refund_dedupe" && fen > 0)
    return "移除重复抵扣，净支出调增 " + amount + "（不是新消费）";
  if (item.relation_type === "r1_same_expense" && fen < 0)
    return "移除重复消费，统计少计 " + amount + "（不是省钱）";
  return "按这组已确认对账，本月净支出" + (fen > 0 ? "调增 " : "调减 ") + amount + "。";
}

function signed(fen: number) {
  return fen === 0 ? "无变化" : (fen > 0 ? "+" : "−") + yuan(Math.abs(fen));
}
function reviewQuery(link?: string) {
  return {
    month: props.month,
    status: "confirmed",
    link: link && /^[A-Za-z0-9_-]{1,128}$/.test(link) ? link : undefined,
  };
}
</script>

<template>
  <section v-if="snapshot && bridge" class="net-evidence" aria-labelledby="net-evidence-heading">
    <header>
      <h2 id="net-evidence-heading">净支出怎么算的</h2>
      <p>只用已入账记录与已确认的对账关系。待核查的候选不会改变金额。</p>
    </header>
    <dl class="evidence-totals">
      <div>
        <dt>对账修正前净支出</dt>
        <dd>{{ yuan(snapshot.raw_net_expense_fen) }}</dd>
        <small>已按账面扣除退款，未排除跨来源重复</small>
      </div>
      <div>
        <dt>本月已确认调整</dt>
        <dd>{{ signed(snapshot.adjustment_fen) }}</dd>
        <small>排除重复消费会减少，排除重复退款可能增加</small>
      </div>
      <div class="final">
        <dt>最终净支出</dt>
        <dd>{{ yuan(finalFen) }}</dd>
        <small>与本月月报和 PDF 同口径</small>
      </div>
    </dl>
    <figure v-if="snapshot.adjustments.length" class="bridge">
      <figcaption>
        <strong>净支出纠偏瀑布</strong>
        <small>从原始净额开始，依次显示已确认的增减。选择一个台阶查看两来源证据。</small>
      </figcaption>
      <p v-if="bridge.textOnly" class="subtle">调整较多，改用有符号的列表展示，金额不变。</p>
      <button v-if="bridge.textOnly" class="text-btn" type="button" :aria-expanded="showLongList"
        aria-controls="net-evidence-steps" @click="showLongList = !showLongList">
        {{ showLongList ? "收起调整台阶" : "查看全部 " + snapshot.adjustments.length + " 个调整台阶" }}
      </button>
      <ol v-show="!bridge.textOnly || showLongList" id="net-evidence-steps" class="bridge-steps"
        :class="{ 'text-only': bridge.textOnly }" aria-label="原始净额、逐组确认调整、最终净支出">
        <li v-for="(row, stageIndex) in bridge.rows" :key="row.key" :data-direction="row.direction">
          <component :is="row.item ? 'button' : 'div'" class="bridge-step"
            :type="row.item ? 'button' : undefined"
            :aria-current="row.item && selected === row.item.link_id ? 'step' : undefined"
            :aria-label="row.item ? row.title + '，' + signed(row.amount) + '，查看本组证据' : undefined"
            :aria-controls="row.item ? evidenceId(row.index) : undefined"
            :aria-expanded="row.item ? evidenceOpen && (!selected || selected === row.item.link_id) : undefined"
            @click="row.item && openStep(row.item, row.index)">
            <span class="bridge-caption">
              <span>{{ row.item ? (row.index + 1) + ' · ' : '' }}{{ row.title }}</span>
              <strong>{{ row.item ? signed(row.amount) : yuan(row.amount) }}</strong>
            </span>
            <span v-if="!bridge.textOnly" class="bridge-rail" aria-hidden="true"
              :style="{ '--zero': bridge.valueZero, '--low': row.left, '--high': row.right, '--end': row.end }">
              <span class="bridge-axis"></span>
              <span v-if="stageIndex < bridge.rows.length - 1" class="bridge-connector"></span>
              <span class="bridge-bar" :class="{ 'bridge-dot': row.from === row.to }"></span>
            </span>
          </component>
        </li>
      </ol>
    </figure>
    <p v-if="!snapshot.adjustments.length">本月暂无已确认的对账调整。</p>
    <details v-else ref="evidenceDetails" class="adjustments" @toggle="onEvidenceToggle">
      <summary>查看 {{ snapshot.adjustments.length }} 组已确认调整</summary>
      <button v-if="selected" class="text-btn" type="button" @click="selected = null">查看全部分组证据</button>
      <ol>
        <li v-for="(item, index) in snapshot.adjustments" v-show="!selected || selected === item.link_id"
          :id="evidenceId(index)" :key="item.link_id" :class="{ highlighted: selected === item.link_id }" tabindex="-1">
          <div class="adjustment-heading">
            <h3>{{ relationLabels[item.relation_type] }}</h3>
            <strong>{{ signed(item.adjustment_fen) }}</strong>
          </div>
          <p class="subtle">{{ cause(item) }}</p>
          <p v-if="item.relation_type === 'r3_internal_transfer'" class="subtle">
            本人账户间的划转或还款不是新消费，不代表省下了这笔钱。
          </p>
          <div class="evidence-pair">
            <div v-for="(side, index) in [item.primary, item.secondary]" :key="index" class="evidence-side">
              <small>{{ index === 0 ? "主记录" : "关联记录" }}</small>
              <template v-if="side.disposition !== 'outside_month'">
                <strong>{{ side.source ? sources[side.source] : "" }} · {{ side.flow_type ? flows[side.flow_type] : "" }}</strong>
                <span v-if="typeof side.amount_fen === 'number'">{{ side.date }} · {{ yuan(side.amount_fen) }}</span>
              </template>
              <span>{{ dispositions[side.disposition] }}</span>
              <span v-if="side.disposition !== 'outside_month'">净支出调整：{{ signed(side.delta_fen) }}</span>
            </div>
          </div>
          <RouterLink :to="{ path: '/reconciliation', query: reviewQuery(item.link_id) }">去对账页核查</RouterLink>
        </li>
      </ol>
    </details>
  </section>
  <section v-else-if="evidence !== undefined || unavailableReason" class="net-evidence unavailable"
    aria-label="净支出证据不可用">
    <h2>暂无法展示净支出拆解</h2>
    <p v-if="unavailableReason === 'excluded_data_unreadable'">
      已排除的记录中有数据无法读取，本月净支出仍按可核对记录统计，暂无法展示完整对账拆解。
    </p>
    <p v-else>拆解数据不完整或金额不一致，无法绘制纠偏瀑布。请以本月月报的净支出为准。</p>
  </section>
</template>

<style scoped>
.net-evidence {
  border: 1px solid #cfdeed;
  border-radius: 16px;
  background: white;
  padding: clamp(1rem, 2.8vw, 1.55rem);
  margin-block: 0 1rem;
  color: #16304b;
}
.net-evidence h2 { margin: 0 0 .3rem; font-size: 1.15rem; }
.net-evidence p, .net-evidence small { color: #48617b; margin: .3rem 0; line-height: 1.55; }
.evidence-totals, .evidence-pair { display: grid; gap: .75rem; }
.evidence-totals { grid-template-columns: repeat(auto-fit, minmax(min(100%, 170px), 1fr)); margin-block: 1rem; }
.evidence-totals div, .evidence-side { padding: .8rem; border-radius: 10px; background: #f4f8fc; min-width: 0; }
.evidence-totals .final { background: #e9f3ff; }
dt { font-size: .85rem; font-weight: 650; }
dd { margin: .25rem 0; font-size: 1.35rem; font-weight: 700; overflow-wrap: anywhere; font-variant-numeric: tabular-nums; }
.adjustments summary { cursor: pointer; font-weight: 650; }
.adjustments ol { padding-left: 0; list-style: none; }
.adjustments li { margin-top: .75rem; border-top: 1px solid #dce7f4; padding-block: .75rem 0; }
.adjustment-heading { display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between; gap: .4rem; }
.adjustment-heading h3 { font-size: .95rem; margin: 0; }
.evidence-pair { grid-template-columns: repeat(auto-fit, minmax(min(100%, 200px), 1fr)); margin-block: .55rem; }
.evidence-side { display: grid; gap: .2rem; overflow-wrap: anywhere; font-size: .87rem; }
.net-evidence a { color: #145ca3; font-weight: 600; }

.bridge { margin: 0 0 1rem; padding: .85rem; border: 1px solid #dce7f4; border-radius: 12px; background: #f8fbff; min-width: 0; }
.bridge figcaption strong, .bridge figcaption small { display: block; }
.bridge-steps { position: relative; padding: 0; margin: .65rem 0 0; list-style: none; }
.bridge-step { width: 100%; display: grid; grid-template-columns: minmax(0, 1.2fr) minmax(0, 1.8fr); gap: .6rem; align-items: stretch;
  min-height: 2.8rem; padding: 0 .35rem; background: transparent; border: 0; border-radius: 7px; color: inherit; text-align: left; font: inherit; }
button.bridge-step { cursor: pointer; }
button.bridge-step:hover, button.bridge-step[aria-current="step"] { background: #eaf3ff; }
button.bridge-step:focus-visible, .adjustments li[tabindex]:focus-visible { outline: 2px solid #1760ac; outline-offset: 2px; }
.bridge-caption { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: .25rem .6rem;
  font-size: .86rem; padding: .4rem 0; overflow-wrap: anywhere; min-width: 0; }
.bridge-caption strong { font-variant-numeric: tabular-nums; }
.bridge-rail { position: relative; display: block; min-height: 1.25rem; }
.bridge-axis, .bridge-connector, .bridge-bar { position: absolute; display: block; }
.bridge-axis { inset-block: 0; left: var(--zero); width: 1px; background: #9eb5cd; }
.bridge-connector { top: 50%; height: 100%; left: var(--end); border-left: 1px dashed #6d89a6; }
.bridge-bar { left: var(--low); width: calc(var(--high) - var(--low)); top: calc(50% - .32rem); height: .64rem; border-radius: .18rem; background: #245683; }
[data-direction="up"] .bridge-bar { background: #a25515; }
[data-direction="down"] .bridge-bar { background: #2d6aab; }
.bridge-bar.bridge-dot { left: clamp(0%, calc(var(--low) - .2rem), calc(100% - .4rem)); width: .4rem; background: #526e89; }
.text-only .bridge-step { grid-template-columns: 1fr; min-height: 2.2rem; }
.text-only li + li { border-top: 1px solid #dce7f4; }
.adjustments li.highlighted { border-top-color: #5284c3; }
@media (max-width: 520px) {
  .bridge { padding: .65rem; }
  .bridge-step { grid-template-columns: minmax(0, 1fr); gap: 0; padding: .18rem .25rem; }
  .bridge-connector { display: none; }
  .bridge-rail { min-height: .88rem; }
}
</style>
