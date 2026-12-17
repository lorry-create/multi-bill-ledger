<script setup lang="ts">
import { useId } from "vue";

defineProps<{ clip: string }>();
const id = useId();
</script>

<template>
  <g :clip-path="`url(#${clip})`" aria-hidden="true" pointer-events="none">
    <defs>
      <radialGradient :id="id + '-rim'">
        <stop offset="0" stop-color="#123e99" stop-opacity=".08" />
        <stop offset=".82" stop-color="#3288eb" stop-opacity="0" />
        <stop offset=".967" stop-color="#daffff" stop-opacity=".18" />
        <stop offset="1" stop-color="white" stop-opacity=".52" />
      </radialGradient>
      <linearGradient :id="id + '-tint'" x1="0" y1="0" x2=".36" y2="1" spreadMethod="reflect">
        <stop stop-color="#204097" stop-opacity=".23" />
        <stop offset=".36" stop-color="#3cd9ff" stop-opacity=".05" />
        <stop offset=".58" stop-color="#cef7ff" stop-opacity=".24" />
        <stop offset=".83" stop-color="#66aaff" stop-opacity=".07" />
        <stop offset="1" stop-color="#183c93" stop-opacity=".16" />
      </linearGradient>
      <pattern :id="id + '-dust'" width="44" height="64" patternUnits="userSpaceOnUse">
        <circle cx="6" cy="6" r=".9" fill="#fff" />
        <circle cx="31" cy="32" r="1.1" fill="#e9fbff" />
        <circle cx="17" cy="49" r=".75" fill="#bfe4ff" />
        <circle cx="24" cy="19" r=".45" fill="#fff" />
      </pattern>
    </defs>
    <circle cx="90" cy="90" r="85" :fill="`url(#${id}-rim)`" />
    <rect class="statement-chart-tint" y="-96" width="180" height="372" :fill="`url(#${id}-tint)`" />
    <rect class="statement-chart-particles" y="-64" width="180" height="308" :fill="`url(#${id}-dust)`" />
  </g>
</template>
