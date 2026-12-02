const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { test } = require("node:test");
const ts = require("typescript");

const { outputText } = ts.transpileModule(
  readFileSync(require.resolve("../src/directives/pageEntrance.ts"), "utf8"),
  {
    compilerOptions: {
      target: ts.ScriptTarget.ES2022,
      module: ts.ModuleKind.CommonJS,
    },
  },
);

function createPage(headingClass, reducedMotion = false) {
  class Element {
    constructor(className, children = []) {
      this.className = className;
      this.children = children;
      this.dataset = {};
      this.animations = [];
    }
    matches(selector) {
      return selector
        .split(",")
        .some((part) => part.trim() === `.${this.className}`);
    }
    closest(selector) {
      return this.matches(selector) ? this : null;
    }
    contains(element) {
      return element === this || this.children.includes(element);
    }
    querySelector() {
      return null;
    }
    querySelectorAll(selector) {
      return this.children.filter((child) => child.matches(selector));
    }
    addEventListener() {}
    removeEventListener() {}
    compareDocumentPosition() {
      return 4;
    }
    animate(frames, options) {
      const animation = {
        frames,
        options,
        finished: new Promise(() => {}),
        cancel() {},
      };
      this.animations.push(animation);
      return animation;
    }
  }

  const intersections = [];
  class IntersectionObserver {
    constructor(callback) {
      this.callback = callback;
      this.targets = new Set();
      intersections.push(this);
    }
    observe(element) {
      this.targets.add(element);
    }
    unobserve(element) {
      this.targets.delete(element);
    }
    disconnect() {
      this.targets.clear();
    }
  }
  class MutationObserver {
    observe() {}
    disconnect() {}
  }
  const events = { addEventListener() {}, removeEventListener() {} };
  const window = {
    ...events,
    IntersectionObserver,
    matchMedia: () => ({ ...events, matches: reducedMotion }),
  };
  const exports = {};
  new Function(
    "require",
    "exports",
    "window",
    "document",
    "HTMLElement",
    "Element",
    "Node",
    "IntersectionObserver",
    "MutationObserver",
    "requestAnimationFrame",
    "cancelAnimationFrame",
    outputText,
  )(
    () => ({ motionPaused: { value: false } }),
    exports,
    window,
    { ...events, hidden: false },
    Element,
    Element,
    { DOCUMENT_POSITION_FOLLOWING: 4 },
    IntersectionObserver,
    MutationObserver,
    () => 1,
    () => {},
  );
  const heading = new Element(headingClass);
  const card = new Element("rule-row");
  const root = new Element("page-screen", [heading, card]);
  return {
    directive: exports.pageEntranceDirective,
    root,
    heading,
    card,
    intersections,
  };
}

for (const headingClass of ["page-head", "ledger-heading", "statement-mast"]) {
  test(`${headingClass} 在挂载时立即淡入，交叉观察回调不会重播标题`, () => {
    const { directive, root, heading, card, intersections } =
      createPage(headingClass);
    directive.mounted(root);
    assert.equal(heading.animations.length, 1);
    assert.equal(heading.dataset.pageEntrance, "playing");
    const { frames, options } = heading.animations[0];
    assert.ok(frames.every((frame) => !("transform" in frame)));
    assert.equal(options.delay, 0);
    assert.equal(options.duration, 200);
    assert.equal(intersections[0].targets.has(heading), false);
    assert.equal(intersections[0].targets.has(card), true);

    intersections[0].callback([{ target: heading, isIntersecting: true }]);
    assert.equal(heading.animations.length, 1);
    directive.beforeUnmount(root);
  });
}

test("重新打开页面会重新淡入标题", () => {
  const { directive, root, heading } = createPage("page-head");
  directive.mounted(root);
  directive.beforeUnmount(root);
  directive.mounted(root);
  assert.equal(heading.animations.length, 2);
  directive.beforeUnmount(root);
});

test("减少动态效果时标题直接显示最终状态", () => {
  const { directive, root, heading } = createPage("page-head", true);
  directive.mounted(root);
  assert.equal(heading.animations.length, 0);
  assert.equal(heading.dataset.pageEntrance, "shown");
  directive.beforeUnmount(root);
});
