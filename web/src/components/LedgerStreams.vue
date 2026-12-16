<script setup lang="ts">
import BrandGlyph from "./BrandGlyph.vue";
</script>

<template>
  <svg v-flow-in-view class="ledger-streams" viewBox="0 0 344 130" aria-hidden="true" focusable="false">
    <defs>
      <linearGradient id="stream-cover" x1="0" y1="0" x2="1" y2=".9">
        <stop stop-color="#69b3ff" />
        <stop offset=".55" stop-color="#3379e3" />
        <stop offset="1" stop-color="#1648a3" />
      </linearGradient>
      <linearGradient id="stream-paper" x1="0" y1="0" x2=".3" y2="1">
        <stop stop-color="#ffffff" />
        <stop offset="1" stop-color="#d0e6ff" />
      </linearGradient>
    </defs>
    <g v-for="(side, i) in ['wechat', 'alipay']" :key="side" :transform="i ? 'translate(344 0) scale(-1 1)' : undefined">
      <g fill="none" stroke-linecap="round">
        <path v-for="n in 6" :key="n" :d="'M3 '+ (31+n*7)+' C74 '+(62-n*4)+' 86 '+ (100-n*6)+' 154 70'" stroke="#74a6de" opacity=".23"/>
        <path d="M39 49 C108 49 83 70 154 70" stroke="#84b2e7" stroke-width="1.4"/>
        <path d="M39 49 C108 49 83 70 154 70" pathLength="100" stroke-width="4.5"
          :stroke="i ? '#3989ef' : '#26bda3'" stroke-dasharray=".1 33.233" class="signal"/>
      </g>
      <g :transform="i ? 'translate(78 0) scale(-1 1)' : undefined">
        <rect x="17" y="30" width="44" height="43" rx="14" fill="#91b0d4" opacity=".18"/>
        <rect x="17" y="26" width="44" height="44" rx="14" fill="white" stroke="#d8e7fb"/>
        <image :href="'/brands/' + side + '.svg'" x="26" y="35" width="26" height="26"/>
      </g>
    </g>
    <ellipse cx="174" cy="109" rx="54" ry="8" fill="#76a6e7" opacity=".17"/>
    <g class="volume">
      <g transform="rotate(-10 172 65)">
        <rect x="136" y="22" width="77" height="84" rx="10" fill="#154895"/>
        <rect x="139" y="22" width="70" height="81" rx="8" fill="url(#stream-paper)" stroke="#92bbf0"/>
        <path d="M149 99 H201 Q206 99 208 96" stroke="#a2c4ef" fill="none"/>
        <rect x="133" y="15" width="77" height="81" rx="9" fill="url(#stream-cover)" stroke="#3676ce"/>
        <path d="M144 16V95" stroke="#215cae" opacity=".5"/>
        <path d="M146 16V95" stroke="white" opacity=".45"/>
        <path d="M185 96v16l6-4 6 4V96" fill="#65d5ed"/>
        <BrandGlyph transform="translate(150 30) scale(1.05)" />
      </g>
    </g>
    <path d="M107 15v12m-6-6h12m125 68v8m-4-4h8" stroke="#80b1e8" stroke-linecap="round" stroke-width="2"/>
  </svg>
</template>

<style scoped>
.ledger-streams { display: block; pointer-events: none; }
@media (prefers-reduced-motion: no-preference) {
  [data-flow-visible] .signal { animation: deposit 2.7s linear infinite; }
  [data-flow-visible] .volume { animation: lift-book 5s ease-in-out infinite alternate; }
  .document-hidden .ledger-streams * { animation-play-state: paused; }
}
@keyframes deposit { to { stroke-dashoffset: -33.333; } }
@keyframes lift-book { from { transform: translateY(3px); } to { transform: translateY(-4px); } }
</style>
