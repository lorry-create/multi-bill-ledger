const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { test } = require("node:test");
const ts = require("typescript");

function createEnvironment(reduced = false) {
  const listeners = new Map();
  const events = {
    addEventListener(type, callback) {
      listeners.set(type, callback);
    },
    removeEventListener() {},
  };
  const document = { ...events, hidden: false };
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
  }
  const window = { ...events, IntersectionObserver };
  class Element {
    constructor(parent = null) {
      this.parentElement = parent;
      this.dataset = {};
      this.animations = [];
      this.listeners = new Map();
      this.style = {
        removeProperty(key) {
          if (key === "will-change") delete this.willChange;
        },
      };
    }
    closest() {
      if (this.dataset.pageTransition === "playing") return this;
      return this.parentElement?.closest() ?? null;
    }
    addEventListener(type, callback) {
      this.listeners.set(type, callback);
    }
    removeEventListener(type) {
      this.listeners.delete(type);
    }
    animate(frames, options) {
      let finish;
      const animation = {
        frames,
        options,
        plays: 0,
        cancelled: false,
        finished: new Promise((resolve) => {
          finish = resolve;
        }),
        pause() {},
        play() {
          this.plays++;
        },
        cancel() {
          this.cancelled = true;
        },
        finish() {
          finish();
        },
      };
      this.animations.push(animation);
      return animation;
    }
  }
  const modules = {};
  function load(path, dependencies) {
    const source = ts.transpileModule(
      readFileSync(require.resolve(path), "utf8"),
      {
        compilerOptions: {
          target: ts.ScriptTarget.ES2022,
          module: ts.ModuleKind.CommonJS,
        },
      },
    ).outputText;
    const exports = {};
    new Function(
      "require",
      "exports",
      "window",
      "document",
      "IntersectionObserver",
      source,
    )(
      (name) => dependencies[name],
      exports,
      window,
      document,
      IntersectionObserver,
    );
    return exports;
  }
  modules.entrance = load("../src/animation/entrance.ts", {
    "../motion": { motionPaused: { value: reduced } },
  });
  const directive = load("../src/directives/pageEntrance.ts", {
    "../animation/entrance": modules.entrance,
  }).pageEntranceDirective;
  return {
    directive,
    enter: modules.entrance.enter,
    root: new Element(),
    Element,
    document,
    listeners,
    intersections,
  };
}

test("导航切换在最终位置淡入 1.05 秒，整页没有变换或位置跳变", () => {
  const { directive, root, Element, intersections } = createEnvironment();
  const heading = new Element(root);
  directive.mounted(root);
  assert.equal(root.animations.length, 1);
  assert.equal(root.dataset.pageTransition, "playing");
  assert.equal(root.animations[0].options.duration, 1050);
  assert.equal(root.animations[0].options.delay, 0);
  assert.equal(
    root.animations[0].options.easing,
    "cubic-bezier(0.25, 0, 0.2, 1)",
  );
  assert.ok(
    root.animations[0].frames.every((frame) => !("transform" in frame)),
  );
  assert.equal(root.style.willChange, "opacity");
  assert.equal(root.animations[0].plays, 1);
  assert.equal(heading.animations.length, 0);
  assert.equal(intersections.length, 0);
  directive.beforeUnmount(root);
});

test("再次进入同一板块重新入场，离页取消旧动画", () => {
  const { directive, root } = createEnvironment();
  directive.mounted(root);
  const old = root.animations[0];
  directive.beforeUnmount(root);
  assert.equal(old.cancelled, true);
  assert.equal(root.style.willChange, undefined);
  directive.mounted(root);
  assert.equal(root.animations.length, 2);
  assert.equal(root.animations[1].plays, 1);
  directive.beforeUnmount(root);
});

test("连续切换直接播放新板块，不等待旧板块动画结束", () => {
  const { directive, root, Element } = createEnvironment();
  directive.mounted(root);
  const next = new Element();
  directive.beforeUnmount(root);
  directive.mounted(next);
  assert.equal(root.animations[0].cancelled, true);
  assert.equal(next.dataset.pageTransition, "playing");
  assert.equal(next.animations[0].plays, 1);
  directive.beforeUnmount(next);
});

test("整页入场接管已准备的卡片动画，避免双重位移和淡入", () => {
  const { directive, enter, root, Element, intersections } =
    createEnvironment();
  const card = new Element(root);
  let state;
  enter(card, {
    frames: [{ opacity: 0.6 }, { opacity: 1 }],
    state(value) {
      state = value;
    },
  });
  assert.equal(state, "pending");
  directive.mounted(root);
  intersections[0].callback([{ target: card, isIntersecting: true }]);
  assert.equal(state, "shown");
  assert.equal(card.animations[0].cancelled, true);
  assert.equal(card.animations[0].plays, 0);
  assert.equal(root.dataset.pageTransition, "playing");
  directive.beforeUnmount(root);
});

test("入场期间加载的新卡片随整页出现，不启动另一轮动画", () => {
  const { directive, enter, root, Element } = createEnvironment();
  directive.mounted(root);
  const card = new Element(root);
  let state;
  enter(card, {
    frames: [{ opacity: 0.6 }, { opacity: 1 }],
    state(value) {
      state = value;
    },
  });
  assert.equal(card.animations.length, 0);
  assert.equal(state, "shown");
  directive.beforeUnmount(root);
});

test("整页淡入结束后释放图层提示，恢复独立卡片入场", async () => {
  const { directive, enter, root, Element, intersections } =
    createEnvironment();
  directive.mounted(root);
  root.animations[0].finish();
  await Promise.resolve();
  assert.equal(root.dataset.pageTransition, "shown");
  assert.equal(root.animations[0].cancelled, true);
  assert.equal(root.style.willChange, undefined);
  const card = new Element(root);
  const dispose = enter(card, { frames: [{ opacity: 0.6 }, { opacity: 1 }] });
  intersections[0].callback([{ target: card, isIntersecting: true }]);
  assert.equal(card.animations[0].plays, 1);
  dispose();
  directive.beforeUnmount(root);
});

test("减少动态效果时直接呈现板块", () => {
  const { directive, root } = createEnvironment(true);
  directive.mounted(root);
  assert.equal(root.animations.length, 0);
  assert.equal(root.dataset.pageTransition, "shown");
  directive.beforeUnmount(root);
});

test("切到后台时结束导航入场并释放图层", () => {
  const { directive, root, document, listeners } = createEnvironment();
  directive.mounted(root);
  document.hidden = true;
  listeners.get("visibilitychange")();
  assert.equal(root.dataset.pageTransition, "shown");
  assert.equal(root.animations[0].cancelled, true);
  assert.equal(root.style.willChange, undefined);
  directive.beforeUnmount(root);
});

test("导航入场不会因焦点进入内容区而突然完成", () => {
  const { directive, root } = createEnvironment();
  directive.mounted(root);
  root.listeners.get("focusin")?.();
  assert.equal(root.dataset.pageTransition, "playing");
  assert.equal(root.animations[0].cancelled, false);
  directive.beforeUnmount(root);
});

test("独立卡片仍在键盘聚焦时显现，卡片变换只用于自身图层", () => {
  const { enter, root, intersections } = createEnvironment();
  const dispose = enter(root, {
    frames: [
      { opacity: 0.6, transform: "translateX(-14px)" },
      { opacity: 1, transform: "translateX(0)" },
    ],
  });
  intersections[0].callback([{ target: root, isIntersecting: true }]);
  assert.equal(root.style.willChange, "opacity, transform");
  root.listeners.get("focusin")();
  assert.equal(root.animations[0].cancelled, true);
  assert.equal(root.style.willChange, undefined);
  dispose();
});
