import { readonly, ref } from "vue";

const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
const systemMotionPaused = ref(reducedMotion.matches);
export const motionPaused = readonly(systemMotionPaused);
function syncMotion() {
  systemMotionPaused.value = reducedMotion.matches;
  document.documentElement.classList.toggle("motion-paused", systemMotionPaused.value);
  window.dispatchEvent(new Event("ledger-motion-change"));
}
const message = ref<{ id: number; text: string } | null>(null);
export const notice = readonly(message);
let noticeTimer: ReturnType<typeof setTimeout>;
export function notify(text: string) {
  // The host announces only confirmed API outcomes.
  message.value = { id: Date.now(), text };
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => { message.value = null; }, 3600);
}
export function installMotion() {
  syncMotion();
  reducedMotion.addEventListener("change", syncMotion);
  document.addEventListener("visibilitychange", () => document.documentElement.classList.toggle("document-hidden", document.hidden));
  document.addEventListener("pointerdown", (event) => {
    if (motionPaused.value) return;
    const target = (event.target as Element).closest<HTMLElement>(".primary-btn, .secondary-btn, .source-option, .journey-controls button");
    if (!target || target.matches(":disabled")) return;
    const rect = target.getBoundingClientRect();
    const ripple = document.createElement("span");
    ripple.className = "action-ripple";
    const size = Math.min(120, Math.max(rect.width, rect.height)) * 2;
    Object.assign(ripple.style, { width: `${size}px`, height: `${size}px`, left: `${event.clientX - rect.left - size / 2}px`, top: `${event.clientY - rect.top - size / 2}px` });
    target.append(ripple);
    ripple.animate([{ transform: "scale(0)", opacity: .24 }, { transform: "scale(1)", opacity: 0 }], { duration: 380, easing: "cubic-bezier(.16,1,.3,1)" }).finished.then(() => ripple.remove(), () => ripple.remove());
  }, { passive: true });
}
