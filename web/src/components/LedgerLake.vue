<script setup lang="ts">
import { useId } from "vue";

const id = useId();
</script>

<template>
  <svg v-flow-in-view class="ledger-lake" viewBox="0 0 540 262" preserveAspectRatio="none" aria-hidden="true" focusable="false">
    <defs>
      <linearGradient :id="id + '-sky'" x2=".14" y2="1">
        <stop stop-color="#538fe8" />
        <stop offset=".53" stop-color="#a6d9ff" />
        <stop offset=".69" stop-color="#edf9ff" />
      </linearGradient>
      <linearGradient :id="id + '-lake'" x2="0" y2="1">
        <stop stop-color="#b9e3ff" />
        <stop offset=".4" stop-color="#609feb" />
        <stop offset="1" stop-color="#2560bd" />
      </linearGradient>
      <radialGradient :id="id + '-light'">
        <stop stop-color="#fff" stop-opacity=".84" />
        <stop offset="1" stop-color="#fff" stop-opacity="0" />
      </radialGradient>
      <path :id="id + '-tree'" d="M0 0l-3 2 1-5-2 1 2-6-1 1 3-12 3 12-1-1 2 6-2-1 1 5z" />
    </defs>
    <path :fill="'url(#'+id+'-sky)'" d="M0 0h540v181H0z"/>
    <circle cx="365" cy="109" r="102" :fill="'url(#'+id+'-light)'"/>
    <path class="sun" d="M365 109h.01" vector-effect="non-scaling-stroke" stroke="#fffef4" stroke-linecap="round"/>
    <g fill="white" opacity=".53">
      <path d="M378 103q69-4 87-2l35 1-98 3zM288 80l39-2 18 2-63 1zM412 88l59-4 27 2z"/>
    </g>
    <path fill="#91c0f0" d="M0 154L85 96l75 31 62-23 28 8 15-3 53 24 18-7 36 9 29-15 16-3 21-16 14-3 29-30 20 6 39-20v132H0z"/>
    <path fill="#619fe5" d="M0 120l73-45 28 5 58 35 43 3 27 14 26-7 38 14 52 22 43-19 22 2 28-15 17 2 37-30 22-5 26-21v105H0z"/>
    <path fill="#3779cb" d="M0 111l78 28 62-6 42 13 20-2 30 11 92 12 71 3 65-28 26-3 29-23 25-7v79H0z"/>
    <path :fill="'url(#'+id+'-lake)'" d="M0 171h540v91H0z"/>
    <path fill="#1e59a9" d="M540 136q-35 4-62 21t-70 21q53 8 132 1zM0 95q66 3 112 34t84 31l79 17-99 4 40 10L0 205z"/>
    <g fill="#174b98">
      <use v-for="n in 19" :key="n" :href="'#'+id+'-tree'" :transform="'translate('+(448+n*5)+' '+(172-n*1.78)+') scale('+(.32+(n*7%11)/14)+')'"/>
      <path d="M444 175l96-40v58l-79-4 41-6z"/>
    </g>
    <g class="glints" fill="none" stroke-linecap="round">
      <path v-for="n in 21" :key="n" :d="'M'+(337+(n*13%39)-n*.8)+' '+(171+n*3.7)+'h'+(5+(n*7%24))" stroke="#fff" :opacity=".95-n*.04" stroke-width="1.6"/>
      <path d="M275 186h35m-10 7h25m69-11h45m-17 13h45m-58 28h75m-233-9h42m-104 24h107m72 5h55m-117-19h30" stroke="#cef0ff" opacity=".6"/>
    </g>
    <g class="sail">
      <path fill="#fff" d="M398 204l17-38v36zM418 178l10 24h-10z"/>
      <path fill="#164590" d="M394 206h37l-7 5h-24z"/>
      <path fill="#d5f7ff" d="M392 212h40l-13 2h-18zM410 216h16l-7 1z"/>
    </g>
    <path stroke="#244f8e" stroke-width="1.55" stroke-linecap="round" fill="none" d="M280 97q5 0 8 4 1-6 8-8m14-26q4 0 6 3 2-4 6-5m-14 22q4-1 6 2 3-3 6-3"/>
    <path fill="#143f85" d="M540 202q-29 6-47 22t-31 18l-65 20h143zM0 197q77-13 145 12t95 31l65 22H0z"/>
    <g fill="#143f85">
      <use v-for="n in 17" :key="n" :href="'#'+id+'-tree'" :transform="'translate('+(464+n*5)+' '+(246-n*2.5)+') scale('+(.34+(n*17%7)/4+n*.04)+')'"/>
    </g>
  </svg>
</template>

<style scoped>
.ledger-lake { display: block; pointer-events: none; }
.sun { stroke-width: clamp(30px, 3.7vw, 56px); }
@media (prefers-reduced-motion: no-preference) {
  .ledger-lake[data-flow-visible] .sail { animation: crossing 19s ease-in-out infinite alternate; }
  .ledger-lake[data-flow-visible] .glints { animation: glimmer 4s ease-in-out infinite alternate; }
  .document-hidden .ledger-lake * { animation-play-state: paused; }
}
@keyframes crossing { from { transform: translate(-15px, 0); } to { transform: translate(16px, -3px); } }
@keyframes glimmer { from { transform: translateX(-5px); opacity: .54; } to { transform: translateX(8px); opacity: 1; } }
</style>
