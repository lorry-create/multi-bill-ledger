import type { Directive } from "vue";
import { enter } from "../animation/entrance";

type RevealOptions = {
  type?: "card" | "bar" | "row" | "chart";
  delay?: number;
};
const cleanup = new WeakMap<HTMLElement, () => void>();

export const revealDirective: Directive<
  HTMLElement,
  RevealOptions | false | undefined
> = {
  mounted(element, binding) {
    if (binding.value === false) return;
    const options = binding.value ?? {};
    const bar = options.type === "bar";
    element.dataset.reveal = options.type ?? "card";
    cleanup.set(
      element,
      enter(element, {
        frames:
          options.type === "chart"
            ? [{ opacity: 0.6 }, { opacity: 1 }]
            : bar
              ? [{ transform: "scaleX(0)" }, { transform: "scaleX(1)" }]
              : [
                  { opacity: 0.6, transform: "translate3d(-14px,0,0)" },
                  { opacity: 1, transform: "translate3d(0,0,0)" },
                ],
        duration: bar ? 540 : 400,
        delay: options.delay,
        state: (value) => {
          element.dataset.revealState = value;
        },
      }),
    );
  },
  beforeUnmount(element) {
    cleanup.get(element)?.();
    cleanup.delete(element);
  },
};
