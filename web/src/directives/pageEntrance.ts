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
        // The page stays in its final layout throughout navigation. Moving the
        // whole screen also changed the containing block of fixed descendants.
        frames: [{ opacity: 0.18 }, { opacity: 1 }],
        duration: 1050,
        easing: "cubic-bezier(0.25, 0, 0.2, 1)",
        immediate: true,
        finishOnFocus: false,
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
