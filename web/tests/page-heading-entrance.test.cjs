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
      this.style = { removeProperty() {} };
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
        paused: false,
        plays: 0,
        cancelled: false,
        pause() {
          this.paused = true;
        },
        play() {
          this.plays++;
          this.paused = false;
        },
        cancel() {
          this.cancelled = true;
        },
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
    (() => {
      const entranceExports = {};
      const source = ts.transpileModule(
        readFileSync(require.resolve("../src/animation/entrance.ts"), "utf8"),
        {
          compilerOptions: {
            target: ts.ScriptTarget.ES2022,
            module: ts.ModuleKind.CommonJS,
          },
        },
      ).outputText;
      new Function(
        "require",
        "exports",
        "window",
        "document",
        "IntersectionObserver",
        source,
      )(
        () => ({ motionPaused: { value: reducedMotion } }),
        entranceExports,
        window,
        { ...events, hidden: false },
        IntersectionObserver,
      );
      return () => entranceExports;
    })(),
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

test("内容在首次绘制前准备起点，进入视口只播放一次，卸载释放动画", () => {
  const { directive, root, card, intersections } = createPage("page-head");
  directive.mounted(root);
  const animation = card.animations[0];
  assert.equal(card.dataset.pageEntrance, "pending");
  assert.equal(animation.currentTime, 0);
  assert.equal(animation.paused, true);
  assert.equal(animation.options.fill, "both");
  intersections[0].callback([{ target: card, isIntersecting: true }]);
  intersections[0].callback([{ target: card, isIntersecting: true }]);
  assert.equal(animation.plays, 1);
  assert.equal(card.dataset.pageEntrance, "playing");
  directive.beforeUnmount(root);
  assert.equal(animation.cancelled, true);
  assert.equal(card.dataset.pageEntrance, "shown");
  assert.equal(intersections[0].targets.size, 0);
});
