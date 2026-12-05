import type { Directive } from "vue";
import { enter } from "../animation/entrance";

const cleanup = new WeakMap<HTMLElement, () => void>();

// A path change mounts a fresh page-screen. Its title and content enter together;
// query-only filters keep the existing screen and their own interaction animation.
export const pageEntranceDirective: Directive<HTMLElement> = {
  mounted(element) {
    cleanup.set(
      element,
      enter(element, {
        frames: [
          { opacity: 0.18, transform: "translate3d(-24px,0,0)" },
          { opacity: 1, transform: "translate3d(0,0,0)" },
        ],
        duration: 1050,
        easing: "cubic-bezier(0.25, 0.65, 0.35, 1)",
        immediate: true,
        state: (value) => {
          element.dataset.pageTransition = value;
        },
      }),
    );
  },
  beforeUnmount(element) {
    cleanup.get(element)?.();
    cleanup.delete(element);
  },
};
