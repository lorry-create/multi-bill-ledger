<script setup lang="ts">
import { ref } from "vue";
import LedgerLake from "./LedgerLake.vue";
import PlatformLogo from "./PlatformLogo.vue";

const issueDate = new Date();
const issueMonth = new Intl.DateTimeFormat("zh-CN-u-nu-hanidec", {
  month: "long",
  timeZone: "Asia/Shanghai",
}).format(issueDate);
const issueYear = new Intl.DateTimeFormat("zh-CN", {
  year: "numeric",
  timeZone: "Asia/Shanghai",
}).format(issueDate);
const steps = [
  { title: "归集", detail: "上传微信、支付宝导出的账单文件或交易截图。" },
  { title: "核对", detail: "对照原件，确认每一笔的时间、金额与分类。" },
  { title: "月报", detail: "按月查看收支构成、每日走势和预算执行情况。" },
];
const currentStep = ref(0);
</script>
<template>
  <div class="account-cover">
    <div class="cover-paper">
      <LedgerLake class="cover-lake" />
      <div class="cover-content">
        <div class="cover-issue">
          <span>月度账本</span><span>{{ issueYear }}</span>
        </div>
        <div class="cover-title">
          <p class="cover-month">{{ issueMonth }}</p>
        </div>
        <p class="cover-intro">把两份流水，归成一本账。</p>
        <div class="cover-sources">
          <span><PlatformLogo source="wechat" :size="25" />微信支付</span>
          <span><PlatformLogo source="alipay" :size="25" />支付宝</span>
        </div>
        <div class="cover-guide" :style="{ '--cover-step': currentStep }">
          <div class="cover-steps" role="group" aria-label="了解账单处理流程">
            <button
              v-for="(step, index) in steps"
              :key="step.title"
              type="button"
              :aria-pressed="currentStep === index"
              @click="currentStep = index"
            >
              {{ step.title }}
            </button>
          </div>
          <p class="cover-detail" aria-live="polite">
            <span :key="currentStep">{{ steps[currentStep].detail }}</span>
          </p>
        </div>
      </div>
    </div>
  </div>
</template>
<style scoped>
.account-cover {
  --folio-sheet-time: 1.08s;
  width: min(100%, 550px);
  justify-self: center;
  position: relative;
  isolation: isolate;
  padding: 9px 7px 0 0;
}
.account-cover::before {
  content: "";
  position: absolute;
  z-index: -1;
  inset: 0 0 9px 8px;
  background: linear-gradient(125deg, #2967bf, #82bcff 58%, #2459ab);
  border: 1px solid #3975bf;
  border-radius: 5px 17px 14px 4px;
  transform: rotate(1.4deg);
}
.cover-paper {
  position: relative;
  --gutter: clamp(26px, 3.1vw, 53px);
  overflow: hidden;
  color: #142f52;
  padding: var(--gutter) var(--gutter) 0;
  border: 1px solid #d1dfed;
  border-radius: 4px 13px 13px 4px;
  background: linear-gradient(
    90deg,
    #dce8f5 0,
    #f3f8ff 2.2%,
    #fff 6%,
    #f8fbff 100%
  );
  box-shadow: 0 26px 55px -18px #284d813d, 0 5px 9px #234d8412;
  transition:
    transform 0.34s var(--ease-arrive),
    box-shadow 0.34s var(--ease-arrive);
}
.cover-lake {
  position: absolute;
  inset: 0 0 auto auto;
  width: 90%;
  height: calc(100% - 108px);
  mask-image: linear-gradient(100deg, transparent 21%, #0002 40%, #000 70%);
}
.cover-paper::after {
  content: "";
  position: absolute;
  top: 0;
  right: 9%;
  width: 26px;
  height: 56px;
  clip-path: polygon(0 0, 100% 0, 100% 100%, 50% 80%, 0 100%);
  background: linear-gradient(90deg, #144199, #2c69c1 70%, #2157a9);
}
.cover-content { position: relative; }
.cover-issue,
.cover-steps,
.cover-sources,
.cover-sources > span {
  display: flex;
  align-items: center;
}
.cover-issue {
  position: relative;
  overflow: hidden;
  gap: 12px;
  color: #345579;
  padding-bottom: 12px;
  color: #45617e;
  font-size: 13px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}
.cover-issue span + span { border-left: 1px solid #9bb4d1; padding-left: 12px; }
.cover-issue::after {
  content: "";
  position: absolute;
  inset: auto 0 0;
  height: 2px;
  background: linear-gradient(
    90deg,
    transparent,
    #5f9cdb 78%,
    #abcff6 94%,
    transparent
  );
  opacity: 0;
  pointer-events: none;
}
.cover-title {
  margin: clamp(25px, 4vh, 53px) 0 10px;
  display: grid;
  align-items: center;
  grid-template-columns: max-content;
  gap: 12px;
}

.cover-month {
  margin: 0;
  font-family: "Songti SC", "Noto Serif CJK SC", "SimSun", serif;
  font-size: clamp(51px, 5.8vw, 84px);
  font-weight: 600;
  line-height: 1.2;
  letter-spacing: -0.03em;
}
.cover-intro {
  color: #244567;
  margin: 0;
  font-size: clamp(15px, 1.35vw, 20px);
}
.cover-sources {
  gap: 18px;
  width: fit-content;
  margin: 28px 0 36px;
  border-radius: 12px;
  padding: 6px 12px 6px 6px;
  background: #ffffffef;
}
.cover-sources > span {
  gap: 7px;
  color: #41617f;
  font-size: 12px;
}
.cover-guide {
  --cover-step-width: 58px;
  position: relative;
  margin-inline: calc(-1 * var(--gutter));
  padding: 10px var(--gutter) 24px;
  background: linear-gradient(90deg,#123a7e,#184d97 45%,#143f85);
  border-top: 1px solid #ffffff52;
}
.cover-guide::before {
  content: "";
  position: absolute;
  z-index: 1;
  top: -1px;
  left: var(--gutter);
  width: 32px;
  height: 2px;
  border-radius: 2px;
  background: #9eeeff;
  transform: translateX(calc(var(--cover-step) * var(--cover-step-width)));
  transition: transform 0.32s var(--ease-arrive);
  pointer-events: none;
}
.cover-steps button {
  background: transparent;
  color: #c0dcff;
  border: 0;
  text-align: left;
  flex: 0 0 var(--cover-step-width);
  min-height: 44px;
  margin-top: -1px;
  font-size: 13px;
  padding: 0 2px;
}
.cover-steps button:hover {
  color: white;
}
.cover-steps button[aria-pressed="true"] {
  color: white;
  font-weight: 700;
}
.cover-detail {
  color: #edf6ff;
  font-size: 13px;
  min-height: 2.8em;
  margin: 3px 0 0;
  line-height: 1.6;
}
@media (prefers-reduced-motion: no-preference) {
  .account-cover::before {
    animation: folio-backing var(--folio-sheet-time) var(--folio-opening-ease) backwards;
  }
  .cover-paper {
    animation: folio-front var(--folio-sheet-time) var(--folio-opening-ease) backwards;
  }
  .cover-content {
    animation: folio-content-in 0.22s var(--folio-sheet-time)
      var(--folio-opening-ease) backwards;
  }
  .cover-issue::after {
    animation: folio-rule-glint 0.95s calc(var(--folio-sheet-time) + 0.12s)
      var(--folio-opening-ease) both;
  }
  .cover-detail span {
    display: block;
    animation: folio-detail 0.24s var(--ease-arrive) both;
  }
}
@media (hover: hover) and (prefers-reduced-motion: no-preference) {
  .account-cover:is(:hover, :focus-within) .cover-paper {
    transform: translateY(-3px);
    box-shadow: 0 30px 62px -18px #284d814d, 0 6px 12px #234d8412;
  }
}
@keyframes folio-front {
  from {
    translate: calc(-100vw - 24px) 0;
  }
  to {
    translate: 0 0;
  }
}
@keyframes folio-backing {
  from {
    transform: translateY(calc(-100svh - 100%)) rotate(4deg);
  }
  to {
    transform: rotate(1.4deg);
  }
}
@keyframes folio-content-in {
  from {
    visibility: hidden;
    opacity: 0;
    transform: translateY(9px);
  }
  to {
    visibility: visible;
    opacity: 1;
    transform: translateY(0);
  }
}
@keyframes folio-rule-glint {
  0% {
    transform: translateX(-100%);
    opacity: 0;
  }
  22%,
  60% {
    opacity: 1;
  }
  100% {
    transform: translateX(95%);
    opacity: 0;
  }
}
@keyframes folio-detail {
  from {
    opacity: 0.4;
    transform: translateY(4px);
  }
}
@media (max-width: 760px) {
  .cover-paper { --gutter: 22px; }
  .cover-lake { height: calc(100% - 92px); mask-image: linear-gradient(110deg, transparent 25%, #0002 47%, #000 80%); }
  .cover-paper::after { width: 20px; height: 40px; }
  .cover-guide { padding-block: 6px 14px; }
  .cover-title { margin-top: 17px; }
  .cover-month {
    font-size: 40px;
  }
  .cover-sources {
    margin: 17px 0;
    gap: 14px;
    flex-wrap: wrap;
  }
}
@media (prefers-reduced-motion: reduce) {
  .cover-paper,
  .cover-guide::before {
    transition: none;
  }
}
</style>
