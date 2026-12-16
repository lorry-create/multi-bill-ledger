<script setup lang="ts">
import { useId } from "vue";
import BrandGlyph from "./BrandGlyph.vue";

const ink = useId();
defineProps<{ animated?: boolean; opening?: boolean }>();
</script>

<template>
  <span
    class="brand-symbol"
    :class="{
      'brand-symbol-animated': animated || opening,
      'brand-symbol-opening': opening,
    }"
    aria-hidden="true"
  >
    <svg viewBox="0 0 48 48" fill="none" focusable="false">
      <defs>
        <linearGradient :id="ink" x1=".1" y1="0" x2=".67" y2="1">
        <stop stop-color="#479fff" />
        <stop offset=".54" stop-color="#236ae2" />
        <stop offset="1" stop-color="#1046b3" />
      </linearGradient>
      </defs>
      <rect
        class="brand-symbol-ground"
        width="48"
        height="48"
        rx="13"
        :fill="`url(#${ink})`"
      />
      <BrandGlyph />
    </svg>
  </span>
</template>

<style scoped>
.brand-symbol {
  display: inline-flex;
  flex: 0 0 auto;
  width: 44px;
  height: 44px;
  vertical-align: middle;
  border-radius: 27%;
  box-shadow: 0 4px 10px -4px #164fad52;
}
.brand-symbol svg { width: 100%; height: 100%; border-radius: inherit; }
.brand-symbol-opening { --brand-duration: .88s; }
@media (prefers-reduced-motion: no-preference) {
  .brand-symbol-animated { --brand-ease: cubic-bezier(.2,.8,.22,1); }
  .brand-symbol-animated .brand-symbol-ground {
    animation: ink-in var(--brand-duration, .58s) ease-out backwards;
  }
  .brand-symbol-animated :deep(.left-page) {
    animation: open-left var(--brand-duration, .58s) var(--brand-ease) backwards;
  }
  .brand-symbol-animated :deep(.right-page) {
    animation: open-right var(--brand-duration, .58s) .05s var(--brand-ease) backwards;
  }
  .brand-symbol-animated :deep(.check) {
    animation: settle-check var(--brand-duration, .58s) .13s var(--brand-ease) backwards;
  }
  .brand-symbol :deep(.brand-glyph) {
    transform-origin: center;
    transition: transform .42s cubic-bezier(.18,.85,.26,1);
  }
  a:is(:hover,:focus-visible) .brand-symbol :deep(.brand-glyph) {
    transform: translateY(-1px) scale(1.06);
  }
}
@keyframes ink-in { from { opacity: .12; } }
@keyframes open-left { from { opacity: 0; transform: translate(-10px,-3px); } }
@keyframes open-right { from { opacity: 0; transform: translate(8px,-6px); } }
@keyframes settle-check { from { opacity: 0; transform: translate(-18px,8px); } }
</style>
