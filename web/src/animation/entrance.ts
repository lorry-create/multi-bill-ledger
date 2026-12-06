import { motionPaused } from "../motion";

export const arrive = "cubic-bezier(0.22, 1, 0.36, 1)";
type EntranceOptions = {
  frames: Keyframe[];
  duration?: number;
  delay?: number;
  immediate?: boolean;
  easing?: string;
  finishOnFocus?: boolean;
  state?: (value: "pending" | "playing" | "shown") => void;
};
type Entrance = {
  element: HTMLElement;
  animation: Animation;
  options: EntranceOptions;
  playing: boolean;
  dispose: () => void;
};
const entrances = new Map<HTMLElement, Entrance>();
let observer: IntersectionObserver | undefined;

function enabled() {
  return !motionPaused.value && !document.hidden;
}

function start(entry: Entrance) {
  if (entry.playing) return;
  if (!enabled() || withinPageTransition(entry.element)) return entry.dispose();
  entry.playing = true;
  entry.element.style.willChange = ["opacity", "transform"]
    .filter((property) =>
      entry.options.frames.some((frame) => property in frame),
    )
    .join(", ");
  entry.options.state?.("playing");
  entry.animation.play();
}

function withinPageTransition(element: HTMLElement) {
  return Boolean(
    element.parentElement?.closest('[data-page-transition="playing"]'),
  );
}

// Prepare the first frame before the first IntersectionObserver callback.
export function enter(
  element: HTMLElement,
  options: EntranceOptions,
): () => void {
  entrances.get(element)?.dispose();
  if (!enabled() || !element.animate || withinPageTransition(element)) {
    options.state?.("shown");
    return () => {};
  }
  const animation = element.animate(options.frames, {
    duration: options.duration ?? 400,
    delay: Math.min(160, Math.max(0, options.delay ?? 0)),
    easing: options.easing ?? arrive,
    fill: "both",
  });
  animation.pause();
  animation.currentTime = 0;
  let disposed = false;
  const dispose = () => {
    if (disposed) return;
    disposed = true;
    observer?.unobserve(element);
    entrances.delete(element);
    element.style.removeProperty("will-change");
    element.removeEventListener("focusin", dispose);
    options.state?.("shown");
    animation.cancel();
  };
  const entry: Entrance = {
    element,
    animation,
    options,
    playing: false,
    dispose,
  };
  entrances.set(element, entry);
  animation.finished.then(dispose, () => {});
  if (options.finishOnFocus !== false)
    element.addEventListener("focusin", dispose);
  options.state?.("pending");
  if (options.immediate || !window.IntersectionObserver) start(entry);
  else {
    observer ??= new IntersectionObserver(
      (entries) => {
        for (const event of entries) {
          const entry = entrances.get(event.target as HTMLElement);
          if (!entry) continue;
          if (event.isIntersecting) start(entry);
          else if (entry.playing) entry.dispose();
        }
      },
      { rootMargin: "32px 0px", threshold: 0 },
    );
    observer.observe(element);
  }
  return dispose;
}

function settleDisabled() {
  if (!enabled()) for (const entry of [...entrances.values()]) entry.dispose();
}
window.addEventListener("ledger-motion-change", settleDisabled);
document.addEventListener("visibilitychange", settleDisabled);
