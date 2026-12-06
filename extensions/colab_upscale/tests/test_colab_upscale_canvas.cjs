const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const EXT_ROOT = path.resolve(__dirname, '..');
const REPO_ROOT = path.resolve(EXT_ROOT, '../..');

const readExt = rel => fs.readFileSync(path.join(EXT_ROOT, rel), 'utf8');
const readRepo = rel => fs.readFileSync(path.join(REPO_ROOT, rel), 'utf8');

function loadModelContext(extra = {}) {
  const ctx = { window: {}, ...extra };
  ctx.window = ctx;
  vm.createContext(ctx);
  vm.runInContext(readExt('frontend/scripts/desktop-colab-upscale-model.js'), ctx);
  return ctx;
}

class FakeElement {
  constructor(tag, attrs = {}) {
    this.tagName = String(tag || 'DIV').toUpperCase();
    this.dataset = {};
    this.style = {};
    this.attributes = { ...attrs };
    this.classes = new Set(String(attrs.class || '').split(/\s+/).filter(Boolean));
    this.children = [];
    this.parentElement = null;
    this.isConnected = true;
    this._innerHTML = '';
    this.textContent = '';
    this.value = '';
    this.checked = false;
    this.disabled = false;
    this.hidden = false;
    this.scrollHeight = 460;
    this._listeners = new Map();
  }

  get className() {
    return [...this.classes].join(' ');
  }

  set className(val) {
    this.classes = new Set(String(val || '').split(/\s+/).filter(Boolean));
  }

  get classList() {
    return {
      add: (...names) => names.forEach(n => this.classes.add(n)),
      remove: (...names) => names.forEach(n => this.classes.delete(n)),
      contains: name => this.classes.has(name),
      toggle: (name, force) => {
        if (force === undefined) {
          if (this.classes.has(name)) {
            this.classes.delete(name);
            return false;
          }
          this.classes.add(name);
          return true;
        }
        if (force) this.classes.add(name);
        else this.classes.delete(name);
        return Boolean(force);
      },
    };
  }

  set innerHTML(val) {
    this._innerHTML = String(val || '');
  }

  get innerHTML() {
    return this._innerHTML;
  }

  setAttribute(k, v) {
    this.attributes[k] = String(v);
    if (k === 'class') this.className = v;
  }

  removeAttribute(k) {
    delete this.attributes[k];
  }

  addEventListener(type, fn) {
    const list = this._listeners.get(type) || [];
    list.push(fn);
    this._listeners.set(type, list);
  }

  querySelector(selector) {
    if (!selector) return null;
    const parts = selector.trim();
    if (parts === '.desk-colab-upscale__status' || parts === '[data-colab-upscale-status-btn]') {
      return this._ensureChild('statusBtn');
    }
    const map = {
      '[data-colab-upscale-title]': 'titleEl',
      '[data-colab-upscale-subtitle]': 'subtitleEl',
      '[data-colab-upscale-mode-row]': 'modeRow',
      '[data-colab-upscale-source]': 'sourceEl',
      '[data-colab-upscale-model-wrap]': 'modelWrap',
      '[data-colab-upscale-fields]': 'fieldsEl',
      '[data-colab-upscale-runtime]': 'runtimeEl',
      '[data-colab-upscale-resend]': 'resendBtn',
      '.desk-colab-upscale__run': 'runBtn',
      '.desk-generation-action__label': 'runLabel',
      '.desk-colab-upscale__summary': 'summaryEl',
      '[data-colab-upscale-progress]': 'progressEl',
      '[data-colab-upscale-bar]': 'barEl',
      '[data-colab-upscale-percent]': 'pctEl',
      '[data-colab-upscale-stage]': 'stageEl',
      '[data-colab-upscale-field="modelId"]': 'modelSelect',
      '[data-colab-upscale-toggle="telegramEnabled"]': 'tgCheck',
      '[data-colab-upscale-toggle="auto_sleep"]': 'sleepCheck',
    };
    if (parts in map) return this._ensureChild(map[parts]);
    return null;
  }

  querySelectorAll(selector) {
    if (selector === 'select.desk-select') return [this._ensureChild('modelSelect')];
    return [];
  }

  _ensureChild(key) {
    if (!this._named) this._named = {};
    if (!this._named[key]) {
      const child = new FakeElement('div');
      child.firstElementChild = new FakeElement('span');
      this._named[key] = child;
    }
    return this._named[key];
  }

  get firstElementChild() {
    return this._firstChild ?? new FakeElement('span');
  }

  set firstElementChild(v) {
    this._firstChild = v;
  }
}

test('DesktopColabUpscaleModel normalizes parameters, active statuses, and connection policies', () => {
  const ctx = loadModelContext();
  const M = ctx.window.DesktopColabUpscaleModel;

  assert.equal(M.TYPE, 'colab_upscale');
  assert.equal(M.WIDTH, 440);
  assert.equal(M.MIN_HEIGHT, 360);
  assert.equal(M.HEIGHT, 430);
  assert.equal(M.active('processing'), true);
  assert.equal(M.active('running'), true);
  assert.equal(M.active('succeeded'), false);

  const imgNode = M.normalize({
    id: 'cu_1',
    type: 'colab_upscale',
    mediaKind: 'image',
    parameters: { scale: '4x', creativity: 99, tile_batch_size: 0, precision: 'int8' },
  });
  assert.equal(imgNode.modelId, 'kandinsky_image_sr');
  assert.equal(imgNode.parameters.scale, '4x');
  assert.equal(imgNode.parameters.creativity, 8);
  assert.equal(imgNode.parameters.tile_batch_size, 1);
  assert.equal(imgNode.parameters.precision, 'int8');

  const vsrParams = M.normalizeParameters('kandinsky_video_sr', {
    scale: '2.25x',
    window_frames: 999,
    overlap: 0.9,
    fps: 90,
    stitch: 'latent',
  });
  assert.equal(vsrParams.scale, '2.25x');
  assert.equal(vsrParams.window_frames, 361);
  assert.equal(vsrParams.overlap, 0.5);
  assert.equal(vsrParams.fps, 60);
  assert.equal(vsrParams.stitch, 'latent');

  const recaParams = M.normalizeParameters('recavsr_upscaler', {
    scale: '1.5x',
    color_fix: 'wavelet',
    encoder: 'hevc nvenc',
  });
  assert.equal(recaParams.scale, '1.5x');
  assert.equal(recaParams.color_fix, 'wavelet');
  assert.equal(recaParams.encoder, 'hevc nvenc');

  for (const srcType of ['image', 'image_group', 'video', 'video_compose']) {
    assert.ok(M.targets[srcType].includes('colab_upscale'));
    assert.ok(M.policy({ id: 'src', type: srcType }, { id: 'cu_1', type: 'colab_upscale' }, {}, []));
  }
  assert.equal(M.policy({ id: 'src', type: 'text' }, { id: 'cu_1', type: 'colab_upscale' }, {}, []), null);

  // Cycle rejection.
  const cycleEdges = [{ from: 'out_1', to: 'src_1' }];
  const cycleRes = M.policy({ id: 'src_1', type: 'image' }, { id: 'out_1', type: 'colab_upscale' }, {}, cycleEdges);
  assert.ok(cycleRes?.reject);

  // Locked output mismatch rejection.
  const lockedImg = { id: 'cu_1', type: 'colab_upscale', lockedKind: 'image' };
  assert.ok(M.policy(lockedImg, { id: 'v1', type: 'video' }, {}, [])?.reject);
  assert.ok(M.policy(lockedImg, { id: 'i1', type: 'image' }, {}, []));
  assert.equal(M.policy(lockedImg, { id: 'v1', type: 'video' }, {}, []).single, undefined);
});

test('DesktopCanvasColabUpscale locks/unlocks modes, renders accurate catalog fields, and runs end-to-end', async () => {
  const scheduledCallbacks = [];
  const ctx = loadModelContext({
    setTimeout: fn => {
      scheduledCallbacks.push(fn);
      return scheduledCallbacks.length;
    },
    clearTimeout: () => {},
  });
  ctx.document = { activeElement: null };
  let selectEnhanceCalls = 0;
  let selectSyncCalls = 0;
  const submittedPayloads = [];
  const uploadedBlobs = [];
  const addedNodes = [];
  const connectedPairs = [];
  const videoRefreshes = [];
  const imagePublishes = [];
  const reportedTasks = [];
  vm.runInContext(readRepo('frontend/scripts/desktop-tasks.js'), ctx);
  const realTaskRegistry = ctx.window.DesktopTasks.createRegistry({
    reportStatus: item => reportedTasks.push(item),
  });

  const catalogMock = {
    configured: true,
    connected: true,
    connection_source: 'managed_colab',
    colab: { waking: false, state: 'connected', has_accounts: true },
    gpu: {
      gpu_name: 'NVIDIA RTX PRO 6000',
      vram_free_gb: 34.5,
      vram_total_gb: 96.0,
      is_downloading: false,
      is_loading_vram: false,
      active_model_id: 'kandinsky_video_sr',
    },
    loaded_model_ids: ['minimax_h3_10eros_max', 'kandinsky_video_sr'],
    model_states: {
      kandinsky_image_sr: { all_downloaded: true, total_count: 3, model_loaded: false, cloud_registered: true },
      kandinsky_video_sr: { all_downloaded: true, total_count: 5, model_loaded: true, cloud_registered: true },
    },
    upscale_models: JSON.parse(JSON.stringify(ctx.window.DesktopColabUpscaleModel.FALLBACK_MODELS)),
  };

  let jobPollCount = 0;
  ctx.window.DesktopEasyColabH3API = {
    catalog: async () => catalogMock,
    sourceBlob: async (url, kind) => ({ size: 12, url, kind }),
    upload: async (blob, name) => {
      uploadedBlobs.push({ blob, name });
      return 'tok-up-1';
    },
    submit: async body => {
      submittedPayloads.push(body);
      return { task_id: 'ec_upscale_1', status: 'processing', progress: 25, progress_text: '正在超分视频…' };
    },
    job: async id => {
      jobPollCount += 1;
      return {
        task_id: id,
        type: 'easycolab-h3-video',
        status: 'succeeded',
        progress: 100,
        progress_text: 'Colab 超分完成',
        result_file: '/video/upscaled.mp4',
        result_files: ['/video/upscaled.mp4'],
        video_paths: ['/video/upscaled.mp4'],
        image_paths: [],
      };
    },
    tasks: { cancel: async () => ({ status: 'cancelled' }) },
  };
  ctx.window.DesktopColabAPI = { wake: async () => ({}), cancelWake: async () => ({}), recover: async () => ({}), stop: async () => ({}) };
  ctx.window.DesktopSelect = {
    enhanceIn: () => { selectEnhanceCalls += 1; },
    sync: () => { selectSyncCalls += 1; },
  };

  vm.runInContext(readExt('frontend/scripts/desktop-canvas-colab-upscale.js'), ctx);

  const state = {
    canvas: {
      nodes: {
        src_img: { id: 'src_img', type: 'image', imageUrl: '/image/orig.png', imageName: 'orig.png' },
        src_vid: { id: 'src_vid', type: 'video_compose', mediaUrl: '/video/composed.mp4', mediaName: 'composed.mp4', mediaWidth: 1280, mediaHeight: 720 },
        cu_1: { id: 'cu_1', type: 'colab_upscale', x: 100, y: 100, preferredVideoModelId: 'recavsr_upscaler' },
      },
      edges: [],
    },
  };
  const fakeNodeEl = new FakeElement('section');
  const rootEl = new FakeElement('div');

  const controller = ctx.window.DesktopCanvasColabUpscale.create({
    getState: () => state,
    getCanvas: () => state.canvas,
    getNodeState: id => state.canvas.nodes[id] || null,
    getNodeElement: id => (id === 'cu_1' ? fakeNodeEl : null),
    addNode: (type, wp) => {
      const id = `${type}_out_1`;
      state.canvas.nodes[id] = { id, type, x: wp.x, y: wp.y };
      addedNodes.push(id);
      return id;
    },
    connectNodes: (fromId, toId) => {
      state.canvas.edges.push({ id: `${fromId}_${toId}`, from: fromId, to: toId });
      connectedPairs.push([fromId, toId]);
    },
    refreshVideoNode: id => videoRefreshes.push(id),
    setImageNodeFromResult: async (...args) => {
      await Promise.resolve();
      imagePublishes.push(args);
      return true;
    },
    applyNodeLayout: () => {},
    updateLinkPath: () => {},
    save: () => {},
    saveState: () => {},
    showError: msg => { throw new Error(`unexpected showError: ${msg}`); },
    taskRegistry: realTaskRegistry,
  });
  realTaskRegistry.register('colab_upscale', {
    client: () => ctx.window.DesktopEasyColabH3API.tasks,
    listCancelable: controller.getCancelableTasks,
    showStatus: controller.showStatus,
  });

  assert.equal(controller.nodeHtml({ id: 'other_img', type: 'image' }), '');
  assert.equal(controller.nodeHtml({ id: 'other_vid', type: 'video' }), '');
  assert.equal(controller.nodeHtml({ id: 'other_in', type: 'input' }), '');

  const initialHtml = controller.nodeHtml(state.canvas.nodes.cu_1);
  assert.match(initialHtml, /class="desk-node desk-node--colab-upscale desk-glass"/);
  assert.match(initialHtml, /data-node-drag-handle/);
  assert.match(initialHtml, /data-node-drag-ignore/);
  assert.match(initialHtml, /data-node-delete/);
  assert.match(initialHtml, /desk-port--in/);
  assert.match(initialHtml, /desk-port--out/);
  assert.match(initialHtml, /desk-generation-action/);
  assert.match(initialHtml, /desk-progress-float/);

  await controller.loadCatalog(true);

  // Connect upstream video_compose -> locks to video and preserves preferredVideoModelId (`recavsr_upscaler`).
  state.canvas.edges.push({ id: 'e_v', from: 'src_vid', to: 'cu_1' });
  controller.connections.changed('src_vid', 'cu_1');
  assert.equal(state.canvas.nodes.cu_1.lockedKind, 'video');
  assert.equal(state.canvas.nodes.cu_1.mediaKind, 'video');
  assert.equal(state.canvas.nodes.cu_1.modelId, 'recavsr_upscaler');
  assert.ok(selectEnhanceCalls >= 1);

  // Repeating paint without model/kind changes must NOT rebuild dropdowns (`sync` only, not `enhanceIn`).
  const beforeEnhance = selectEnhanceCalls;
  controller.paint('cu_1');
  assert.equal(selectEnhanceCalls, beforeEnhance);
  assert.ok(selectSyncCalls >= 1);

  // Switch model to kandinsky_video_sr & inspect rendered runtime text with loaded VRAM co-residency.
  state.canvas.nodes.cu_1.modelId = 'kandinsky_video_sr';
  controller.paint('cu_1');
  const runtimeHtml = fakeNodeEl.querySelector('[data-colab-upscale-runtime]').innerHTML;
  assert.match(runtimeHtml, /RTX PRO 6000/);
  assert.match(runtimeHtml, /34\.5\/96G/);
  assert.match(runtimeHtml, /权重已驻留显存/);

  // Execute run -> upload -> promptless submit -> poll -> auto-create video output node.
  await controller.run('cu_1');
  assert.equal(uploadedBlobs.length, 1);
  assert.equal(uploadedBlobs[0].name, 'composed.mp4');
  assert.equal(submittedPayloads.length, 1);
  assert.equal(submittedPayloads[0].prompt, '');
  assert.equal(submittedPayloads[0].model_id, 'kandinsky_video_sr');
  assert.deepEqual(Array.from(submittedPayloads[0].video_upload_tokens), ['tok-up-1']);
  assert.equal(state.canvas.nodes.cu_1.status, 'processing');

  // Drive queued poll callback to completion & verify automatic downstream `video` creation/publish.
  assert.ok(scheduledCallbacks.length >= 1);
  await scheduledCallbacks.shift()();
  assert.equal(state.canvas.nodes.cu_1.status, 'succeeded');
  assert.deepEqual(addedNodes, ['video_out_1']);
  assert.deepEqual(connectedPairs, [['cu_1', 'video_out_1']]);
  assert.deepEqual(videoRefreshes, ['video_out_1']);
  assert.equal(state.canvas.nodes.video_out_1.mediaUrl, '/video/upscaled.mp4');

  // Flip input to upstream `image` -> switches to image mode, prunes `video_out_1`, and publishes to `image_out_1`.
  state.canvas.edges = [{ id: 'e_i', from: 'src_img', to: 'cu_1' }];
  controller.connections.changed('src_img', 'cu_1');
  assert.equal(state.canvas.nodes.cu_1.lockedKind, 'image');
  assert.equal(state.canvas.nodes.cu_1.mediaKind, 'image');
  assert.equal(state.canvas.nodes.cu_1.modelId, 'kandinsky_image_sr');
  assert.equal(state.canvas.edges.some(e => e.to === 'video_out_1'), false);

  // Test object upload_token fallback & async image output publishing.
  ctx.window.DesktopEasyColabH3API.upload = async (blob, name) => {
    uploadedBlobs.push({ blob, name });
    return { upload_token: 'tok-up-obj' };
  };
  ctx.window.DesktopEasyColabH3API.submit = async body => {
    submittedPayloads.push(body);
    return { task_id: 'ec_upscale_img', status: 'queued', progress: 20, progress_text: '排队中' };
  };
  ctx.window.DesktopEasyColabH3API.job = async id => ({
    task_id: id,
    type: 'easycolab-h3-image',
    status: 'succeeded',
    progress: 100,
    progress_text: 'Colab 超分完成',
    result_file: '/image/upscaled.png',
    result_files: ['/image/upscaled.png'],
    image_paths: ['/image/upscaled.png'],
    video_paths: [],
  });
  await controller.run('cu_1');
  assert.deepEqual(Array.from(submittedPayloads[1].image_upload_tokens), ['tok-up-obj']);
  await scheduledCallbacks.pop()();
  assert.equal(state.canvas.nodes.cu_1.status, 'succeeded');
  assert.equal(imagePublishes.length, 1);
  assert.equal(imagePublishes[0][0], 'image_out_1');
  assert.deepEqual(Array.from(imagePublishes[0][2].imagePaths), ['/image/upscaled.png']);
  assert.ok(reportedTasks.some(item => item.task?.task_domain === 'colab_upscale' && item.task?.node_id === 'cu_1'));

  const beforeShowCount = reportedTasks.length;
  realTaskRegistry.showStatus('cu_1');
  assert.equal(reportedTasks.length, beforeShowCount + 1);
  assert.equal(reportedTasks.at(-1).explicitFocus, true);
  assert.equal(reportedTasks.at(-1).task.node_id, 'cu_1');

  // Verify real taskRegistry.listCancelable() & cancelAll() work cleanly and normalize 'cancelled'.
  ctx.window.DesktopEasyColabH3API.upload = async () => 'tok-up-cancel';
  await controller.run('cu_1');
  const cancelables = realTaskRegistry.listCancelable();
  assert.equal(cancelables.length, 1);
  assert.equal(cancelables[0].domain, 'colab_upscale');
  const cancelRes = await realTaskRegistry.cancelAll();
  assert.equal(cancelRes.total, 1);
  assert.equal(cancelRes.failed, 0);
  assert.equal(state.canvas.nodes.cu_1.status, 'canceled');
  assert.equal(state.canvas.nodes.cu_1.stage, '已停止');
  assert.equal(reportedTasks.at(-1).message, 'Colab 超分已停止');
  assert.equal(ctx.window.DesktopColabUpscaleModel.terminal('cancelled'), true);
  assert.equal(ctx.window.DesktopColabUpscaleModel.STATUS_LABELS.cancelled, '已停止');

  // Verify waking / detached Colab & downloading GPU states render accurately.
  catalogMock.connected = false;
  catalogMock.colab = { waking: true, wake_message: '正在分配 G4 节点…', has_accounts: true };
  await controller.loadCatalog(true);
  assert.match(fakeNodeEl.querySelector('[data-colab-upscale-runtime]').innerHTML, /取消唤醒/);
  catalogMock.connected = true;
  catalogMock.loaded_model_ids = [];
  catalogMock.model_states.kandinsky_image_sr = { all_downloaded: false, total_count: 3, model_loaded: false, cloud_registered: true };
  catalogMock.gpu.is_downloading = true;
  catalogMock.gpu.active_model_id = 'kandinsky_image_sr';
  catalogMock.gpu.task_progress = 0.5;
  await controller.loadCatalog(true);
  assert.match(fakeNodeEl.querySelector('[data-colab-upscale-runtime]').innerHTML, /50%/);

  // Remove upstream edge unlocks mode & verify reconcile binds on document when getCanvas() returns plain state.
  state.canvas.edges = state.canvas.edges.filter(e => e.id !== 'e_i');
  controller.connections.removed([{ id: 'e_i', from: 'src_img', to: 'cu_1' }]);
  assert.equal(state.canvas.nodes.cu_1.lockedKind, '');

  const boundEvents = [];
  ctx.document = {
    activeElement: null,
    getElementById: () => null,
    addEventListener: (ev, fn) => boundEvents.push([ev, fn]),
  };
  controller.reconcile();
  assert.deepEqual(boundEvents.map(([ev]) => ev).sort(), ['change', 'click', 'input']);

  controller.disposeAll();
});

test('ext-colab-upscale registers into DesktopLocalExtensions and stylesheets follow scoping & token rules', () => {
  const ctx = { window: { Promise, URL } };
  ctx.window = ctx;
  vm.createContext(ctx);
  vm.runInContext(readRepo('frontend/scripts/desktop-local-extensions.js'), ctx);
  vm.runInContext(readExt('frontend/scripts/desktop-colab-upscale-model.js'), ctx);
  ctx.window.DesktopCanvasColabUpscale = {
    create: () => ({
      id: 'colab_upscale',
      getCancelableTasks: () => [],
      showStatus: () => {},
    }),
  };
  vm.runInContext(readExt('frontend/scripts/ext-colab-upscale.js'), ctx);

  const ext = ctx.window.DesktopLocalExtensions;
  assert.deepEqual(Array.from(ext.nodeTypes()), ['colab_upscale']);
  assert.deepEqual(Array.from(ext.notchedSelectors()), ['.desk-node--colab-upscale']);
  assert.equal(ext.menuItems()[0].paletteGroup, 'enhance');

  const registeredDomains = [];
  const domains = ext.createCanvasDomains({
    taskRegistry: { register: (id, cfg) => registeredDomains.push([id, cfg]) },
  });
  assert.equal(domains.length, 1);
  assert.equal(registeredDomains.length, 1);
  assert.equal(registeredDomains[0][0], 'colab_upscale');

  const baseCss = readExt('frontend/styles/desktop-colab-upscale.css');
  const graphiteCss = readExt('frontend/styles/desktop-colab-upscale-graphite.css');
  for (const css of [baseCss, graphiteCss]) {
    assert.doesNotMatch(css, /!important/);
    assert.doesNotMatch(css, /#[0-9a-fA-F]{3,8}\b/);
    assert.doesNotMatch(css, /\brgba?\(/);
    assert.doesNotMatch(css, /\bhsla?\(/);
    for (const selectorLine of css.split('\n').filter(line => line.includes('{'))) {
      assert.match(selectorLine.trim(), /^body\.desk-app/);
    }
  }
  assert.match(graphiteCss, /body\.desk-app\[data-desk-style="graphite"\] \.desk-node--colab-upscale::before/);
  assert.match(graphiteCss, /translate: 8px 8px;/);
});
