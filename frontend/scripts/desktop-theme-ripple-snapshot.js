// Day/night reveal ripple, snapshot path: a View Transition keeps the real outgoing page
// outside the ripple while the incoming page is clipped cleanly to the wobbling outline.
// desktop-preferences.js owns the run and calls frame()/dispose() exactly as for the
// fallback overlay in desktop-theme-ripple.js, whose outline maths and edge painter this
// path shares. The clip is a paused Web Animation on ::view-transition-new(root) scrubbed
// per frame (avoiding per-frame full-viewport SVG displacement/PNG re-encoding overhead).
(function () {
  const EDGE_NAME = 'desk-theme-ripple-edge';
  const ROOT_FLAG = 'themeRipple';
  const CLIP_KEYFRAMES = 60;
  const CLIP_POINTS = 56;
  // The hold animation keeps the transition alive past the run, which ends it explicitly.
  const HOLD_MARGIN_MS = 600;

  const ripple = () => window.DesktopThemeRipple;

  function supported() {
    return typeof document.startViewTransition === 'function'
      && typeof document.documentElement?.animate === 'function'
      && Boolean(ripple()?.supported?.());
  }

  function clipKeyframes(origin, reach, duration, ease, phases, steps = CLIP_KEYFRAMES) {
    const R = ripple();
    const frames = [];
    for (let step = 0; step <= steps; step += 1) {
      const progress = step / steps;
      const points = R.outline(origin, reach * ease(progress), (progress * duration) / 1000, phases, CLIP_POINTS);
      frames.push({ clipPath: `path("${R.blobPath(points)}")` });
    }
    return frames;
  }

  function create({ origin, endRadius, fromTheme = 'light', duration, ease, apply, phases } = {}) {
    const R = ripple();
    const runPhases = phases || R.randomPhases();
    const reach = R.reachFor(endRadius);
    const width = window.innerWidth;
    const height = window.innerHeight;
    const root = document.documentElement;
    const edge = R.createEdge({ fromTheme, width, height });
    edge.canvas.style.viewTransitionName = EDGE_NAME;
    let clip = null;
    let hold = null;
    let pending = null;
    let disposed = false;
    let settled = false;

    function cleanup() {
      settled = true;
      clip?.cancel();
      hold?.cancel();
      edge.dispose();
      if (root.dataset[ROOT_FLAG] === 'snapshot') delete root.dataset[ROOT_FLAG];
    }

    function frame(progress, eased, seconds) {
      if (disposed) return;
      if (!clip) {
        pending = [progress, eased, seconds];
        return;
      }
      clip.currentTime = progress * duration;
      edge.paint(R.outline(origin, reach * eased, seconds, runPhases), R.bandStrength(progress));
    }

    root.dataset[ROOT_FLAG] = 'snapshot';
    const transition = document.startViewTransition(() => {
      apply();
      if (!disposed) document.body.appendChild(edge.canvas);
    });
    transition.ready.then(() => {
      if (disposed) return;
      hold = root.animate([{ opacity: 1 }, { opacity: 1 }], {
        duration: duration + HOLD_MARGIN_MS,
        pseudoElement: '::view-transition-group(root)',
      });
      clip = root.animate(clipKeyframes(origin, reach, duration, ease, runPhases), {
        duration,
        fill: 'both',
        pseudoElement: '::view-transition-new(root)',
      });
      clip.pause();
      if (pending) frame(...pending);
    }).catch(() => {});
    // A skipped transition (hidden tab, a newer transition) still runs apply(); just tidy up.
    transition.finished.catch(() => {}).finally(cleanup);

    function dispose() {
      if (disposed) return;
      disposed = true;
      transition.skipTransition();
      cleanup();
    }

    // False until the new-state snapshot exists: the run's clock must not start before it,
    // or a slow capture (repainting the page in the new theme) eats the whole reveal.
    const isReady = () => clip !== null || settled;

    return Object.freeze({ frame, dispose, isReady, canvas: edge.canvas });
  }

  window.DesktopThemeRippleSnapshot = Object.freeze({
    create,
    supported,
    clipKeyframes,
    EDGE_NAME,
  });
})();
