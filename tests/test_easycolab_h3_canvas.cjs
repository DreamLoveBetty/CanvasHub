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
  assert.ok(model.policy({ type: 'video' }, { type: 'easycolab_h3' }));
  assert.ok(model.policy({ type: 'video' }, { type: 'easycolab_h3', modelId: 'minimax_h3_ref2va_tara' }));
  assert.ok(model.policy({ type: 'video' }, { type: 'easycolab_h3', modelId: 'minimax_h3_10eros_max' }));
  assert.ok(model.policy({ type: 'video' }, { type: 'easycolab_h3', modelId: 'minimax_h3_triprism' }));
  assert.match(
    model.policy({ type: 'video' }, { type: 'easycolab_h3', modelId: 'minimax_h3_image' })?.reject || '',
    /参考视频/
  );
  assert.match(
    model.policy({ type: 'video' }, { type: 'easycolab_h3', modelId: 'minimax_h3_sulphur3' })?.reject || '',
    /Ref2VA|10Eros-Max|TriPRISM/
  );
  assert.match(
    model.policy(
      { id: 'vid-1', type: 'video' },
      { id: 'ec-1', type: 'easycolab_h3', modelId: 'minimax_h3_ref2va_tara' },
      null,
      [{ from: 'ec-1', to: 'vid-1' }]
    )?.reject || '',
    /循环连线/
  );
  assert.equal(model.policy({ type: 'upscale' }, { type: 'easycolab_h3' }), null);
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

  // Sulphur-3 + pi-H3 1.5 model contract & UI rendering.
  assert.equal(model.MODEL_KINDS.minimax_h3_sulphur3_pih3, 'video');
  assert.ok(model.policy({ type: 'image' }, { type: 'easycolab_h3', modelId: 'minimax_h3_sulphur3_pih3' }));
  assert.match(model.policy({ type: 'video' }, { type: 'easycolab_h3', modelId: 'minimax_h3_sulphur3_pih3' })?.reject || '', /不支持参考视频/);
  assert.ok(model.policy({ type: 'easycolab_h3', modelId: 'minimax_h3_sulphur3_pih3' }, { type: 'video' }));
  const s3Pih3Html = controller.nodeHtml({ id: 'ec-s3pih3', type: 'easycolab_h3', modelId: 'minimax_h3_sulphur3_pih3', parameters: {} });
  assert.match(s3Pih3Html, /Sulphur-3 · pi-H3/);
  assert.doesNotMatch(s3Pih3Html, /corrector_enabled/);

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

test('Ref2VA TARA 接入模型下拉与参数面板，支持视频参考自动选模、切换模式及提交 video_upload_tokens', async () => {
  const uploaded = [];
  const submitted = [];
  const edges = [];
  const nodes = {
    txt: { id: 'txt', type: 'text', content: 'Replace dancer in <Video 1> with <Picture 1>.' },
    img: { id: 'img', type: 'image', imageUrl: 'data:image/png;base64,iVBORw0KGgo=', name: 'hero.png' },
    vid: { id: 'vid', type: 'video', mediaUrl: '/video/dance.mp4', mediaName: 'dance.mp4' },
    ecNewFromVid: {
      id: 'ecNewFromVid',
      type: 'easycolab_h3',
      modelId: 'minimax_h3_image',
      _autoFollowLoaded: true,
      parameters: {},
      status: 'idle',
      width: 680,
      height: 480
    },
    ecTriMounted: {
      id: 'ecTriMounted',
      type: 'easycolab_h3',
      modelId: 'minimax_h3_triprism',
      parameters: { task_mode: 't2va' },
      status: 'idle',
      width: 680,
      height: 800
    }
  };

  const makeEl = () => ({
    textContent: '',
    innerHTML: '',
    value: '',
    hidden: false,
    disabled: false,
    checked: false,
    scrollHeight: 680,
    offsetHeight: 680,
    style: {},
    classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
    setAttribute() {},
    querySelector: () => makeEl(),
    querySelectorAll: () => [],
    addEventListener() {}
  });
  const elMap = new Map();
  const getEl = id => {
    if (!elMap.has(id)) {
      const slotEl = makeEl();
      const map = {
        '[data-easycolab-h3-slots]': slotEl,
        '[data-easycolab-h3-model]': makeEl(),
        '[data-easycolab-h3-fields]': makeEl(),
        '[data-easycolab-h3-status]': makeEl(),
        '[data-easycolab-h3-run]': makeEl(),
        '[data-easycolab-h3-source-hint]': makeEl(),
        '[data-easycolab-h3-runtime]': makeEl(),
        '[data-easycolab-h3-progress]': makeEl(),
        '[data-easycolab-h3-bar]': makeEl(),
        '[data-easycolab-h3-stage]': makeEl(),
        '[data-easycolab-h3-percent]': makeEl(),
        '[data-easycolab-h3-header]': makeEl(),
        '[data-easycolab-h3-body]': makeEl()
      };
      elMap.set(id, {
        ...makeEl(),
        querySelector: sel => map[sel] || makeEl(),
        _slots: slotEl
      });
    }
    return elMap.get(id);
  };

  const sandbox = {
    AbortController: class AbortController {
      constructor() { this.signal = {}; }
      abort() {}
    },
    setTimeout: () => 1,
    clearTimeout: () => {},
    window: { addEventListener() {} }
  };
  vm.runInNewContext(read('desktop-canvas-easycolab-h3.js'), sandbox);
  const ctrl = sandbox.window.DesktopCanvasEasyColabH3.create({
    model,
    api: {
      catalog: async () => ({ ok: true, configured: true, connected: false, loaded_model_ids: [], models: { image: [], video: [] } }),
      sourceBlob: async (src, kind) => ({ size: 16, type: kind === 'video' ? 'video/mp4' : 'image/png', src }),
      upload: async (blob, name) => {
        const tok = `tok_${uploaded.length + 1}`;
        uploaded.push({ tok, kind: blob.type, name });
        return tok;
      },
      submit: async body => {
        submitted.push(body);
        return { task_id: 'easycolab_h3_' + 'a'.repeat(32), status: 'queued' };
      },
      job: async () => ({ status: 'succeeded', result_files: ['out.mp4'], video_paths: ['/video/out.mp4'] })
    },
    getCanvas: () => ({ nodes, edges }),
    getNodeState: id => nodes[id] || null,
    getNodeElement: id => (nodes[id] ? getEl(id) : null),
    getImageReferences: id => (
      edges.filter(e => e.to === id && nodes[e.from]?.type === 'image')
        .map(e => ({ url: nodes[e.from].imageUrl, name: nodes[e.from].name }))
    ),
    getTextNodes: id => edges.filter(e => e.to === id && nodes[e.from]?.type === 'text').map(e => nodes[e.from]),
    getNegativeTextNodes: () => [],
    materializeText: node => node.content || '',
    audioAssets: { get: async () => null },
    refreshVideoNode() {},
    applyNodeLayout() {},
    updateLinkPath() {},
    saveState() {},
    reportStatus() {}
  });

  // Model dropdown includes Ref2VA · TARA and exposes all 6 TARA controls.
  const taraHtml = ctrl.nodeHtml({ id: 'ec-tara-preview', type: 'easycolab_h3', modelId: 'minimax_h3_ref2va_tara', parameters: {} });
  assert.match(taraHtml, /value="minimax_h3_ref2va_tara"/);
  for (const field of ['tara_enabled', 'tara_lora_strength', 'tara_strength', 'tara_window_seconds', 'tara_falloff_seconds', 'tara_max_penalty']) {
    assert.match(taraHtml, new RegExp(`data-easycolab-h3-field="${field}"`));
  }

  // Dragging from video node auto-switches a new Colab node to Ref2VA · TARA (motion_transfer).
  ctrl.connections.beforeConnectCreated('vid', 'ecNewFromVid');
  assert.equal(nodes.ecNewFromVid.modelId, 'minimax_h3_ref2va_tara');
  assert.equal(nodes.ecNewFromVid.parameters.task_mode, 'motion_transfer');

  // Connecting video to a mounted TriPRISM node on t2va switches it to multiref.
  ctrl.reconcile();
  edges.push({ id: 'e_vid_tri', from: 'vid', to: 'ecTriMounted' });
  ctrl.connections.changed('vid', 'ecTriMounted');
  assert.equal(nodes.ecTriMounted.parameters.task_mode, 'multiref');
  assert.match(getEl('ecTriMounted')._slots.innerHTML, /参考视频 &lt;Video 1&gt;[\s\S]*dance\.mp4/);

  // Running TARA node uploads both dance.mp4 and hero.png and submits video_upload_tokens + TARA settings.
  edges.push(
    { id: 'e_txt', from: 'txt', to: 'ecNewFromVid' },
    { id: 'e_img', from: 'img', to: 'ecNewFromVid' },
    { id: 'e_vid', from: 'vid', to: 'ecNewFromVid' }
  );
  await ctrl.run('ecNewFromVid');
  assert.equal(uploaded.length, 2);
  assert.deepEqual(uploaded.map(u => [u.kind, u.name]), [['image/png', 'hero.png'], ['video/mp4', 'dance.mp4']]);
  assert.equal(submitted.length, 1);
  assert.equal(submitted[0].model_id, 'minimax_h3_ref2va_tara');
  assert.equal(submitted[0].task_mode, 'motion_transfer');
  assert.deepEqual(Array.from(submitted[0].image_upload_tokens), ['tok_1']);
  assert.deepEqual(Array.from(submitted[0].video_upload_tokens), ['tok_2']);
  assert.equal(submitted[0].parameters.tara_enabled, true);
  assert.equal(submitted[0].parameters.tara_lora_strength, 1.0);
  assert.equal(submitted[0].parameters.tara_strength, 2.0);
});

test('同一 Colab 节点重复提交会清理旧 jobId/s.job，避免旧任务卡死为重复 submitting，且校验失败不污染历史成功任务', async () => {
  const flush = async () => { for (let i = 0; i < 20; i += 1) await Promise.resolve(); };
  const makeDeferred = () => {
    let resolve;
    const promise = new Promise(r => { resolve = r; });
    return { promise, resolve };
  };
  const makeEl = () => ({
    textContent: '',
    innerHTML: '',
    value: '',
    hidden: false,
    disabled: false,
    checked: false,
    scrollHeight: 680,
    offsetHeight: 680,
    style: {},
    classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
    setAttribute() {},
    querySelector: () => makeEl(),
    querySelectorAll: () => [],
    addEventListener() {}
  });
  const elMap = new Map();
  const getEl = id => {
    if (!elMap.has(id)) {
      const map = {
        '[data-easycolab-h3-slots]': makeEl(),
        '[data-easycolab-h3-model]': makeEl(),
        '[data-easycolab-h3-fields]': makeEl(),
        '[data-easycolab-h3-status]': makeEl(),
        '[data-easycolab-h3-run]': makeEl(),
        '[data-easycolab-h3-source-hint]': makeEl(),
        '[data-easycolab-h3-runtime]': makeEl(),
        '[data-easycolab-h3-progress]': makeEl(),
        '[data-easycolab-h3-bar]': makeEl(),
        '[data-easycolab-h3-stage]': makeEl(),
        '[data-easycolab-h3-percent]': makeEl(),
        '[data-easycolab-h3-header]': makeEl(),
        '[data-easycolab-h3-body]': makeEl()
      };
      elMap.set(id, { ...makeEl(), querySelector: sel => map[sel] || makeEl() });
    }
    return elMap.get(id);
  };

  const T1 = 'easycolab_h3_' + '1'.repeat(32);
  const T2 = 'easycolab_h3_' + '2'.repeat(32);
  const T3 = 'easycolab_h3_' + '3'.repeat(32);
  const T_OK = 'easycolab_h3_' + '4'.repeat(32);
  const nodes = {
    txt: { id: 'txt', type: 'text', content: 'draw a studio portrait' },
    ec: { id: 'ec', type: 'easycolab_h3', modelId: 'minimax_h3_image', parameters: {}, status: 'idle', width: 680, height: 480 },
    ec2: { id: 'ec2', type: 'easycolab_h3', modelId: 'minimax_h3_image', parameters: {}, status: 'idle', width: 680, height: 480 }
  };
  const edges = [
    { id: 'e_ec', from: 'txt', to: 'ec' },
    { id: 'e_ec2', from: 'txt', to: 'ec2' }
  ];

  const sandbox = {
    AbortController: class AbortController {
      constructor() { this.signal = {}; }
      abort() {}
    },
    setTimeout: () => 1,
    clearTimeout: () => {},
    addEventListener() {},
    removeEventListener() {}
  };
  sandbox.window = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(read('desktop-tasks.js'), sandbox);
  vm.runInContext(read('desktop-task-status-store.js'), sandbox);
  vm.runInContext(read('desktop-easycolab-h3-model.js'), sandbox);
  vm.runInContext(read('desktop-canvas-easycolab-h3.js'), sandbox);

  const store = sandbox.window.DesktopTaskStatusStore.create({ maxHistory: 20 });
  const registry = sandbox.window.DesktopTasks.createRegistry({
    reportStatus: entry => store.upsert(entry.task, {
      message: entry.message,
      tone: entry.tone,
      explicitFocus: entry.explicitFocus
    })
  });

  const submitPlan = [];
  const jobPlan = {
    [T1]: { task_id: T1, status: 'succeeded', progress: 100, progress_text: 'Colab MiniMax H3 生成完成，原始文件已归档' },
    [T2]: { task_id: T2, status: 'succeeded', progress: 100, progress_text: 'Colab MiniMax H3 生成完成，原始文件已归档' },
    [T3]: { task_id: T3, status: 'processing', progress: 81, progress_text: 'MiniMax-H3-Image 生成中' },
    [T_OK]: { task_id: T_OK, status: 'succeeded', progress: 100, progress_text: 'Colab MiniMax H3 生成完成，原始文件已归档' }
  };

  const ctrl = sandbox.window.DesktopCanvasEasyColabH3.create({
    model: sandbox.window.DesktopEasyColabH3Model,
    api: {
      catalog: async () => ({ ok: true, configured: true, connected: true, loaded_model_ids: ['minimax_h3_image'], models: { image: [], video: [] } }),
      submit: async () => {
        const next = submitPlan.shift();
        if (typeof next === 'function') return next();
        return next;
      },
      job: async id => jobPlan[id]
    },
    getCanvas: () => ({ nodes, edges }),
    getNodeState: id => nodes[id] || null,
    getNodeElement: id => (nodes[id] ? getEl(id) : null),
    getImageReferences: () => [],
    getTextNodes: id => edges.filter(e => e.to === id && nodes[e.from]?.type === 'text').map(e => nodes[e.from]),
    getNegativeTextNodes: () => [],
    materializeText: node => node.content || '',
    audioAssets: { get: async () => null },
    refreshVideoNode() {},
    applyNodeLayout() {},
    updateLinkPath() {},
    saveState() {},
    reportStatus: feedback => registry.report('easycolab_h3', feedback)
  });

  registry.register('easycolab_h3', { client: () => ({}), showStatus: ctrl.showStatus });
  ctrl.reconcile();
  const keys = items => Array.from(items, e => e.key);

  // Run #1 succeeds -> task:T1 moves to history
  submitPlan.push({ task_id: T1, status: 'queued' });
  await ctrl.run('ec');
  await flush();
  assert.deepEqual(keys(store.list('active')), []);
  assert.deepEqual(keys(store.list('history')), [`task:${T1}`]);
  assert.equal(store.list('history')[0].task.status, 'succeeded');

  // Run #2 pauses during submit + simulates click-bubbling selectNode -> registry.showStatus
  const submit2 = makeDeferred();
  submitPlan.push(() => submit2.promise);
  const run2Promise = ctrl.run('ec');
  await flush();
  registry.showStatus('ec');
  assert.deepEqual(keys(store.list('history')), [`task:${T1}`]);
  assert.equal(store.list('history')[0].task.status, 'succeeded');
  assert.deepEqual(keys(store.list('active')), ['node:easycolab_h3:ec']);
  assert.equal(store.list('active')[0].task.status, 'submitting');
  assert.match(store.list('active')[0].message, /正在上传参考素材并提交任务/);
  assert.doesNotMatch(store.list('active')[0].message, /Colab MiniMax H3 生成完成/);

  submit2.resolve({ task_id: T2, status: 'queued' });
  await run2Promise;
  await flush();
  assert.deepEqual(keys(store.list('active')), []);
  assert.deepEqual(keys(store.list('history')), [`task:${T2}`, `task:${T1}`]);

  // Run #3 pauses during submit + showStatus, then polls at 81% -> only 1 active entry, 0 stale submitting rows
  const submit3 = makeDeferred();
  submitPlan.push(() => submit3.promise);
  const run3Promise = ctrl.run('ec');
  await flush();
  registry.showStatus('ec');
  assert.deepEqual(keys(store.list('active')), ['node:easycolab_h3:ec']);
  submit3.resolve({ task_id: T3, status: 'queued' });
  await run3Promise;
  await flush();
  assert.deepEqual(keys(store.list('active')), [`task:${T3}`]);
  assert.equal(store.list('active')[0].task.progress, 81);
  assert.equal(store.list('active')[0].task.status, 'processing');
  assert.deepEqual(keys(store.list('history')), [`task:${T2}`, `task:${T1}`]);

  // Pre-submit validation failure after T_OK succeeded keeps task:T_OK intact in history
  submitPlan.push({ task_id: T_OK, status: 'queued' });
  await ctrl.run('ec2');
  await flush();
  nodes.ec2.resultJobId = T_OK;
  edges.splice(edges.findIndex(e => e.id === 'e_ec2'), 1);
  await ctrl.run('ec2');
  await flush();
  assert.equal(Array.from(store.list('history')).find(e => e.key === `task:${T_OK}`)?.task?.status, 'succeeded');
  assert.deepEqual(keys(store.list('failed')), ['node:easycolab_h3:ec2']);
  assert.equal(nodes.ec2.resultJobId, T_OK);
});

test('支持参考视频的模型渲染「保留参考视频原声」开关，TARA 默认开启且正确提交布尔值', async () => {
  const uploaded = [];
  const submitted = [];
  const nodes = {
    txt: { id: 'txt', type: 'text', content: 'Dance like <Video 1>' },
    img: { id: 'img', type: 'image', name: 'hero.png', imageUrl: '/hero.png' },
    vid: { id: 'vid', type: 'video', fileName: 'dance.mp4', videoUrl: '/dance.mp4', width: 720, height: 1280 },
    ecTara: { id: 'ecTara', type: 'easycolab_h3', modelId: 'minimax_h3_ref2va_tara', parameters: {}, telegramEnabled: false }
  };
  const edges = [
    { id: 'e_txt', from: 'txt', to: 'ecTara' },
    { id: 'e_img', from: 'img', to: 'ecTara' },
    { id: 'e_vid', from: 'vid', to: 'ecTara' }
  ];
  const makeEl = () => ({
    textContent: '', innerHTML: '', value: '', hidden: false, disabled: false, checked: false,
    scrollHeight: 680, offsetHeight: 680, style: {},
    classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
    setAttribute() {}, querySelector: () => makeEl(), querySelectorAll: () => [], addEventListener() {}
  });
  const elMap = new Map();
  const getEl = id => {
    if (!elMap.has(id)) {
      const m = {
        '[data-easycolab-h3-slots]': makeEl(), '[data-easycolab-h3-model]': makeEl(),
        '[data-easycolab-h3-fields]': makeEl(), '[data-easycolab-h3-status]': makeEl(),
        '[data-easycolab-h3-icon]': makeEl(), '[data-easycolab-h3-title]': makeEl(),
        '[data-easycolab-h3-subtitle]': makeEl(), '[data-easycolab-h3-runtime]': makeEl(),
        '[data-easycolab-h3-source-hint]': makeEl(), '[data-easycolab-h3-wake]': makeEl(),
        '[data-easycolab-h3-stop]': makeEl(), '[data-easycolab-h3-download]': makeEl(),
        '[data-easycolab-h3-load]': makeEl(), '[data-easycolab-h3-run]': makeEl(),
        '[data-easycolab-h3-resend]': makeEl(), '[data-easycolab-h3-telegram]': makeEl(),
        '[data-easycolab-h3-autosleep]': makeEl(), '[data-easycolab-h3-progress]': makeEl(),
        '[data-easycolab-h3-bar]': makeEl(), '[data-easycolab-h3-percent]': makeEl(),
        '[data-easycolab-h3-stage]': makeEl()
      };
      elMap.set(id, {
        ...makeEl(),
        scrollHeight: 680, offsetHeight: 680,
        querySelector: sel => m[sel] || makeEl()
      });
    }
    return elMap.get(id);
  };

  const sandbox = {
    AbortController: class AbortController {
      constructor() { this.signal = {}; }
      abort() {}
    },
    setTimeout: () => 1,
    clearTimeout: () => {},
    window: { addEventListener() {}, removeEventListener() {} }
  };
  vm.runInNewContext(read('desktop-canvas-easycolab-h3.js'), sandbox);
  const ctrl = sandbox.window.DesktopCanvasEasyColabH3.create({
    model,
    api: {
      catalog: async () => ({ ok: true, configured: true, connected: false, loaded_model_ids: [], models: { image: [], video: [] } }),
      sourceBlob: async (src, kind) => ({ size: 16, type: kind === 'video' ? 'video/mp4' : 'image/png', src }),
      upload: async (blob, name) => {
        const tok = `tok_${uploaded.length + 1}`;
        uploaded.push({ tok, kind: blob.type, name });
        return tok;
      },
      submit: async body => {
        submitted.push(body);
        return { task_id: `easycolab_h3_${'b'.repeat(31)}${submitted.length}`, status: 'queued' };
      },
      job: async id => ({ task_id: id, status: 'succeeded', progress: 100, result_files: ['out.mp4'], video_paths: ['/video/out.mp4'] })
    },
    getCanvas: () => ({ nodes, edges }),
    getNodeState: id => nodes[id] || null,
    getNodeElement: id => (nodes[id] ? getEl(id) : null),
    getImageReferences: id => edges.filter(e => e.to === id && nodes[e.from]?.type === 'image').map(e => ({ url: nodes[e.from].imageUrl, name: nodes[e.from].name })),
    getTextNodes: id => edges.filter(e => e.to === id && nodes[e.from]?.type === 'text').map(e => nodes[e.from]),
    getNegativeTextNodes: () => [],
    materializeText: node => node.content || '',
    audioAssets: { get: async () => null },
    refreshVideoNode() {},
    applyNodeLayout() {},
    updateLinkPath() {},
    saveState() {},
    reportStatus() {}
  });

  // TARA renders checked by default
  const taraHtml = ctrl.nodeHtml({ id: 'ec-tara', type: 'easycolab_h3', modelId: 'minimax_h3_ref2va_tara', parameters: {} });
  assert.match(taraHtml, /data-easycolab-h3-field="keep_ref_video_audio"\s+checked/);
  assert.match(taraHtml, /保留参考视频原声/);

  // 10Eros-Max & TriPRISM multiref render unchecked by default
  for (const modelId of ['minimax_h3_10eros_max', 'minimax_h3_triprism']) {
    const multirefHtml = ctrl.nodeHtml({ id: `ec-${modelId}-mr`, type: 'easycolab_h3', modelId, parameters: { task_mode: 'multiref' } });
    assert.match(multirefHtml, /data-easycolab-h3-field="keep_ref_video_audio"/);
    assert.doesNotMatch(multirefHtml, /data-easycolab-h3-field="keep_ref_video_audio"\s+checked/);

    // t2va and fl2va do not render the toggle
    for (const nonVidMode of ['t2va', 'fl2va']) {
      const hiddenHtml = ctrl.nodeHtml({ id: `ec-${modelId}-${nonVidMode}`, type: 'easycolab_h3', modelId, parameters: { task_mode: nonVidMode } });
      assert.doesNotMatch(hiddenHtml, /keep_ref_video_audio/);
    }
  }

  // Non-video-ref models (image, sulphur3) never render the toggle
  assert.doesNotMatch(ctrl.nodeHtml({ id: 'ec-img', type: 'easycolab_h3', modelId: 'minimax_h3_image', parameters: {} }), /keep_ref_video_audio/);
  assert.doesNotMatch(ctrl.nodeHtml({ id: 'ec-s3', type: 'easycolab_h3', modelId: 'minimax_h3_sulphur3', parameters: {} }), /keep_ref_video_audio/);

  // Submit honors default true and explicit false on TARA
  const flush = async () => { for (let i = 0; i < 10; i += 1) await Promise.resolve(); };
  ctrl.reconcile();
  await ctrl.run('ecTara');
  await flush();
  assert.equal(submitted.length, 1);
  assert.equal(submitted[0].parameters.keep_ref_video_audio, true);
  assert.equal(nodes.ecTara.status, 'succeeded');

  nodes.ecTara.parameters.keep_ref_video_audio = false;
  await ctrl.run('ecTara');
  await flush();
  assert.equal(submitted.length, 2);
  assert.equal(submitted[1].parameters.keep_ref_video_audio, false);
});

test('H3-Image 节点默认勾选 KOOK 尘星 LoRA 并提交强度参数', async () => {
  const submitted = [];
  const makeNode = (id, modelId, parameters = {}) => ({
    id,
    type: 'easycolab_h3',
    modelId,
    status: 'idle',
    parameters,
    telegramEnabled: false
  });
  const nodes = {
    ecImg: makeNode('ecImg', 'minimax_h3_image', { lora_strength: 0.9 }),
    txt: { id: 'txt', type: 'text', content: 'studio portrait' }
  };
  const edges = [{ id: 'e_txt', from: 'txt', to: 'ecImg' }];
  const makeEl = () => ({
    textContent: '', innerHTML: '', value: '', hidden: false, disabled: false, checked: false,
    scrollHeight: 680, offsetHeight: 680, style: {},
    classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
    setAttribute() {}, querySelector: () => makeEl(), querySelectorAll: () => [], addEventListener() {}
  });
  const elMap = new Map();
  const getEl = id => {
    if (!elMap.has(id)) {
      const m = {
        '[data-easycolab-h3-slots]': makeEl(), '[data-easycolab-h3-model]': makeEl(),
        '[data-easycolab-h3-fields]': makeEl(), '[data-easycolab-h3-status]': makeEl(),
        '[data-easycolab-h3-icon]': makeEl(), '[data-easycolab-h3-title]': makeEl(),
        '[data-easycolab-h3-subtitle]': makeEl(), '[data-easycolab-h3-runtime]': makeEl(),
        '[data-easycolab-h3-source-hint]': makeEl(), '[data-easycolab-h3-wake]': makeEl(),
        '[data-easycolab-h3-stop]': makeEl(), '[data-easycolab-h3-download]': makeEl(),
        '[data-easycolab-h3-load]': makeEl(), '[data-easycolab-h3-run]': makeEl(),
        '[data-easycolab-h3-resend]': makeEl(), '[data-easycolab-h3-telegram]': makeEl(),
        '[data-easycolab-h3-autosleep]': makeEl(), '[data-easycolab-h3-progress]': makeEl(),
        '[data-easycolab-h3-bar]': makeEl(), '[data-easycolab-h3-percent]': makeEl(),
        '[data-easycolab-h3-stage]': makeEl()
      };
      elMap.set(id, {
        ...makeEl(),
        scrollHeight: 680, offsetHeight: 680,
        querySelector: sel => m[sel] || makeEl()
      });
    }
    return elMap.get(id);
  };
  const sandbox = {
    AbortController: class AbortController {
      constructor() { this.signal = {}; }
      abort() {}
    },
    setTimeout: () => 1,
    clearTimeout: () => {},
    window: { addEventListener() {}, removeEventListener() {} }
  };
  vm.runInNewContext(read('desktop-canvas-easycolab-h3.js'), sandbox);
  const ctrl = sandbox.window.DesktopCanvasEasyColabH3.create({
    model,
    api: {
      catalog: async () => ({ ok: true, configured: true, connected: false, loaded_model_ids: [], models: { image: [], video: [] } }),
      submit: async body => {
        submitted.push(body);
        return { task_id: `easycolab_h3_${'c'.repeat(31)}${submitted.length}`, status: 'queued' };
      },
      job: async id => ({ task_id: id, status: 'succeeded', progress: 100, result_files: ['out.png'], image_paths: ['/image/out.png'] })
    },
    getCanvas: () => ({ nodes, edges }),
    getNodeState: id => nodes[id] || null,
    getNodeElement: id => (nodes[id] ? getEl(id) : null),
    getImageReferences: () => [],
    getTextNodes: id => edges.filter(e => e.to === id && nodes[e.from]?.type === 'text').map(e => nodes[e.from]),
    getNegativeTextNodes: () => [],
    materializeText: node => node.content || '',
    audioAssets: { get: async () => null },
    setImageFromResult() {},
    applyNodeLayout() {},
    updateLinkPath() {},
    saveState() {},
    reportStatus() {}
  });

  const htmlDefault = ctrl.nodeHtml(makeNode('ec-def', 'minimax_h3_image', {}));
  assert.match(htmlDefault, /data-easycolab-h3-field="lora_enabled"\s+checked/);
  assert.match(htmlDefault, /data-easycolab-h3-field="lora_strength"[^>]*value="0\.8"/);

  const htmlDisabled = ctrl.nodeHtml(makeNode('ec-off', 'minimax_h3_image', { lora_enabled: false }));
  assert.doesNotMatch(htmlDisabled, /data-easycolab-h3-field="lora_enabled"\s+checked/);
  assert.doesNotMatch(htmlDisabled, /data-easycolab-h3-field="lora_strength"/);

  const flush = async () => { for (let i = 0; i < 10; i += 1) await Promise.resolve(); };
  ctrl.reconcile();
  await ctrl.run('ecImg');
  await flush();
  assert.equal(submitted.length, 1);
  assert.equal(submitted[0].parameters.lora_enabled, true);
  assert.equal(submitted[0].parameters.lora_strength, 0.9);

  nodes.ecImg.parameters.lora_enabled = false;
  await ctrl.run('ecImg');
  await flush();
  assert.equal(submitted.length, 2);
  assert.equal(submitted[1].parameters.lora_enabled, false);
});
