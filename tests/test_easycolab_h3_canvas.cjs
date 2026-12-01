const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { hasCacheKey } = require('./asset_keys.cjs');

const scripts = path.join(__dirname, '../frontend/scripts');
const frontend = path.join(__dirname, '../frontend');
const read = name => fs.readFileSync(path.join(scripts, name), 'utf8');

const context = { window: {} };
vm.runInNewContext(read('desktop-easycolab-h3-model.js'), context);
const model = context.window.DesktopEasyColabH3Model;

test('Colab 合并为单一独立 Canvas 节点，默认选中 H3-Image 4K 且支持旧工程节点无损迁移', () => {
  assert.equal(model.TYPE, 'easycolab_h3');
  assert.deepEqual(Array.from(model.TYPES), ['easycolab_h3']);
  assert.deepEqual(Array.from(model.LEGACY_TYPES), ['easycolab_h3_image', 'easycolab_h3_video']);
  assert.equal(model.MENU_ITEMS.length, 1);
  assert.equal(model.MENU_ITEMS[0].type, 'easycolab_h3');
  assert.equal(model.MENU_ITEMS[0].title, 'Colab 云端节点');
  assert.equal(model.snapFrames(56), 56);
  assert.equal(model.snapFrames(120), 124);
  assert.equal(model.snapFrames(1), 22);

  const fresh = model.normalize({ id: 'test', type: 'easycolab_h3', modelId: '', parameters: null });
  assert.equal(fresh.type, 'easycolab_h3');
  assert.equal(fresh.modelId, 'minimax_h3_image');
  assert.ok(fresh.width >= 600);
  assert.ok(fresh.height >= 440);
  assert.deepEqual(Object.keys(fresh.parameters), []);

  // Legacy easycolab_h3_image / easycolab_h3_video normalize seamlessly to easycolab_h3.
  const legImg = model.normalize({ id: 'old-img', type: 'easycolab_h3_image', modelId: '', parameters: {} });
  assert.equal(legImg.type, 'easycolab_h3');
  assert.equal(legImg.modelId, 'minimax_h3_image');

  const legVid = model.normalize({ id: 'old-vid', type: 'easycolab_h3_video', modelId: '', parameters: {} });
  assert.equal(legVid.type, 'easycolab_h3');
  assert.equal(legVid.modelId, 'minimax_h3_10eros_max');
  assert.ok(legVid.height >= 640);

  const legExplicit = model.normalize({ id: 'old-sw', type: 'easycolab_h3_image', modelId: 'minimax_h3_sulphur3', parameters: {} });
  assert.equal(legExplicit.type, 'easycolab_h3');
  assert.equal(legExplicit.modelId, 'minimax_h3_sulphur3');
  assert.ok(legExplicit.height >= 640);
});

test('Colab 单节点仅展示模型参数，主提示词与媒体只从画布连线读取', () => {
  const sandbox = { window: { addEventListener() {} } };
  vm.runInNewContext(read('desktop-canvas-easycolab-h3.js'), sandbox);
  const controller = sandbox.window.DesktopCanvasEasyColabH3.create({ model });
  const html = controller.nodeHtml({ id: 'ec-test', type: 'easycolab_h3', parameters: {} });
  assert.doesNotMatch(html, /<textarea|type="file"|data-easycolab-h3-file/);
  assert.match(html, /Colab · 图像生成/);
  assert.match(html, /云端模型/);
  assert.match(html, /data-easycolab-h3-source-hint/);
  assert.match(html, /data-easycolab-h3-slots/);
  assert.match(html, /class="desk-generation-action desk-easycolab-h3__run"/);
  for (const mid of ['minimax_h3_10eros_max', 'minimax_h3_sulphur3', 'minimax_h3', 'minimax_h3_image']) {
    assert.match(html, new RegExp(`value="${mid}"`));
  }
  const s3Html = controller.nodeHtml({ id: 'ec-s3', type: 'easycolab_h3', modelId: 'minimax_h3_sulphur3', parameters: {} });
  assert.match(s3Html, /Colab · 视频生成/);
  assert.match(s3Html, /data-easycolab-h3-field="corrector_enabled"/);
  assert.match(s3Html, /data-easycolab-h3-field="corrector_strength"/);
  assert.match(s3Html, /data-easycolab-h3-field="corrector_budget_fraction"/);
  assert.match(s3Html, /data-easycolab-h3-field="fps"/);
  assert.match(s3Html, /data-easycolab-h3-field="soundscape_prompt"/);
  assert.match(s3Html, /data-easycolab-h3-field="music_prompt"/);
  assert.match(s3Html, /data-easycolab-h3-field="negative_prompt"/);
  const source = read('desktop-canvas-easycolab-h3.js');
  assert.match(source, /getTextNodes\(s\.id\)\.map\(node => materializeText\(node\)\)/);
  assert.doesNotMatch(source, /s.node.prompt|data-easycolab-h3-file/);
});

test('连线策略仅允许正确的输入素材与输出节点类型，且支持音频拖线自动切为视频模型', () => {
  for (const source of ['text', 'image', 'image_group']) {
    assert.ok(model.policy({ type: source }, { type: 'easycolab_h3' }));
  }
  // Menu probe (no modelId) allows dragging from audio to create a Colab node.
  assert.ok(model.policy({ type: 'audio' }, { type: 'easycolab_h3' }));
  assert.ok(model.policy({ type: 'audio' }, { type: 'easycolab_h3', modelId: 'minimax_h3_10eros_max' }));
  assert.match(
    model.policy({ type: 'audio' }, { type: 'easycolab_h3', modelId: 'minimax_h3_image' })?.reject || '',
    /视频模型/
  );
  assert.ok(model.policy({ type: 'easycolab_h3', modelId: 'minimax_h3_image' }, { type: 'image' }));
  assert.ok(model.policy({ type: 'easycolab_h3', modelId: 'minimax_h3_sulphur3' }, { type: 'video' }));
  assert.ok(model.policy({ type: 'easycolab_h3', modelId: 'minimax_h3_10eros_max' }, { type: 'video' }));
  assert.ok(model.policy({ type: 'easycolab_h3', modelId: 'minimax_h3_image' }, { type: 'image' }));
  for (const [source, target] of [
    ['video', 'easycolab_h3'],
    ['upscale', 'easycolab_h3']
  ]) {
    assert.equal(model.policy({ type: source }, { type: target }), null);
  }
  assert.match(
    model.policy({ type: 'easycolab_h3', modelId: 'minimax_h3_image' }, { type: 'video' })?.reject || '',
    /图片节点/
  );
  assert.match(
    model.policy({ type: 'easycolab_h3', modelId: 'minimax_h3_10eros_max' }, { type: 'image' })?.reject || '',
    /视频节点/
  );
});

test('连接器对 Colab 模型种类不匹配执行拒绝、菜单过滤，支持从音频拖线新建节点与模型切换', () => {
  const messages = [];
  let savedCount = 0;
  const state = {
    canvas: {
      scale: 1,
      nodes: {
        aud: { id: 'aud', type: 'audio', x: 0, y: 0, width: 200, height: 100 },
        ecImg: { id: 'ecImg', type: 'easycolab_h3', modelId: 'minimax_h3_image', x: 300, y: 0, width: 680, height: 460 },
        ecNewFromAudio: { id: 'ecNewFromAudio', type: 'easycolab_h3', modelId: 'minimax_h3_image', _autoFollowLoaded: true, parameters: {}, x: 300, y: 500, width: 680, height: 480 },
        img: { id: 'img', type: 'image', x: 1100, y: 0, width: 400, height: 300 },
        vid: { id: 'vid', type: 'video', x: 1100, y: 400, width: 320, height: 400 }
      },
      edges: []
    }
  };
  const noop = () => {};
  const ctx = {
    document: { querySelector: () => null, querySelectorAll: () => [] },
    DesktopState: { state, saveSettings: noop },
    DesktopResults: { showTransientMessage: msg => messages.push(msg) },
    DesktopLayoutEditor: {}
  };
  ctx.window = ctx;
  ctx.window.addEventListener = noop;
  vm.createContext(ctx);
  vm.runInContext(read('desktop-easycolab-h3-model.js'), ctx);
  vm.runInContext(read('desktop-canvas-easycolab-h3.js'), ctx);
  vm.runInContext(read('desktop-canvas-geometry.js'), ctx);
  vm.runInContext(read('desktop-canvas-connections.js'), ctx);

  const h3 = ctx.window.DesktopEasyColabH3Model;
  const h3Controller = ctx.window.DesktopCanvasEasyColabH3.create({
    model: h3,
    getCanvas: () => state.canvas,
    getNodeState: id => state.canvas.nodes[id],
    getNodeElement: () => null,
    saveState: () => { savedCount += 1; },
  });
  const domainConnections = ctx.window.DesktopCanvasConnections.combineDomains(h3Controller.connections);
  const api = ctx.window.DesktopCanvasConnections.create({
    ...ctx.window.DesktopCanvasGeometry,
    LINK_VIEWBOX: '0 0 1600 1000',
    NODE_MENU_ITEMS: ['image', 'video', 'easycolab_h3'].map(type => ({ type })),
    domainConnections,
    activeInteractionRef: { current: null },
    pendingConnectionDropPointRef: { current: null },
    contextMenuConnectionSourceAnchorRef: { current: null },
    contextMenuConnectionSourceIdRef: { current: '' },
    contextMenuConnectionSourceSideRef: { current: 'right' },
    contextMenuElRef: { current: null },
    edgeMenuElRef: { current: null },
    hoveredEdgeIdRef: { current: '' },
    selectedEdgeIdRef: { current: '' },
    els: {},
    escapeHtml: String,
    nodeMenuButtonHtml: () => '',
    getNodeState: id => state.canvas.nodes[id],
    getNodeElement: () => null,
    screenToWorld: (x, y) => ({ x, y }),
    syncNodeEdgeStroke: noop,
    clearFloatingConnectionPort: noop,
    holdFloatingSwell: noop,
    releaseFloatingSwell: noop,
    renderMiniMap: noop,
    refreshImageReferenceTokens: noop,
    ensureTextNodeImageReferenceConnections: noop,
    assignImageOutputSlots: noop,
    refreshComfyNode: noop,
    refreshPoseNode: noop,
    refreshUpscaleNodeMode: noop,
    refreshVideoNode: noop,
    updateLayoutInputCount: noop,
    updateUpscaleInputCount: noop
  });

  assert.equal(api.canConnectNodes('aud', 'ecImg'), false);
  assert.equal(api.canConnectNodes('ecImg', 'vid'), false);
  assert.equal(api.canConnectNodes('ecImg', 'img'), true);
  assert.deepEqual(api.getConnectableNodeMenuItems('ecImg').map(i => i.type), ['image']);
  assert.deepEqual(api.getConnectableNodeMenuItems('aud').map(i => i.type), ['easycolab_h3']);

  assert.equal(api.connectNodes('aud', 'ecImg'), '');
  assert.equal(api.connectNodes('ecImg', 'vid'), '');
  assert.equal(state.canvas.edges.length, 0);
  assert.match(messages[0], /视频模型/);
  assert.match(messages[1], /图片节点/);

  // Simulating drag-from-audio -> pick Colab node -> beforeConnectCreated auto-switches to 10Eros-Max.
  domainConnections.beforeConnectCreated('aud', 'ecNewFromAudio');
  assert.equal(state.canvas.nodes.ecNewFromAudio.modelId, 'minimax_h3_10eros_max');
  assert.equal('_autoFollowLoaded' in state.canvas.nodes.ecNewFromAudio, false);
  assert.ok(savedCount >= 1);
  assert.ok(api.connectNodes('aud', 'ecNewFromAudio'));

  state.canvas.nodes.ecImg.modelId = 'minimax_h3_10eros_max';
  assert.equal(api.canConnectNodes('aud', 'ecImg'), true);
  assert.equal(api.canConnectNodes('ecImg', 'vid'), true);
  assert.equal(api.canConnectNodes('ecImg', 'img'), false);
  assert.deepEqual(api.getConnectableNodeMenuItems('ecImg').map(i => i.type), ['video']);
  assert.deepEqual(api.getConnectableNodeMenuItems('aud').map(i => i.type), ['easycolab_h3']);
  assert.ok(api.connectNodes('aud', 'ecImg'));
  assert.ok(api.connectNodes('ecImg', 'vid'));
  assert.equal(state.canvas.edges.length, 3);
});

test('认证 API 适配不携带密码；桌面脚本顺序、样式与缓存版本正确', async () => {
  const calls = [];
  const api = {
    json: async (url, options) => { calls.push([url, options]); return { ok: true }; },
    request: async () => ({ ok: true, json: async () => ({ upload_token: 'tok' }) }),
    blob: async () => new Blob(['test'])
  };
  const sandbox = {
    window: {
      location: { href: 'http://localhost:18463/desktop.html', origin: 'http://localhost:18463' },
      DesktopTasks: { createClient: () => ({ submit() {}, progress() {}, cancel() {}, result() {} }) }
    },
    location: { href: 'http://localhost:18463/desktop.html', origin: 'http://localhost:18463' },
    DesktopApi: { getStatus: async () => ({}), importImageUrl: async () => ({ blob: new Blob(['test']) }) },
    DesktopTasks: { createClient: () => ({ submit() {}, progress() {}, cancel() {}, result() {} }) },
    api, URL, Blob
  };
  vm.runInNewContext(read('desktop-easycolab-h3-api.js'), sandbox);
  await sandbox.window.DesktopEasyColabH3API.catalog();
  await sandbox.window.DesktopEasyColabH3API.catalog(true);
  await sandbox.window.DesktopEasyColabH3API.downloadModel('minimax_h3_10eros_max');
  await sandbox.window.DesktopEasyColabH3API.loadModel('minimax_h3_10eros_max');
  await sandbox.window.DesktopEasyColabH3API.unloadModel('minimax_h3_10eros_max');
  await sandbox.window.DesktopEasyColabH3API.submit({ kind: 'video', model_id: 'minimax_h3_10eros_max', prompt: 'test' });

  assert.equal(calls[0][0], '/api/easycolab_h3/catalog');
  assert.equal(calls[1][0], '/api/easycolab_h3/catalog?refresh=1');
  assert.equal(calls[2][0], '/api/easycolab_h3/download_model');
  assert.equal(calls[3][0], '/api/easycolab_h3/load_model');
  assert.equal(calls[4][0], '/api/easycolab_h3/unload_model');
  assert.equal(calls[5][0], '/api/easycolab_h3/submit');
  assert.doesNotMatch(JSON.stringify(calls), /password|authorization|secret/i);

  const html = fs.readFileSync(path.join(frontend, 'desktop.html'), 'utf8');
  const order = [
    'desktop-api.js',
    'desktop-easycolab-h3-model.js',
    'desktop-easycolab-h3-api.js',
    'desktop-canvas-easycolab-h3.js',
    'desktop-canvas.js'
  ];
  for (let i = 1; i < order.length; i++) {
    assert.ok(html.indexOf(order[i - 1]) < html.indexOf(order[i]), `load order: ${order[i - 1]} < ${order[i]}`);
  }
  for (const name of [
    'styles/desktop-easycolab-h3.css',
    'scripts/desktop-easycolab-h3-model.js',
    'scripts/desktop-easycolab-h3-api.js',
    'scripts/desktop-canvas-easycolab-h3.js',
    'scripts/desktop-canvas-connections.js',
    'scripts/desktop-canvas.js',
    'scripts/desktop-canvas-nodes.js',
    'scripts/desktop-canvas-workflow.js',
    'scripts/desktop-progress.js',
    'scripts/desktop-settings.js'
  ]) {
    assert.ok(hasCacheKey(html, name), name);
  }
  const css = fs.readFileSync(path.join(frontend, 'styles/desktop-easycolab-h3.css'), 'utf8');
  assert.doesNotMatch(css, /!important/);
  assert.match(css, /desk-node--easycolab-h3:has\(\.desk-select-shell\.is-open\)/);
  assert.match(read('desktop-settings.js'), /desktop:easycolab-h3-settings-updated/);
  assert.match(read('desktop-canvas-easycolab-h3.js'), /addEventListener\('desktop:easycolab-h3-settings-updated'/);
  const canvasSource = read('desktop-canvas.js');
  assert.match(canvasSource, /canvasEasyColabH3\.graphChanged\(\)/);
  assert.match(canvasSource, /canvasEasyColabH3\.disposeAll\(\)/);
  assert.match(canvasSource, /canvasEasyColabH3\.reconcile\(\)/);
  assert.match(canvasSource, /DesktopCanvasEasyColabH3\.create\(\{[\s\S]*updateLinkPath/);
  assert.match(read('desktop-canvas-easycolab-h3.js'), /s\.node\.height = measured;\s*updateLinkPath\?\.\(\);/);
});

test('H3 图像节点支持 Pruned BF16、1~9 张参考图与 8MP 高速预设；图库和历史把 Colab H3 识别为独立来源而非 Google', () => {
  const makeEl = () => ({
    value: '',
    hidden: false,
    disabled: false,
    textContent: '',
    innerHTML: '',
    scrollHeight: 200,
    style: {},
    className: '',
    classList: { toggle() {}, add() {}, remove() {} },
    setAttribute() {},
    querySelector: () => makeEl(),
    querySelectorAll: () => [],
  });
  const slotsEl = makeEl();
  const elsByAttr = {
    '[data-easycolab-h3-slots]': slotsEl,
    '[data-easycolab-h3-fields]': makeEl(),
    '[data-easycolab-h3-model]': makeEl(),
  };
  const imgNode = {
    id: 'ec-img-presets',
    type: 'easycolab_h3',
    modelId: 'minimax_h3_image',
    parameters: { task_mode: 'i2i_edit' },
    status: 'idle',
    width: 640,
    height: 480,
  };
  const bodyEl = {
    scrollHeight: 480,
    style: {},
    querySelector: sel => elsByAttr[sel] || makeEl(),
    querySelectorAll: () => [],
    addEventListener() {},
    removeEventListener() {},
  };
  const sandbox = {
    AbortController: class AbortController {
      constructor() { this.signal = {}; }
      abort() {}
    },
    setTimeout: () => 1,
    clearTimeout: () => {},
    window: { addEventListener() {} },
  };
  vm.runInNewContext(read('desktop-canvas-easycolab-h3.js'), sandbox);
  const controller = sandbox.window.DesktopCanvasEasyColabH3.create({
    model,
    api: { catalog: async () => ({ ok: true, connected: false, models: { image: [], video: [] } }) },
    getCanvas: () => ({ nodes: { [imgNode.id]: imgNode }, edges: [] }),
    getNodeState: id => (id === imgNode.id ? imgNode : null),
    getNodeElement: id => (id === imgNode.id ? bodyEl : null),
    getImageReferences: () => [{ name: 'a.png' }, { name: 'b.png' }, { name: 'c.png' }],
    getTextNodes: () => [],
    getNegativeTextNodes: () => [],
    materializeText: () => '',
    applyNodeLayout: () => {},
    updateLinkPath: () => {},
    saveState: () => {},
  });
  const imgHtml = controller.nodeHtml(imgNode);
  assert.match(imgHtml, /Pruned BF16/);
  assert.match(imgHtml, /value="2176x3840"/);
  assert.match(imgHtml, /value="2496x3328"/);
  assert.match(imgHtml, /value="3840x2176"/);
  assert.match(imgHtml, /value="3072x5472"/);

  controller.reconcile();
  assert.match(slotsEl.innerHTML, /更多参考 \(3\/9\)/);
  assert.match(slotsEl.innerHTML, /&lt;Picture 3\.\.3&gt;/);
  assert.match(read('desktop-canvas-easycolab-h3.js'), /max_images: 9/);

  const historySource = read('desktop-history.js');
  const html = fs.readFileSync(path.join(frontend, 'desktop.html'), 'utf8');
  assert.match(html, /<option value="easycolab_h3">Colab H3<\/option>/);
  assert.match(historySource, /\['gpt', 'google', 'comfy', 'layout', 'easycolab_h3'\]/);

  // Execute real helper functions from desktop-history.js inside an isolated sandbox.
  const helperStart = historySource.indexOf('  function compactGalleryModelLabel(');
  const helperEnd = historySource.indexOf('  function normalizeEditableFile(');
  const providerStart = historySource.indexOf('  function providerGroup(');
  const providerEnd = historySource.indexOf('  function imagePathForFile(');
  assert.ok(helperStart > 0 && helperEnd > helperStart);
  assert.ok(providerStart > 0 && providerEnd > providerStart);

  const fnCtx = {
    window: {},
    Date,
    Math,
    String,
    Array,
    Number,
    Boolean,
    Set,
    Map,
    coercePositiveNumber: v => Number(v) || 0,
    coerceBooleanFlag: v => Boolean(v),
    sourceImageUrl: v => v,
    formatFileSize: () => '',
    normalizeImageFormat: v => v || 'png',
    inferOrientation: () => 'portrait',
    orientationLabel: () => '竖图',
    preferredThumbUrl: (a, b) => a || b || '',
    requestedAssetResolution: () => '4k',
    actualAssetResolution: () => '4k',
    parseTags: t => (Array.isArray(t) ? t : []),
    isToday: () => false
  };
  vm.runInNewContext(
    `${historySource.slice(providerStart, providerEnd)}\n${historySource.slice(helperStart, helperEnd)}\nwindow._test = { providerGroup, providerLabel, galleryAssetModelLabel, normalizeGalleryAsset };`,
    fnCtx
  );
  const helpers = fnCtx.window._test;
  const colabAsset = {
    id: 'asset_colab_1',
    type: 'easycolab-h3-image',
    file: 'easycolab_h3_easycolab_h3_abc_1.png',
    params: {
      provider: 'easycolab_h3',
      model_id: 'minimax_h3_image',
      model_label: 'MiniMax-H3-Image (33B · 4K)'
    }
  };
  assert.equal(helpers.providerGroup(colabAsset), 'easycolab_h3');
  assert.equal(helpers.providerLabel(colabAsset), 'Colab H3');
  assert.equal(helpers.galleryAssetModelLabel(colabAsset, colabAsset.params), 'Colab · H3-Image');

  // Even stale snapshots with legacy providerLabel='Google' are normalized back to Colab H3.
  const stale = helpers.normalizeGalleryAsset({ ...colabAsset, providerLabel: 'Google', mainModel: 'Google' });
  assert.equal(stale.providerLabel, 'Colab H3');
  assert.equal(
    helpers.galleryAssetModelLabel({ ...colabAsset, providerLabel: 'Colab H3' }, colabAsset.params),
    'Colab · H3-Image'
  );
  assert.equal(helpers.providerGroup({ type: 'google-gen' }), 'google');
});

test('新建 Colab 节点优先自动跟随云端已加载显存模型，未加载时回落至 H3-Image 4K 且不影响已有节点', async () => {
  const makeEl = () => ({
    value: '',
    hidden: false,
    disabled: false,
    textContent: '',
    innerHTML: '',
    scrollHeight: 200,
    style: {},
    className: '',
    classList: { toggle() {}, add() {}, remove() {} },
    setAttribute() {},
    querySelector: () => makeEl(),
    querySelectorAll: () => [],
  });
  const nodeElMap = new Map();
  const getEl = id => {
    if (!nodeElMap.has(id)) {
      nodeElMap.set(id, {
        scrollHeight: 480,
        style: {},
        querySelector: () => makeEl(),
        querySelectorAll: () => [],
        addEventListener() {},
        removeEventListener() {},
      });
    }
    return nodeElMap.get(id);
  };

  let saveCalls = 0;
  const nodes = {
    ecNew: {
      id: 'ecNew',
      type: 'easycolab_h3',
      modelId: 'minimax_h3_image',
      parameters: {},
      status: 'idle',
      width: 680,
      height: 480,
      _autoFollowLoaded: true,
    },
    ecSaved: {
      id: 'ecSaved',
      type: 'easycolab_h3',
      modelId: 'minimax_h3_image',
      parameters: {},
      status: 'idle',
      width: 680,
      height: 480,
    },
  };
  let catalogPayload = {
    ok: true,
    configured: true,
    connected: true,
    loaded_model_ids: ['minimax_h3_10eros_max'],
    gpu: { active_model_id: 'minimax_h3_10eros_max' },
    models: { image: [], video: [] },
  };
  const sandbox = {
    AbortController: class AbortController {
      constructor() { this.signal = {}; }
      abort() {}
    },
    setTimeout: () => 1,
    clearTimeout: () => {},
    window: { addEventListener() {} },
  };
  vm.runInNewContext(read('desktop-canvas-easycolab-h3.js'), sandbox);
  const controller = sandbox.window.DesktopCanvasEasyColabH3.create({
    model,
    api: { catalog: async () => catalogPayload },
    getCanvas: () => ({ nodes, edges: [] }),
    getNodeState: id => nodes[id] || null,
    getNodeElement: id => (nodes[id] ? getEl(id) : null),
    getImageReferences: () => [],
    getTextNodes: () => [],
    getNegativeTextNodes: () => [],
    materializeText: () => '',
    applyNodeLayout: () => {},
    updateLinkPath: () => {},
    saveState: () => { saveCalls += 1; },
  });

  // Case 1: Connected catalog with 10Eros-Max loaded in VRAM switches brand-new node, keeps saved node untouched.
  controller.reconcile();
  await new Promise(resolve => setTimeout(resolve, 10));
  assert.equal(nodes.ecNew.modelId, 'minimax_h3_10eros_max');
  assert.equal(nodes.ecNew.parameters.width, 1056);
  assert.equal(nodes.ecNew.parameters.height, 608);
  assert.equal(nodes.ecNew.parameters.num_inference_steps, 8);
  assert.equal(nodes.ecNew.parameters.fps, 24);
  assert.equal('_autoFollowLoaded' in nodes.ecNew, false);
  assert.equal(nodes.ecSaved.modelId, 'minimax_h3_image');
  assert.ok(saveCalls >= 1);

  // Case 2: Subsequent new node with cached catalog when nothing is loaded stays on minimax_h3_image (H3-Image 4K).
  controller.disposeAll();
  const sandbox2 = { ...sandbox, window: { addEventListener() {} } };
  vm.runInNewContext(read('desktop-canvas-easycolab-h3.js'), sandbox2);
  catalogPayload = { ok: true, configured: true, connected: true, loaded_model_ids: [], gpu: {}, models: { image: [], video: [] } };
  const idleNodes = {
    ecIdleNew: {
      id: 'ecIdleNew',
      type: 'easycolab_h3',
      modelId: 'minimax_h3_image',
      parameters: {},
      status: 'idle',
      width: 680,
      height: 480,
      _autoFollowLoaded: true,
    },
  };
  const controller2 = sandbox2.window.DesktopCanvasEasyColabH3.create({
    model,
    api: { catalog: async () => catalogPayload },
    getCanvas: () => ({ nodes: idleNodes, edges: [] }),
    getNodeState: id => idleNodes[id] || null,
    getNodeElement: id => (idleNodes[id] ? getEl(id) : null),
    getImageReferences: () => [],
    getTextNodes: () => [],
    getNegativeTextNodes: () => [],
    materializeText: () => '',
    applyNodeLayout: () => {},
    updateLinkPath: () => {},
    saveState: () => {},
  });
  controller2.reconcile();
  await new Promise(resolve => setTimeout(resolve, 10));
  assert.equal(idleNodes.ecIdleNew.modelId, 'minimax_h3_image');
  assert.equal('_autoFollowLoaded' in idleNodes.ecIdleNew, false);

  // Verify workflow normalization calls migrateNode and strips transient _autoFollowLoaded flag.
  const workflowSrc = read('desktop-canvas-workflow.js');
  assert.match(workflowSrc, /easycolabH3Definition\?\.migrateNode\?\.\(clean\);[\s\S]*?normalizeNodeMenuType\(/);
  assert.match(workflowSrc, /delete clean\._autoFollowLoaded;/);

  // TriPRISM model contract + audio drag-create switching t2va -> multiref.
  assert.equal(model.MODEL_KINDS.minimax_h3_triprism, 'video');
  assert.ok(model.policy({ type: 'audio' }, { type: 'easycolab_h3', modelId: 'minimax_h3_triprism' }));
  assert.ok(model.policy({ type: 'easycolab_h3', modelId: 'minimax_h3_triprism' }, { type: 'video' }));
  assert.match(model.policy({ type: 'easycolab_h3', modelId: 'minimax_h3_triprism' }, { type: 'image' })?.reject || '', /仅可输出到视频节点/);
  const triHtml = controller.nodeHtml({ id: 'ec-tri', type: 'easycolab_h3', modelId: 'minimax_h3_triprism', parameters: {} });
  assert.match(triHtml, /TriPRISM/);
  assert.match(triHtml, /声纹参考/);

  const triNodes = {
    audSrc: { id: 'audSrc', type: 'audio', title: 'voice' },
    ecTri: {
      id: 'ecTri',
      type: 'easycolab_h3',
      modelId: 'minimax_h3_triprism',
      parameters: { task_mode: 't2va' },
      status: 'idle',
      width: 680,
      height: 800,
    },
  };
  let triSaveCalls = 0;
  const sandboxTri = {
    AbortController: class AbortController {
      constructor() { this.signal = {}; }
      abort() {}
    },
    setTimeout: () => 1,
    clearTimeout: () => {},
    window: { addEventListener() {} },
  };
  vm.runInNewContext(read('desktop-canvas-easycolab-h3.js'), sandboxTri);
  const triCtrl = sandboxTri.window.DesktopCanvasEasyColabH3.create({
    model,
    api: { catalog: async () => ({ ok: true, connected: false, models: { image: [], video: [] } }) },
    getCanvas: () => ({ nodes: triNodes, edges: [] }),
    getNodeState: id => triNodes[id] || null,
    getNodeElement: () => null,
    getImageReferences: () => [],
    getTextNodes: () => [],
    getNegativeTextNodes: () => [],
    materializeText: () => '',
    applyNodeLayout: () => {},
    updateLinkPath: () => {},
    saveState: () => { triSaveCalls += 1; },
  });
  triCtrl.connections.beforeConnectCreated('audSrc', 'ecTri');
  assert.equal(triNodes.ecTri.parameters.task_mode, 'multiref');
  assert.ok(triSaveCalls >= 1);
});
