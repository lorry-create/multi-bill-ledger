<script setup lang="ts">
import { BookOpenCheck, Files, ScanLine } from "@lucide/vue";

const steps = [
  {
    to: "/import",
    label: "账单采集",
    detail: "文件、截图与自动同步",
    icon: Files,
  },
  {
    to: "/transactions",
    label: "核对修正",
    detail: "对照原件，确认每一笔",
    icon: ScanLine,
  },
  {
    to: "/report",
    label: "收支月报",
    detail: "看清构成，跟进预算",
    icon: BookOpenCheck,
  },
];
</script>

<template>
  <nav v-flow-in-view class="collection-flow" aria-label="账单处理流程快捷入口">
    <template v-for="(step, index) in steps" :key="step.to">
      <span v-if="index" class="flow-bridge" aria-hidden="true">
        <i v-for="dot in 4" :key="dot" :style="{ '--dot': dot }"></i>
      </span>
      <RouterLink :to="step.to" class="flow-step">
        <span class="flow-node"><component :is="step.icon" :size="23" /></span>
        <span class="flow-copy"
          ><strong>{{ step.label }}</strong
          ><small>{{ step.detail }}</small></span
        >
      </RouterLink>
    </template>
  </nav>
</template>
