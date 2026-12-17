<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from "vue";
import { motionPaused } from "../motion";

const props = defineProps<{ ambient?: boolean }>();
const canvas = ref<HTMLCanvasElement | null>(null);
type Dot = {
  x: number;
  y: number;
  vx: number;
  vy: number;
  size: number;
  phase: number;
};
let context: CanvasRenderingContext2D | null = null;
let dots: Dot[] = [];
let width = 0,
  height = 0,
  frame = 0,
  previous = 0;
let visible = false;
let bounds: DOMRect | undefined;
let boundsDirty = false;
let pointer = { x: -1000, y: -1000 };
let observer: IntersectionObserver | undefined;
let resizeObserver: ResizeObserver | undefined;

function draw(seconds = 0) {
  if (!context || !width || !height) return;
  context.clearRect(0, 0, width, height);
  for (const dot of dots) {
    dot.x = (dot.x + dot.vx * seconds + width) % width;
    dot.y = (dot.y + dot.vy * seconds + height) % height;
    dot.phase += seconds * 0.72;
  }
  context.strokeStyle = "#397ed8";
  context.lineWidth = 0.7;
  for (let i = 0; i < dots.length; i++) {
    const first = dots[i];
    for (let j = i + 1; j < Math.min(i + 5, dots.length); j++) {
      const second = dots[j];
      const distance = Math.hypot(first.x - second.x, first.y - second.y);
      if (distance >= 88) continue;
      context.globalAlpha = (1 - distance / 88) * 0.12;
      context.beginPath();
      context.moveTo(first.x, first.y);
      context.lineTo(second.x, second.y);
      context.stroke();
    }
  }
  context.fillStyle = "#3474cf";
  for (const dot of dots) {
    const distance = Math.hypot(dot.x - pointer.x, dot.y - pointer.y);
    if (distance < 110) {
      context.globalAlpha = (1 - distance / 110) * 0.22;
      context.beginPath();
      context.moveTo(dot.x, dot.y);
      context.lineTo(pointer.x, pointer.y);
      context.stroke();
    }
    context.globalAlpha = 0.28 + (Math.sin(dot.phase) + 1) * 0.14;
    context.beginPath();
    context.arc(dot.x, dot.y, dot.size, 0, Math.PI * 2);
    context.fill();
  }
  context.globalAlpha = 1;
}
function resize() {
  const element = canvas.value;
  if (!element || !context) return;
  bounds = element.getBoundingClientRect();
  if (width === bounds.width && height === bounds.height) return;
  width = bounds.width;
  height = bounds.height;
  const ratio = Math.min(window.devicePixelRatio || 1, 1.5);
  element.width = Math.round(width * ratio);
  element.height = Math.round(height * ratio);
  context.setTransform(ratio, 0, 0, ratio, 0, 0);
  const count = Math.min(
    props.ambient ? 36 : 56,
    Math.max(16, Math.round(width / 30)),
  );
  dots = Array.from({ length: count }, (_, index) => ({
    x: (((index * 83.73) % 100) / 100) * width,
    y: (((index * 57.19) % 100) / 100) * height,
    vx: Math.sin(index * 2.7) * 9.6,
    vy: Math.cos(index * 1.9) * 7.2,
    size: index % 9 === 0 ? 2 : 1.1,
    phase: index * 0.93,
  }));
  draw();
}
function tick(now: number) {
  frame = 0;
  if (!visible || motionPaused.value || document.hidden) return;
  if (boundsDirty) {
    bounds = canvas.value?.getBoundingClientRect();
    boundsDirty = false;
  }
  draw(previous ? Math.min((now - previous) / 1000, 0.05) : 0);
  previous = now;
  frame = requestAnimationFrame(tick);
}
function sync() {
  cancelAnimationFrame(frame);
  frame = previous = 0;
  if (visible && !motionPaused.value && !document.hidden)
    frame = requestAnimationFrame(tick);
  else draw();
}
function move(event: PointerEvent) {
  if (event.pointerType === "touch" || !bounds) return;
  pointer = { x: event.clientX - bounds.left, y: event.clientY - bounds.top };
}
function scrolled() {
  boundsDirty = true;
}
onMounted(() => {
  if (!canvas.value) return;
  context = canvas.value.getContext("2d");
  resizeObserver = new ResizeObserver(resize);
  resizeObserver.observe(canvas.value);
  observer = new IntersectionObserver(([entry]) => {
    if (visible === entry.isIntersecting) return;
    visible = entry.isIntersecting;
    sync();
  });
  observer.observe(canvas.value);
  window.addEventListener("pointermove", move, { passive: true });
  window.addEventListener("scroll", scrolled, { passive: true });
  window.addEventListener("ledger-motion-change", sync);
  document.addEventListener("visibilitychange", sync);
  resize();
});
onBeforeUnmount(() => {
  cancelAnimationFrame(frame);
  observer?.disconnect();
  resizeObserver?.disconnect();
  window.removeEventListener("pointermove", move);
  window.removeEventListener("scroll", scrolled);
  window.removeEventListener("ledger-motion-change", sync);
  document.removeEventListener("visibilitychange", sync);
  context = null;
});
</script>

<template>
  <canvas ref="canvas" class="particle-field" aria-hidden="true"></canvas>
</template>
