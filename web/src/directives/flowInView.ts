import type { ObjectDirective } from "vue";

let observer: IntersectionObserver | undefined;

export const flowInViewDirective: ObjectDirective<HTMLElement> = {
  mounted(element) {
    if (!window.IntersectionObserver) return;
    observer ??= new IntersectionObserver((entries) => {
      for (const entry of entries) {
        entry.target.toggleAttribute("data-flow-visible", entry.isIntersecting);
        if (entry.isIntersecting)
          entry.target.setAttribute("data-flow-entered", "");
      }
    });
    observer.observe(element);
  },
  beforeUnmount(element) {
    observer?.unobserve(element);
  },
};
