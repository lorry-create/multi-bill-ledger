<script setup lang="ts">
import { computed } from "vue";
import type { Category, RememberRuleResult, Source } from "../api";
import { categories, sources } from "../format";

const props = defineProps<{ result: RememberRuleResult | null; source: Source; category: Category }>();
const skippedReasons = {
  merchant_missing: "未保存规则：账单缺少商户名称。",
  merchant_unusable: "未保存规则：此商户名称无法用作匹配条件。",
  category_pending: "未保存规则：请先选择具体类别。",
};
const details = computed(() => props.result?.status === "skipped"
  ? (props.result.reason && Object.hasOwn(skippedReasons, props.result.reason) ?
      skippedReasons[props.result.reason] : "本次未保存分类规则。")
  : "服务端未返回规则回执，请前往分类规则核查。");
const destination = computed(() => {
  const id = props.result?.status === "saved" ? props.result.rule_id : null;
  return { path: "/rules", query: { rule: id && /^[A-Za-z0-9_-]{1,128}$/.test(id) ? id : undefined } };
});
</script>

<template>
  <div class="rule-receipt" role="status">
    <template v-if="result?.status === 'saved'">
      <strong>已记住分类</strong>
      <span>{{ sources[source] }} · 同一商户 → {{ categories[category] }}。仅用于之后导入，不改历史账单。</span>
    </template>
    <span v-else>{{ details }}</span>
    <RouterLink :to="destination">{{ result?.status === 'saved' ? "查看或停用规则" : "查看分类规则" }}</RouterLink>
  </div>
</template>

<style scoped>
.rule-receipt { display:flex; flex-wrap:wrap; align-items:baseline; gap:.3rem .65rem; color:#244d73; font-size:.88rem; }
.rule-receipt a { color:#145ca3; font-weight:600; }
</style>
