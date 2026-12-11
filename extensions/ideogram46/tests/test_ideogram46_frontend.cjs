const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT = path.resolve(__dirname, '../../..');
const EXT_SCRIPTS = path.resolve(__dirname, '../frontend/scripts');
const CORE_SCRIPTS = path.join(ROOT, 'frontend/scripts');

function makeContext() {
  const listeners = new Map();
  const dispatched = [];
  const ctx = {
    window: {},
    Promise,
    URL,
    Blob,
    AbortController,
    CustomEvent: class CustomEvent {
      constructor(type, init = {}) {
        this.type = type;
        this.detail = init.detail;
      }
    },
    setTimeout: () => 1,
    clearTimeout: () => {},
    addEventListener: (name, fn) => {
      if (!listeners.has(name)) listeners.set(name, []);
      listeners.get(name).push(fn);
    },
    dispatchEvent: evt => {
      dispatched.push(evt.type);
      for (const fn of listeners.get(evt.type) || []) fn(evt);
    },
    _dispatched: dispatched,
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(path.join(CORE_SCRIPTS, 'desktop-local-extensions.js'), 'utf8'), ctx);
  for (const file of [
    'desktop-ideogram46-model.js',
    'desktop-ideogram46-api.js',
    'desktop-canvas-ideogram46.js',
    'desktop-ideogram46-tools.js',
    'ext-ideogram46.js',
  ]) {
    vm.runInContext(fs.readFileSync(path.join(EXT_SCRIPTS, file), 'utf8'), ctx);
  }
  return ctx;
}

test('DesktopIdeogram46Model normalizes sizes, ratios, steps, and connection policy', () => {
  const ctx = makeContext();
  const M = ctx.DesktopIdeogram46Model;

  const dims45 = M.dimensionsForRatio('4:5');
  assert.deepEqual(JSON.parse(JSON.stringify(dims45)), { width: 912, height: 1136 });
  assert.equal(dims45.width % 16, 0);
  assert.equal(dims45.height % 16, 0);

  const norm = M.normalize({
    type: 'ideogram46',
    imageWidth: 1020,
    imageHeight: 770,
    steps: 99,
    imageCount: 8,
    seed: '42abc',
    magicPromptMode: 'bad',
    snapback: false,
    telegramEnabled: true,
    jobId: 'bad_id',
  });
  assert.equal(norm.width, M.WIDTH);
  assert.equal(norm.height, M.HEIGHT);
  assert.equal(norm.imageWidth, 1024);
  assert.equal(norm.imageHeight, 768);
  assert.equal(norm.ratio, '4:3');
  assert.equal(norm.steps, M.MAX_STEPS);
  assert.equal(norm.imageCount, 4);
  assert.equal(norm.seed, '42');
  assert.equal(norm.magicPromptMode, 'api');
  assert.equal(norm.snapback, false);
  assert.equal(norm.telegramEnabled, true);
  assert.equal(norm.jobId, '');

  for (const src of ['text', 'image', 'image_group', 'layout', 'pose']) {
    const p = M.policy({ type: src }, { type: 'ideogram46' });
    assert.ok(p);
    assert.equal(p.inputRole, src === 'text' ? 'prompt' : 'image');
  }
  assert.equal(M.policy({ type: 'input' }, { type: 'ideogram46' }), null);
  assert.equal(M.policy({ type: 'ideogram46' }, { type: 'ideogram46' }), null);
  assert.equal(M.policy({ type: 'audio' }, { type: 'ideogram46' }), null);
  assert.equal(M.policy({ type: 'ideogram46' }, { type: 'image' }).replaceAllInputs, true);

  const canvas = {
    nodes: { i1: { id: 'i1', type: 'ideogram46' }, t1: { id: 't1', type: 'text' }, img1: { id: 'img1', type: 'image' } },
    edges: [{ from: 't1', to: 'i1' }],
  };
  assert.equal(M.resolveMode(canvas.nodes.i1, canvas), 'text');
  canvas.edges.push({ from: 'img1', to: 'i1' });
  assert.equal(M.resolveMode(canvas.nodes.i1, canvas), 'edit');
});

test('DesktopIdeogram46API uses authenticated client and maps requests cleanly', async () => {
  const ctx = makeContext();
  const calls = [];
  ctx.api = {
    json: async (route, req) => {
      calls.push({ route, method: req?.method || 'GET', body: req?.body ? JSON.parse(req.body) : null });
      return { ok: true, task_id: 'ideogram46_' + 'a'.repeat(32) };
    },
    request: async (url, req) => {
      calls.push({ route: url, method: req.method });
      return { ok: true, status: 200, json: async () => ({ ok: true, upload_token: 'b'.repeat(32) }) };
    },
    blob: async () => ({ size: 16, type: 'image/png' }),
  };
  ctx.DesktopTasks = { createClient: opts => ({ submit: opts.submit, progress: opts.progress, cancel: opts.cancel, result: async () => ({}) }) };
  ctx.DesktopApi = { getStatus: async id => ({ task_id: id, status: 'succeeded' }) };

  await ctx.DesktopIdeogram46API.status(true);
  await ctx.DesktopIdeogram46API.bindModels({ model_dir: '/tmp/w' });
  await ctx.DesktopIdeogram46API.unload();
  await ctx.DesktopIdeogram46API.submit({ prompt: 'hi', magic_prompt_mode: 'api', steps: 12, snapback: true });
  await ctx.DesktopIdeogram46API.cancel('tid1');

  assert.deepEqual(calls.map(c => c.route), [
    '/api/ideogram46/status?refresh=1',
    '/api/ideogram46/bind-models',
    '/api/ideogram46/unload',
    '/api/ideogram46/generate',
    '/api/ideogram46/cancel',
  ]);
  assert.equal(calls[3].body.magic_prompt_mode, 'api');
  assert.equal(calls[3].body.steps, 12);
});

test('DesktopLocalExtensions registers ideogram46 node, model tool, and canvas domain cleanly', async () => {
  const ctx = makeContext();
  const ext = ctx.DesktopLocalExtensions;

  assert.ok(ext.nodeTypes().includes('ideogram46'));
  assert.equal(ext.outputTypeFor('ideogram46'), '');
  assert.equal(ext.isImageOutputSourceType('ideogram46'), false);
  assert.deepEqual(JSON.parse(JSON.stringify(ext.notchedSelectors())), ['.desk-node--ideogram46']);
  assert.equal(ext.matchHistoryProvider('ideogram46-image', 'ideogram46', {}), 'ideogram46');
  assert.equal(ext.historyProviderLabel('ideogram46'), 'Ideogram 4.6');
  assert.equal(ext.resultLabel('ideogram46-image'), 'Ideogram 4.6 · MLX BF16');
  assert.equal(ext.menuItems()[0].paletteGroup, 'image');

  let unloaded = 0;
  let bound = 0;
  ctx.api = {
    json: async (route, req) => {
      if (route.startsWith('/api/ideogram46/status')) {
        return {
          ok: true,
          ready: true,
          environment_ready: true,
          models_ready: true,
          warm: true,
          python_label: 'Python 3.14.7',
          packages: { mlx: '0.32.2', transformers: '5.10.4' },
          llm_config: { provider: 'codex', model: 'gpt-5.4' },
          model_dir_label: 'components/ideogram46/models',
          total_bytes: 26_000_000_000,
          files: { dit: { label: 'DiT', filename: 'ideogram_4.6_bf16.safetensors', exists: true, bytes: 17_000_000_000 } },
          reasons: [],
        };
      }
      if (route === '/api/ideogram46/bind-models') {
        bound += 1;
        return { ok: true, status: { ready: true, warm: false, reasons: [], files: {}, llm_config: {} } };
      }
      if (route === '/api/ideogram46/unload') {
        unloaded += 1;
        return { ok: true, status: { ready: true, warm: false, reasons: [], files: {}, llm_config: {} } };
      }
      return {};
    },
  };

  const tools = ext.createModelTools({ escapeHtml: v => String(v ?? ''), rerender: () => {}, notify: () => {} });
  assert.equal(tools.length, 1);
  assert.equal(tools[0].tab, 'common');
  await tools[0].activate();
  const html = tools[0].render();
  assert.ok(html.includes('Ideogram 4.6（MLX BF16）'));
  assert.ok(html.includes('gpt-5.4'));

  tools[0].handleInput({ target: { closest: sel => (sel === '[data-ideogram46-model-dir]' ? { value: '/tmp/models' } : null) } });
  assert.equal(tools[0].handleClick({ preventDefault: () => {}, target: { closest: sel => (sel === '[data-ideogram46-bind]' ? {} : null) } }), true);
  await new Promise(r => setImmediate(r));
  assert.equal(bound, 1);
  assert.ok(ctx._dispatched.includes('ideogram46-status-changed'));

  assert.equal(tools[0].handleClick({ preventDefault: () => {}, target: { closest: sel => (sel === '[data-ideogram46-unload]' ? {} : null) } }), true);
  await new Promise(r => setImmediate(r));
  assert.equal(unloaded, 1);

  const registeredTasks = [];
  const jobId = 'ideogram46_' + 'e'.repeat(32);
  const node = ctx.DesktopIdeogram46Model.normalize({ id: 'idg1', type: 'ideogram46', jobId, status: 'processing' });
  const textNode = { id: 'txt1', type: 'text', text: 'sunset poster' };
  const outImgNode = { id: 'img_out', type: 'image', x: 0, y: 0, width: 200, height: 200 };
  const canvas = {
    nodes: { idg1: node, txt1: textNode, img_out: outImgNode },
    edges: [{ from: 'txt1', to: 'idg1' }, { from: 'idg1', to: 'img_out', outputSlot: 0 }],
  };
  const fakeEl = {
    addEventListener: () => {},
    querySelector: () => ({
      textContent: '', value: '', checked: false, hidden: false, disabled: false,
      classList: { toggle: () => {} }, querySelector: () => ({ textContent: '' }), style: { setProperty: () => {} },
    }),
    querySelectorAll: () => [],
  };
  const published = [];
  ctx.DesktopApi = {
    getStatus: async id => ({
      task_id: id,
      status: 'succeeded',
      prompt: 'sunset poster',
      result_file: `${id}_1.png`,
      result_files: [`${id}_1.png`],
      image_paths: [`/archive_image/2026-12-11/${id}_1.png`],
    }),
  };
  ctx.DesktopTasks = { createClient: opts => opts };

  const [domain] = ext.createCanvasDomains({
    taskRegistry: { register: (name, entry) => registeredTasks.push({ name, entry }), report: () => {} },
    getCanvas: () => canvas,
    getNodeState: id => canvas.nodes[id],
    getNodeElement: id => (id === 'idg1' ? fakeEl : null),
    getConnectedImageReferences: () => [],
    getConnectedTextNodes: () => [textNode],
    getVisibleInputPrompt: () => 'sunset poster',
    materializeTextNode: n => n.text,
    addNode: () => 'img_new',
    connectNodes: () => {},
    setImageNodeFromResult: async (to, from, output) => { published.push({ to, from, output }); },
    applyNodeLayout: () => {},
    updateLinkPath: () => {},
    save: () => {},
    saveState: () => {},
  });

  assert.equal(registeredTasks[0].name, 'ideogram46');
  assert.ok(domain.nodeHtml(node).includes('desk-node--ideogram46'));
  domain.reconcile();
  await new Promise(r => setTimeout(r, 20));
  assert.equal(published.length, 1);
  assert.equal(published[0].to, 'img_out');
  assert.equal(published[0].from, 'idg1');
  assert.equal(published[0].output.type, 'ideogram46');
  domain.disposeAll();
});

test('DesktopCanvasIdeogram46 handles UI changes, ref reorder, run submit, and output publish', async () => {
  const ctx = makeContext();
  const M = ctx.DesktopIdeogram46Model;
  const node = M.normalize({ id: 'idg2', type: 'ideogram46', referenceOrder: ['r1', 'r2'] });
  const textNode = { id: 'txt2', type: 'text', text: 'portrait edit' };
  const imgIn1 = { id: 'r1', type: 'image', imageData: 'data:image/png;base64,AA==' };
  const imgIn2 = { id: 'r2', type: 'image', imageData: 'data:image/png;base64,BB==' };
  const imgOut = { id: 'out2', type: 'image', x: 0, y: 0, width: 200, height: 200 };
  const canvas = {
    nodes: { idg2: node, txt2: textNode, r1: imgIn1, r2: imgIn2, out2: imgOut },
    edges: [
      { from: 'txt2', to: 'idg2' },
      { from: 'r1', to: 'idg2' },
      { from: 'r2', to: 'idg2' },
      { from: 'idg2', to: 'out2', outputSlot: 0 },
    ],
  };

  const listeners = {};
  const fakeEl = {
    addEventListener: (name, fn) => { listeners[name] = fn; },
    querySelector: () => ({
      textContent: '', value: '', checked: true, hidden: false, disabled: false,
      classList: { toggle: () => {} },
      querySelector: () => ({ textContent: '' }),
      style: { setProperty: () => {} },
    }),
    querySelectorAll: () => [],
  };

  const submittedBodies = [];
  const published = [];
  let pollCount = 0;
  const tid = 'ideogram46_' + 'c'.repeat(32);

  ctx.api = {
    json: async (route, req) => {
      if (route.startsWith('/api/ideogram46/status')) {
        return { ok: true, ready: true, warm: false, reasons: [], llm_config: { provider: 'codex', model: 'gpt-5.4' } };
      }
      if (route === '/api/ideogram46/generate') {
        const body = JSON.parse(req.body);
        submittedBodies.push(body);
        return { ok: true, task_id: tid, status: 'queued' };
      }
      return {};
    },
    request: async () => ({ ok: true, status: 200, json: async () => ({ ok: true, upload_token: 'd'.repeat(32) }) }),
    blob: async () => new Blob([new Uint8Array(12)], { type: 'image/png' }),
  };
  ctx.DesktopApi = {
    getStatus: async id => {
      pollCount += 1;
      return {
        task_id: id,
        status: 'succeeded',
        prompt: 'portrait edit',
        result_file: `${id}_1.png`,
        result_files: [`${id}_1.png`],
        image_paths: [`/archive_image/2026-12-11/${id}_1.png`],
      };
    },
  };
  ctx.DesktopTasks = { createClient: opts => opts };

  const ctrl = ctx.DesktopCanvasIdeogram46.create({
    model: M,
    api: ctx.DesktopIdeogram46API,
    getCanvas: () => canvas,
    getNodeState: id => canvas.nodes[id],
    getNodeElement: id => (id === 'idg2' ? fakeEl : null),
    getImageReferences: () => [
      { id: 'r1', sourceNodeId: 'r1', base64: imgIn1.imageData, name: 'a.png' },
      { id: 'r2', sourceNodeId: 'r2', base64: imgIn2.imageData, name: 'b.png' },
    ],
    getTextNodes: () => [textNode],
    getPrompt: () => 'portrait edit',
    materializeText: n => n.text,
    addNode: () => 'unused',
    connectNodes: () => {},
    setImageFromResult: async (to, from, output) => { published.push({ to, from, output }); },
    applyNodeLayout: () => {},
    updateLinkPath: () => {},
    saveState: () => {},
  });

  ctrl.reconcile();
  // Change ratio via DOM change handler
  listeners.change({
    target: { matches: () => false, dataset: { ideogram46Field: 'ratio' }, value: '16:9' },
  });
  assert.equal(node.imageWidth, 1360);
  assert.equal(node.imageHeight, 768);

  // Move ref 0 down -> swaps r1 and r2
  listeners.click({
    target: { closest: sel => (sel === '[data-ideogram46-ref-up],[data-ideogram46-ref-down]' ? { dataset: { ideogram46RefDown: '0' } } : null) },
  });
  assert.deepEqual(JSON.parse(JSON.stringify(node.referenceOrder)), ['r2', 'r1']);

  // Trigger run -> submits edit task and polls immediately to publish
  listeners.click({
    target: { closest: sel => (sel === '[data-ideogram46-run]' ? {} : null) },
  });
  await new Promise(r => setTimeout(r, 40));

  assert.equal(submittedBodies.length, 1);
  assert.equal(submittedBodies[0].mode, 'edit');
  assert.equal(submittedBodies[0].snapback, true);
  assert.equal(submittedBodies[0].steps, 12);
  assert.equal(submittedBodies[0].reference_upload_tokens.length, 2);
  assert.equal(pollCount, 1);
  assert.equal(published.length, 1);
  assert.equal(published[0].to, 'out2');
  assert.equal(published[0].output.type, 'ideogram46');
  ctrl.disposeAll();
});

test('desktop-ideogram46.css yields specificity and z-index to shared material progress rules', () => {
  const cssPath = path.resolve(__dirname, '../frontend/styles/desktop-ideogram46.css');
  const css = fs.readFileSync(cssPath, 'utf8');
  const progressMatch = css.match(/body\.desk-app\s+\.desk-ideogram46__progress\s*\{([^}]*)\}/);

  assert.ok(progressMatch, 'expected body.desk-app .desk-ideogram46__progress rule');
  assert.equal(/\.desk-node--ideogram46\s*>\s*\.desk-ideogram46__progress/.test(css), false);
  assert.equal(/z-index\s*:\s*8\b/.test(progressMatch[1]), false);
});
