const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { hasCacheKey } = require('./asset_keys.cjs');

const ROOT = path.join(__dirname, '..');
const SCRIPTS = path.join(ROOT, 'frontend/scripts');
const STYLES = path.join(ROOT, 'frontend/styles');
const readScript = name => fs.readFileSync(path.join(SCRIPTS, name), 'utf8');
const readStyle = name => fs.readFileSync(path.join(STYLES, name), 'utf8');

test('Mio gallery safeHttpUrl rejects dangerous schemes and normalizeUpdateInfo exposes stable fields (#4, #11, #21e)', () => {
  const ctx = {
    window: { DesktopApi: {}, DesktopResults: {}, DesktopCanvas: {} },
    document: { addEventListener() {} },
    setTimeout,
    clearTimeout,
    URL,
    URLSearchParams,
  };
  vm.runInNewContext(readScript('desktop-gallery-mio.js'), ctx);
  const mio = ctx.window.DesktopGalleryMio;
  assert.equal(mio.safeHttpUrl('javascript:alert(1)'), '');
  assert.equal(mio.safeHttpUrl('data:text/html,<script>1</script>'), '');
  assert.equal(mio.safeHttpUrl('https://example.com/a?x=1'), 'https://example.com/a?x=1');
  const norm = mio.normalizeUpdateInfo({
    has_updates: true,
    missing_images: 7,
    new_volumes: 2,
    remote_synced_at: '2026-12-01T00:00:00Z',
  });
  assert.equal(norm.hasUpdates, true);
  assert.equal(norm.missingImages, 7);
  assert.equal(norm.newVolumes, 2);
});

test('auth-api appends Secure attribute on HTTPS and omits it on HTTP (#14)', () => {
  const runAuthLogin = async (protocol) => {
    const pwdInput = { value: 'pw' };
    const doc = {
      documentElement: { dataset: {} },
      cookie: '',
      getElementById: id => (id === 'authPassword' ? pwdInput : null),
    };
    const listeners = {};
    const ctx = {
      window: {
        location: { origin: `${protocol}//example.com`, protocol, pathname: '/desktop.html', search: '', hash: '' },
        localStorage: { getItem: () => '', setItem() {}, removeItem() {} },
        sessionStorage: { getItem: () => '', setItem() {}, removeItem() {} },
        addEventListener: (k, fn) => { listeners[k] = fn; },
        dispatchEvent() {},
        setTimeout: () => 1,
        clearTimeout: () => {},
      },
      localStorage: { getItem: () => '', setItem() {}, removeItem() {} },
      setTimeout: () => 1,
      clearTimeout: () => {},
      document: doc,
      CustomEvent: class CustomEvent { constructor(type, init) { this.type = type; this.detail = init?.detail; } },
      URLSearchParams,
      URL,
      fetch: async (url) => ({
        ok: true,
        status: 200,
        headers: { get: () => 'application/json' },
        json: async () => url.includes('/api/auth/login')
          ? { ok: true, auth_enabled: true, auth_token: 'tok.abc', max_age: 3600 }
          : { ok: true, auth_enabled: true },
      }),
    };
    vm.runInNewContext(readScript('auth-api.js'), ctx);
    await ctx.handleManualAuth();
    return doc.cookie;
  };
  return Promise.all([runAuthLogin('https:'), runAuthLogin('http:')]).then(([httpsCookie, httpCookie]) => {
    assert.match(httpsCookie, /;\s*Secure\b/);
    assert.doesNotMatch(httpCookie, /;\s*Secure\b/);
  });
});

test('DesktopColabAPI normalizes camelCase payloads to snake_case (#21f)', () => {
  const calls = [];
  const ctx = {
    window: {},
    api: {
      json: (url, opts) => {
        calls.push({ url, body: opts?.body ? JSON.parse(opts.body) : null });
        return Promise.resolve({ ok: true });
      },
    },
  };
  vm.runInNewContext(readScript('desktop-colab-api.js'), ctx);
  ctx.window.DesktopColabAPI.wake({
    defaultGpu: 'H100',
    idleTimeoutMinutes: 15,
    persistentWake: false,
    raceAccounts: true,
    serverBundleDir: '/tmp/bundle',
  });
  assert.equal(calls.length, 1);
  assert.deepEqual(calls[0].body, {
    default_gpu: 'H100',
    idle_timeout_minutes: 15,
    persistent_wake: false,
    race_accounts: true,
    server_bundle_dir: '/tmp/bundle',
  });
});

test('DesktopEasyColabH3API upload rejects missing upload_token (#12e)', async () => {
  const ctx = {
    window: {},
    FormData: class FormData { append() {} },
    Blob: class Blob { constructor() { this.size = 10; } },
    api: {
      request: async () => ({
        ok: true,
        status: 200,
        json: async () => ({ ok: true }),
      }),
    },
  };
  vm.runInNewContext(readScript('desktop-easycolab-h3-api.js'), ctx);
  await assert.rejects(
    () => ctx.window.DesktopEasyColabH3API.upload(new ctx.Blob(), 'x.png'),
    /upload_token/,
  );
});

test('H3 canvas forces catalog refresh over stale in-flight request, checks outputSlot, clears empty numbers, and safely disposes without removeEventListener (#12)', async () => {
  const ctxModel = { window: {} };
  vm.runInNewContext(readScript('desktop-easycolab-h3-model.js'), ctxModel);
  const model = ctxModel.window.DesktopEasyColabH3Model;

  let resolveFirst;
  let callIndex = 0;
  const ctx = {
    window: { addEventListener() {} },
    AbortController: class AbortController {
      constructor() { this.signal = {}; }
      abort() {}
    },
    setTimeout: () => 1,
    clearTimeout: () => {},
  };
  vm.runInNewContext(readScript('desktop-canvas-easycolab-h3.js'), ctx);

  const nodes = {
    ec1: { id: 'ec1', type: 'easycolab_h3', modelId: 'minimax_h3_image', parameters: { seed: 42 }, status: 'idle', width: 680, height: 480 },
    img0: { id: 'img0', type: 'image', width: 400, height: 300 },
    img1: { id: 'img1', type: 'image', width: 400, height: 300 },
  };
  const canvasEdges = [
    { from: 'ec1', to: 'img0' },
    { from: 'ec1', to: 'img1' },
  ];
  const nodeEls = new Map();
  const makeStub = () => {
    const leaf = {
      innerHTML: '',
      textContent: '',
      hidden: false,
      disabled: false,
      style: {},
      classList: { toggle() {}, add() {}, remove() {} },
      addEventListener() {},
      setAttribute() {},
      querySelector: () => leaf,
    };
    return leaf;
  };
  const makeEl = () => ({
    querySelector: () => makeStub(),
    querySelectorAll: () => [],
    addEventListener() {},
    style: {},
    offsetHeight: 460,
    scrollHeight: 460,
  });
  nodeEls.set('ec1', makeEl());

  const src = readScript('desktop-canvas-easycolab-h3.js');
  assert.match(src, /force !== true && catalogPromise/);
  assert.match(src, /rawSlot !== undefined && rawSlot !== null/);
  assert.match(src, /delete node\.parameters\[key\]/);
  assert.doesNotThrow(() => {
    const ctrl = ctx.window.DesktopCanvasEasyColabH3.create({
      model,
      api: {
        catalog: (force) => {
          callIndex += 1;
          if (callIndex === 1) return new Promise(r => { resolveFirst = r; });
          return Promise.resolve({ ok: true, connected: Boolean(force), models: { image: [], video: [] } });
        },
      },
      getCanvas: () => ({ nodes, edges: canvasEdges }),
      getNodeState: id => nodes[id] || null,
      getNodeElement: id => nodeEls.get(id) || null,
      getImageReferences: () => [],
      getTextNodes: () => [],
      getNegativeTextNodes: () => [],
      materializeText: () => '',
      applyNodeLayout: () => {},
      updateLinkPath: () => {},
      saveState: () => {},
    });
    ctrl.reconcile();
    if (resolveFirst) resolveFirst({ ok: true, connected: false, models: { image: [], video: [] } });
    ctrl.disposeAll();
  });
});

test('desktop-colab-settings pollEpoch discards stale polling responses (#10)', async () => {
  let resolveFirstStatus;
  let renders = 0;
  let firstCall = true;
  const ctx = {
    window: {},
    setTimeout: () => 1,
    clearTimeout: () => {},
  };
  vm.runInNewContext(readScript('desktop-colab-settings.js'), ctx);
  const ctrl = ctx.window.DesktopColabSettings.create({
    api: {
      status: () => {
        if (firstCall) {
          firstCall = false;
          return new Promise(r => { resolveFirstStatus = r; });
        }
        return Promise.resolve({ ok: true, state: 'connected', active_email: 'b@example.com' });
      },
    },
    h3Api: { catalog: async () => ({ ok: true, models: { video: [], image: [] } }) },
    renderCard: (_t, _b) => '',
    escapeHtml: s => String(s || ''),
    onRender: () => { renders += 1; },
  });

  const p1 = ctrl.refresh(false, { silent: true });
  ctrl.stopPolling();
  resolveFirstStatus({ ok: true, state: 'waking', active_email: 'stale@example.com' });
  await p1;
  assert.equal(renders, 0);
});

test('desktop-liquid.css scopes bare form rules without raising specificity, desktop-controls.css prevents double search outlines, and desktop.html carries cache keys (#19, #21d)', () => {
  const css = readStyle('desktop-liquid.css');
  assert.match(css, /:where\(body\.desk-app\)\s+button,/);
  assert.doesNotMatch(css, /\nbutton,\s*\ninput,\s*\nselect,/);
  assert.doesNotMatch(css, /(?:^|\n)body\.desk-app\s+(?:button|input),/);

  const controlsCss = readStyle('desktop-controls.css');
  for (const wrapper of [
    '.desk-node-context-menu__search',
    '.desk-gallery-search',
    '.desk-gallery-tag-filter',
    '.desk-prompt-library__search',
    '.desk-agent-task-search',
  ]) {
    assert.ok(controlsCss.includes(wrapper), `desktop-controls.css missing focus-visible outline reset for ${wrapper}`);
  }
  assert.match(controlsCss, />\s*input:focus-visible\s*\{\s*outline:\s*none;/);

  const settingsSrc = readScript('desktop-settings.js');
  assert.match(settingsSrc, /async function openWithOptions\(/);
  assert.match(settingsSrc, /let refreshSeq = 0;/);
  assert.match(settingsSrc, /if \(seq !== refreshSeq\) return lastDiagnostics;/);

  const historySrc = readScript('desktop-history.js');
  assert.match(historySrc, /function restoreGalleryControlChrome\(view\)/);
  assert.match(historySrc, /restoreGalleryControlChrome\(galleryView\);\s*\n\s*if \(galleryView === 'loras'\)/);

  const desktopHtml = fs.readFileSync(path.join(ROOT, 'frontend/desktop.html'), 'utf8');
  for (const asset of [
    'styles/desktop-liquid.css',
    'styles/desktop-controls.css',
    'scripts/auth-api.js',
    'scripts/desktop-colab-api.js',
    'scripts/desktop-easycolab-h3-api.js',
    'scripts/desktop-canvas-easycolab-h3.js',
    'scripts/desktop-gallery-mio.js',
    'scripts/desktop-history.js',
    'scripts/desktop-colab-settings.js',
    'scripts/desktop-settings.js',
  ]) {
    assert.ok(hasCacheKey(desktopHtml, asset), `desktop.html missing cache key for ${asset}`);
  }
});
