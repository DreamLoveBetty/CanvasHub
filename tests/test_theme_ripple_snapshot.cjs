const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { hasCacheKey } = require('./asset_keys.cjs');

const root = path.resolve(__dirname, '..');
const read = file => fs.readFileSync(path.join(root, file), 'utf8');

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((ok, fail) => { resolve = ok; reject = fail; });
  return { promise, resolve, reject };
}

function load({ viewTransitions = true } = {}) {
  const log = [];
  const animations = [];
  const transitions = [];
  const element = tag => ({
    tag,
    dataset: {},
    style: {},
    attributes: {},
    isConnected: false,
    setAttribute(name, value) { this.attributes[name] = value; },
    getAttribute(name) { return this.attributes[name]; },
    remove() { this.isConnected = false; log.push(['remove', this.className || this.attributes.class || tag]); },
    getContext: () => ({
      setTransform() {}, clearRect() {}, save() {}, restore() {}, clip() {},
      stroke() { log.push(['stroke']); },
    }),
    toDataURL() {
      log.push(['toDataURL']);
      return 'data:image/png;base64,UNEXPECTED';
    },
  });
  const documentElement = {
    dataset: {},
    animate(keyframes, options) {
      const animation = {
        keyframes, options, currentTime: 0, playState: 'running',
        pause() { this.playState = 'paused'; },
        cancel() { this.playState = 'idle'; log.push(['cancel', options.pseudoElement]); },
      };
      animations.push(animation);
      return animation;
    },
  };
  const document = {
    documentElement,
    body: { appendChild(node) { node.isConnected = true; log.push(['append', node.className || node.attributes.class]); } },
    createElement: tag => element(tag),
    createElementNS: (ns, tag) => {
      log.push(['createElementNS', tag]);
      return element(tag);
    },
  };
  if (viewTransitions) {
    document.startViewTransition = update => {
      const ready = deferred();
      const finished = deferred();
      const transition = {
        update, ready, finished,
        skipped: false,
        skipTransition() { this.skipped = true; finished.resolve(); },
        get readyPromise() { return ready.promise; },
      };
      transitions.push(transition);
      return { ready: ready.promise, finished: finished.promise, skipTransition: () => transition.skipTransition() };
    };
  }
  const window = {
    innerWidth: 1000,
    innerHeight: 600,
    devicePixelRatio: 2,
    CSS: { supports: () => true },
  };
  const sandbox = {
    window, document,
    Path2D: class { constructor(d) { this.d = d; } },
    getComputedStyle: () => ({ getPropertyValue: () => '' }),
  };
  vm.runInNewContext(read('frontend/scripts/desktop-theme-ripple.js'), sandbox);
  vm.runInNewContext(read('frontend/scripts/desktop-theme-ripple-snapshot.js'), sandbox);
  return { Snapshot: window.DesktopThemeRippleSnapshot, Ripple: window.DesktopThemeRipple, document, log, animations, transitions };
}

const flush = () => new Promise(resolve => setImmediate(resolve));
const ease = p => p;

test('clip keyframes trace the wobbling outline from nothing to past the corners', () => {
  const { Snapshot } = load();
  const frames = Snapshot.clipKeyframes({ x: 0, y: 0 }, 1200, 1400, ease, [0, 0, 0], 4);
  assert.equal(frames.length, 5);
  assert.ok(frames.every(frame => /^path\("M.+Z"\)$/.test(frame.clipPath)));
  assert.match(frames[0].clipPath, /^path\("M0 0Q0 0 0 0/, 'starts as a point at the origin');
  assert.notEqual(frames[2].clipPath, frames[3].clipPath);
});

test('a snapshot run applies the theme in the transition, scrubs the clip without PNG/SVG displacement overhead, and cleans up', async () => {
  const { Snapshot, document, log, animations, transitions } = load();
  assert.equal(Snapshot.supported(), true);
  assert.equal(load({ viewTransitions: false }).Snapshot.supported(), false);
  let applied = 0;
  const run = Snapshot.create({ origin: { x: 980, y: 20 }, endRadius: 1000, fromTheme: 'light', duration: 1400, ease, apply: () => { applied += 1; }, phases: [0, 0, 0] });
  assert.equal(document.documentElement.dataset.themeRipple, 'snapshot');
  assert.equal(run.canvas.style.viewTransitionName, Snapshot.EDGE_NAME);
  run.frame(0.1, 0.1, 0.14);
  assert.equal(animations.length, 0, 'frames before ready are buffered');
  assert.equal(run.isReady(), false, 'the run cannot be shown before the new state is captured');
  transitions[0].update();
  assert.equal(applied, 1);
  assert.equal(run.canvas.isConnected, true, 'the edge joins the new state inside the update callback');
  transitions[0].ready.resolve();
  await flush();
  const [hold, clip] = animations;
  assert.equal(hold.options.pseudoElement, '::view-transition-group(root)');
  assert.ok(hold.options.duration > 1400, 'the hold outlives the run');
  assert.equal(clip.options.pseudoElement, '::view-transition-new(root)');
  assert.equal(clip.playState, 'paused');
  assert.equal(clip.currentTime, 140, 'the buffered frame is replayed once ready');
  assert.equal(run.isReady(), true);
  assert.equal(log.some(([name]) => name === 'toDataURL' || name === 'createElementNS'), false, 'zero per-frame PNG encoding or SVG filter overhead');
  run.frame(0.5, 0.5, 0.7);
  assert.equal(clip.currentTime, 700);
  assert.equal(log.filter(([name]) => name === 'toDataURL').length, 0);
  run.dispose();
  assert.equal(transitions[0].skipped, true);
  assert.equal(clip.playState, 'idle');
  assert.equal(document.documentElement.dataset.themeRipple, undefined);
  assert.equal(run.canvas.isConnected, false);
  assert.ok(log.some(([name, what]) => name === 'remove' && what === 'desk-theme-ripple-edge'));
  run.frame(0.9, 0.9, 1.2);
  assert.equal(clip.currentTime, 700, 'frames after dispose are ignored');
});

test('a run disposed before its update callback still applies the theme but mounts nothing', async () => {
  const { Snapshot, transitions } = load();
  let applied = 0;
  const run = Snapshot.create({ origin: { x: 0, y: 0 }, endRadius: 500, duration: 1400, ease, apply: () => { applied += 1; } });
  run.dispose();
  transitions[0].update();
  assert.equal(applied, 1);
  assert.equal(run.canvas.isConnected, false);
  assert.equal(run.isReady(), true, 'a settled run never holds the clock back');
});

test('a transition skipped before ready still releases the clock', async () => {
  const { Snapshot, transitions } = load();
  const run = Snapshot.create({ origin: { x: 0, y: 0 }, endRadius: 500, duration: 700, ease, apply() {} });
  assert.equal(run.isReady(), false);
  transitions[0].ready.reject(new Error('skipped'));
  transitions[0].finished.resolve();
  await flush();
  assert.equal(run.isReady(), true);
});

test('preferences prefer the snapshot path, CSS skips SVG displacement filter, and cache keys match', () => {
  const preferences = read('frontend/scripts/desktop-preferences.js');
  assert.match(preferences, /const useSnapshot = Boolean\(snapshot\?\.supported\?\.\(\)\);/);
  assert.match(preferences, /apply: \(\) => \{\n\s*if \(state\.theme === targetTheme\) applyTheme\(targetTheme\);/);
  assert.match(preferences, /if \(!useSnapshot\) applyTheme\(targetTheme\);/);
  assert.match(preferences, /catch \(error\) \{\n\s*\/\/ Never leave the page frozen mid-reveal[^\n]*\n\s*finishThemeReveal\(run, true\);/);

  const liquid = read('frontend/styles/desktop-liquid.css');
  const ruleMatch = liquid.match(/:root\[data-theme-ripple="snapshot"\]::view-transition-old\(root\),\n:root\[data-theme-ripple="snapshot"\]::view-transition-new\(root\) \{[^}]*\}/);
  assert.ok(ruleMatch, 'snapshot view-transition rule exists');
  assert.match(ruleMatch[0], /animation: none;\s*mix-blend-mode: normal;/);
  assert.doesNotMatch(liquid, /deskThemeRippleRefraction/);
  assert.doesNotMatch(read('frontend/styles/desktop-geometry.css'), /desk-theme-ripple-filter/);

  const html = read('frontend/desktop.html');
  assert.ok(hasCacheKey(html, 'scripts/desktop-theme-ripple-snapshot.js'));
  const at = file => html.indexOf(`scripts/${file}?v=`);
  assert.ok(at('desktop-theme-ripple.js') < at('desktop-theme-ripple-snapshot.js'));
  assert.ok(at('desktop-theme-ripple-snapshot.js') < at('desktop-preferences.js'));
});
