import type { Directive } from "vue";
import { enter } from "../animation/entrance";

const headings = ".page-head, .ledger-heading, .statement-mast";
const regions = [
  headings,
  ".statement-balance",
  ".statement-trend",
  ".statement-block > .panel-heading",
  ".category-panel .statement-legend",
  ".statement-largest",
  ".statement-income-legend",
  ".statement-income-total",
  ".statement-budget",
  ".budget-empty",
  ".statement-empty",
  ".ledger-filter",
  ".ledger-table thead",
  ".ledger-pagination",
  ".ledger-empty",
  ".batch-strip",
  ".review-views",
  ".original-panel",
  ".draft-panel > .panel-heading",
  ".draft-row",
  ".confirm-footer",
  ".processing",
  ".index-head",
  ".rule-row",
  ".rule-note",
  ".index-body > .empty-state",
].join(",");
const independent = "[data-reveal], .ledger-row, .edit-dialog, .modal-backdrop";
const controllers = new WeakMap<HTMLElement, () => void>();

export const pageEntranceDirective: Directive<HTMLElement> = {
  mounted(root) {
    const disposers = new Map<HTMLElement, () => void>();
    function register(element: HTMLElement) {
      if (disposers.has(element) || !root.contains(element)) return;
      if (element.closest(independent) || element.querySelector(independent))
        return;
      if (element.parentElement?.closest(regions)) return;
      const heading = element.matches(headings);
      const fadeOnly = heading || element.matches(".statement-trend");
      const row = element.matches(".statement-budget, .draft-row, .rule-row");
      disposers.set(
        element,
        enter(element, {
          frames: fadeOnly
            ? [{ opacity: 0.6 }, { opacity: 1 }]
            : [
                {
                  opacity: 0.6,
                  transform: row
                    ? "translate3d(-12px,0,0)"
                    : "translate3d(0,8px,0)",
                },
                { opacity: 1, transform: "translate3d(0,0,0)" },
              ],
          duration: heading ? 200 : 400,
          immediate: heading,
          state: (value) => {
            element.dataset.pageEntrance = value;
          },
        }),
      );
    }
    function scan(branch: Element) {
      if (branch instanceof HTMLElement && branch.matches(regions))
        register(branch);
      branch.querySelectorAll<HTMLElement>(regions).forEach(register);
    }
    scan(root);
    // Register asynchronous content in the same rendering turn, before paint.
    const mutations = new MutationObserver((records) => {
      for (const record of records)
        for (const node of record.addedNodes)
          if (node instanceof Element && root.contains(node)) scan(node);
      for (const [element, dispose] of disposers)
        if (!root.contains(element)) {
          dispose();
          disposers.delete(element);
        }
    });
    mutations.observe(root, { childList: true, subtree: true });
    controllers.set(root, () => {
      mutations.disconnect();
      for (const dispose of disposers.values()) dispose();
      disposers.clear();
    });
  },
  beforeUnmount(root) {
    controllers.get(root)?.();
    controllers.delete(root);
  },
};
