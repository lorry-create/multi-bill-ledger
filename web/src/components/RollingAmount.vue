<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { yuan } from "../format";
import { motionPaused } from "../motion";

const props = defineProps<{ value: number }>();
const accessible = computed(() => yuan(props.value));
const digits = Array.from({ length: 30 }, (_, index) => index % 10);
const root = ref<HTMLElement>();
const running = new Map<HTMLElement, Animation>();
const valueDigits = (value = props.value) =>
  [...yuan(value)]
    .filter((char) => /\d/.test(char))
    .reverse()
    .map(Number);
const tokens = computed(() => {
  let place = valueDigits().length;
  return [...accessible.value].map((char, index) => {
    const digit = /\d/.test(char);
    return {
      char,
      digit,
      place: digit ? --place : -1,
      key: digit ? `digit-${place}` : `mark-${index}`,
    };
  });
});
function settle() {
  for (const animation of running.values()) animation.cancel();
  running.clear();
}
watch(
  () => props.value,
  (next, previous) => {
    if (motionPaused.value || document.hidden) return settle();
    const before = valueDigits(previous);
    const target = valueDigits(next);
    const tracks = [
      ...(root.value?.querySelectorAll<HTMLElement>(".rolling-digit-track") ??
        []),
    ];
    // Read the current rendered position once per change. The compositor owns every
    // intermediate frame, including a rapid reversal before the previous roll ends.
    const values = tracks.map((track) => {
      const place = Number(track.dataset.place);
      const height = Number.parseFloat(getComputedStyle(track).lineHeight);
      const active = running.get(track);
      const current = active
        ? -new DOMMatrixReadOnly(getComputedStyle(track).transform).m42 / height
        : (before[place] ?? target[place]);
      const position = 10 + (((current % 10) + 10) % 10);
      const normalized = ((position % 10) + 10) % 10;
      let distance = target[place] - normalized;
      if (next >= previous && distance < 0) distance += 10;
      if (next < previous && distance > 0) distance -= 10;
      return { track, position, to: position + distance, height };
    });
    settle();
    for (const { track, position, to, height } of values) {
      if (Math.abs(to - position) < 0.01) continue;
      const animation = track.animate(
        [
          { transform: `translateY(${-position * height}px)` },
          { transform: `translateY(${-to * height}px)` },
        ],
        { duration: 440, easing: "cubic-bezier(0.22,1,0.36,1)", fill: "both" },
      );
      running.set(track, animation);
      animation.finished.then(
        () => {
          if (running.get(track) !== animation) return;
          running.delete(track);
          animation.cancel();
        },
        () => {},
      );
    }
  },
  { flush: "post" },
);
watch(motionPaused, (paused) => {
  if (paused) settle();
});
onBeforeUnmount(settle);
</script>

<template>
  <span
    ref="root"
    class="rolling-amount"
    :aria-label="accessible"
    :data-value="accessible"
  >
    <span class="rolling-amount-visual" aria-hidden="true">
      <template v-for="token in tokens" :key="token.key">
        <span v-if="token.digit" class="rolling-digit">
          <span
            class="rolling-digit-track"
            :data-place="token.place"
            :style="{ '--digit-position': 10 + Number(token.char) }"
          >
            <span v-for="(digit, index) in digits" :key="index">{{
              digit
            }}</span>
          </span>
        </span>
        <span v-else>{{ token.char }}</span>
      </template>
    </span>
  </span>
</template>

<style scoped>
.rolling-amount,
.rolling-amount span {
  font: inherit;
  color: inherit;
  letter-spacing: inherit;
}
.rolling-amount {
  display: inline-block;
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
}
.rolling-amount-visual {
  display: inline-flex;
  align-items: center;
  line-height: 1.15;
}
.rolling-digit {
  display: block;
  width: 1ch;
  height: 1.15em;
  overflow: hidden;
}
.rolling-digit-track {
  display: block;
  line-height: 1.15em;
  transform: translateY(calc(var(--digit-position) * -1.15em));
}
.rolling-digit-track > span {
  display: block;
  height: 1.15em;
  line-height: 1.15;
}
</style>
