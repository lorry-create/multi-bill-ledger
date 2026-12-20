<script setup lang="ts">
import { computed, ref } from "vue";
import type { AssistantChart } from "../../api/client.generated";
import { yuan } from "../../format";
import { barsFromFen } from "../../assistant/bars";

const { chart } = defineProps<{ chart: AssistantChart }>();
const active = ref(-1);
const palette = ["#236449", "#b8763e", "#346e87", "#7c547a", "#647549", "#845543", "#516f96", "#5c6a56", "#5a586b", "#828778"];
const values = computed(() => chart.points.map(point => point.value_fen));
const bars = computed(() => barsFromFen(values.value));
const metricCaption: Record<AssistantChart["metric"], string> = {
  net_expense: "净支出", gross_expense: "毛支出", refund: "退款", income: "收入",
  balance: "收支差额", expense_amount: "单笔支出",
};
const range = computed(() => {
  const min = Math.min(0, ...values.value);
  const max = Math.max(0, ...values.value);
  return { min, span: Math.max(1, max - min) };
});
const y = (value: number) => 124 - ((value - range.value.min) / range.value.span) * 102;
const points = computed(() => chart.points.map((point, index) => ({
  ...point, x: 28 + index * 300 / Math.max(1, chart.points.length - 1), y: y(point.value_fen),
})));
const pie = computed(() => {
  const total = values.value.reduce((sum, value) => sum + value, 0);
  let offset = 0;
  return values.value.map(value => {
    const length = total ? value / total * 100 : 0;
    const start = offset;
    offset += length;
    return { start, length };
  });
});
const line = computed(() => points.value.map(point => point.x + "," + point.y).join(" "));
const chosen = computed(() => chart.points[active.value]);
</script>

<template>
  <figure class="assistant-chart" aria-label="账单图表">
    <figcaption><strong>{{ chart.title }}</strong><small>{{ chart.period.start_month }}<template v-if="chart.period.end_month !== chart.period.start_month"> 至 {{ chart.period.end_month }}</template> · {{ metricCaption[chart.metric] }}（元）</small></figcaption>
    <svg v-if="chart.kind === 'donut'" class="ring" viewBox="0 0 340 150" aria-hidden="true">
      <circle cx="170" cy="75" r="53" fill="none" stroke="#e6efe9" stroke-width="25"/>
      <circle v-for="(arc, i) in pie" :key="i" cx="170" cy="75" r="53" fill="none" pathLength="100"
        transform="rotate(-90 170 75)" :stroke="palette[i]" :stroke-width="active === i ? 30 : 25"
        :stroke-dasharray="arc.length + ' 100'" :stroke-dashoffset="-arc.start"
        @pointerenter="active = i" @click="active = i"/>
    </svg>
    <svg v-else-if="chart.kind === 'line'" viewBox="0 0 350 144" aria-hidden="true">
      <line x1="18" x2="335" :y1="y(0)" :y2="y(0)" stroke="#9ca69f"/>
      <polyline :points="line" fill="none" stroke="#236449" stroke-width="3" stroke-linejoin="round"/>
      <circle v-for="(point, i) in points" :key="point.key" :cx="point.x" :cy="point.y" :r="active === i ? 6 : 3"
        :fill="active === i ? '#a76532' : '#236449'" @pointerenter="active = i" @click="active = i"/>
    </svg>
    <template v-else>
      <ul v-if="bars" class="bars" aria-label="柱状图数值">
        <li v-for="(point, i) in chart.points" :key="point.key" class="bar-row">
          <div class="bar-value"><span>{{ point.label }}</span><strong>{{ yuan(point.value_fen) }}</strong></div>
          <div class="bar-track" aria-hidden="true">
            <i class="zero" :style="{ left: bars.zero + '%' }"/>
            <i v-if="bars.marks[i] && bars.marks[i]!.sign !== 'zero'" class="bar" :class="bars.marks[i]!.sign"
              :style="{ left: bars.marks[i]!.left + '%', width: bars.marks[i]!.width + '%' }"/>
          </div>
        </li>
      </ul>
      <p v-if="!bars" class="bar-help">没有可绘制的金额，未生成柱状图。</p>
      <p v-else-if="bars.allZero" class="bar-help">以上数值均为 0 元，因此只显示零基线。</p>
      <p v-else class="bar-help">每行以同一 0 元基线计算，负值向左、正值向右。</p>
    </template>
    <p v-if="chart.kind !== 'bar' && chosen" class="chart-picked" aria-live="polite">{{ chosen.label }} · {{ yuan(chosen.value_fen) }}</p>
    <details v-if="chart.kind !== 'bar'" :open="chart.kind === 'donut'">
      <summary>查看数值</summary>
      <ul>
        <li v-for="(point, i) in chart.points" :key="point.key">
          <button type="button" :aria-pressed="active === i" @focus="active = i" @click="active = i">
            <i :style="{ background: palette[i % palette.length] }" aria-hidden="true"/><span>{{ point.label }}</span>
            <strong>{{ yuan(point.value_fen) }}</strong>
            <small v-if="chart.kind === 'donut'">{{ pie[i]!.length.toFixed(1) }}%</small>
          </button>
        </li>
      </ul>
    </details>
  </figure>
</template>

<style scoped>
.assistant-chart{margin:.7rem 0 0;border:1px solid #dbe8df;border-radius:14px;padding:12px;background:#fff;color:#243a30}
figcaption{display:grid;gap:3px}small{color:#55675d}svg{display:block;width:100%;max-height:155px;margin:4px 0}
.ring{max-height:130px}.bars{display:grid;gap:10px;margin:10px 0}
.bar-value{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,max-content);gap:6px;align-items:start;font-size:12px;margin-bottom:4px}
.bar-value span,.bar-value strong{overflow-wrap:anywhere}.bar-value strong{text-align:right;font-variant-numeric:tabular-nums;white-space:normal}
.bar-track{position:relative;height:9px;background:#e8f0ea;border-radius:8px}
.bar,.zero{position:absolute;top:0;bottom:0}.bar{background:#367b60;border-radius:4px}.bar.negative{background:#93603d}.zero{border-left:1px solid #50675b;z-index:1}
.bar-help{margin:6px 0 0;color:#476057;font-size:12px}
.chart-picked{margin:7px 0;font-size:12px;color:#315e49}summary{font-size:12px;cursor:pointer;color:#315e49}
ul{padding:0;margin:4px 0 0;list-style:none}li button{display:flex;border:0;background:transparent;width:100%;color:inherit;align-items:center;gap:7px;padding:4px;text-align:left;font-size:12px}
li button:focus-visible,li button[aria-pressed=true]{outline:1px solid #357559;border-radius:6px}details li i{flex:0 0 7px;height:7px;border-radius:50%}
li span{flex:1;overflow-wrap:anywhere}li strong{white-space:nowrap}
</style>
