const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { hasCacheKey } = require('./asset_keys.cjs');

const frontendDir = path.join(__dirname, '../frontend');
const scriptsDir = path.join(frontendDir, 'scripts');
const stylesDir = path.join(frontendDir, 'styles');
const readScript = name => fs.readFileSync(path.join(scriptsDir, name), 'utf8');

function createTimerSandbox(extra = {}) {
  const events = [];
  const sandbox = {
    URL,
    CustomEvent: function CustomEvent(type, init = {}) {
      this.type = type;
      this.detail = init.detail;
    },
    setTimeout: (fn, ms) => ({ fn, ms }),
    clearTimeout: () => {},
    window: {
      confirm: () => true,
      dispatchEvent(evt) {
        events.push(evt.type);
      },
      addEventListener() {},
      DesktopResults: null,
      ...extra.window,
    },
    ...extra,
  };
  return { sandbox, events };
}

test('DesktopColabAPI routes every Colab lifecycle endpoint through api.json', async () => {
  const calls = [];
  const sandbox = {
    window: {},
    api: {
      async json(url, options = {}) {
        calls.push({ url, options });
        return { ok: true };
      },
    },
  };
  vm.runInNewContext(readScript('desktop-colab-api.js'), sandbox);
  const colabApi = sandbox.window.DesktopColabAPI;
  assert.ok(colabApi);

  await colabApi.status(false);
  await colabApi.status(true);
  await colabApi.oauthStart();
  await colabApi.oauthFinish('sid-1', 'code-1');
  await colabApi.switchAccount('a@example.com');
  await colabApi.deleteAccount('b@example.com');
  await colabApi.importLocalAccounts();
  await colabApi.wake({ gpu: 'G4' });
  await colabApi.cancelWake();
  await colabApi.recover({ account: 'a@example.com' });
  await colabApi.stop({ scope: 'all' });

  assert.deepEqual(
    calls.map(c => `${c.options.method || 'GET'} ${c.url}`),
    [
      'GET /api/colab/status',
      'GET /api/colab/status?refresh=1',
      'POST /api/colab/oauth/start',
      'POST /api/colab/oauth/finish',
      'POST /api/colab/accounts/switch',
      'POST /api/colab/accounts/delete',
      'POST /api/colab/accounts/import-local',
      'POST /api/colab/runtime/wake',
      'POST /api/colab/runtime/wake/cancel',
      'POST /api/colab/runtime/recover',
      'POST /api/colab/runtime/stop',
    ]
  );
  assert.equal(JSON.parse(calls[3].options.body).code, 'code-1');
  assert.equal(JSON.parse(calls[10].options.body).scope, 'all');
});

test('DesktopColabSettings renders cleanly without <details>, validates OAuth origin, and handles wake/stop events', async () => {
  const { sandbox, events } = createTimerSandbox();
  vm.runInNewContext(readScript('desktop-colab-settings.js'), sandbox);

  let statusPayload = {
    ok: true,
    sdk: { available: true },
    state: 'sleeping',
    active_email: 'user@example.com',
    accounts: [
      {
        email: 'user@example.com',
        is_active: true,
        paid_balance: 82.5,
        burn_rate_hourly: 0.0,
        active_assignments: 0,
        accelerators: [],
        status_ok: true,
      },
    ],
    total_active_vms: 0,
    total_burn_rate_hourly: 0.0,
    total_paid_balance: 82.5,
    runtime: { active: false, gpu: '', idle_remaining_seconds: null },
    wake: { waking: false, phase: 'idle', message: '', error: '', logs: ['[04:00:00] init'] },
    config: { default_gpu: 'G4', idle_timeout_minutes: 20, persistent_wake: true, race_accounts: false },
  };

  let oauthUrl = 'https://evil.example.com/phish';
  const colabApi = {
    async status() { return statusPayload; },
    async oauthStart() { return { ok: true, session_id: 's-1', authorize_url: oauthUrl }; },
    async oauthFinish(sid, code) { return { ok: true, email: 'new@example.com', sid, code }; },
    async importLocalAccounts() { return { ok: true, imported_count: 1 }; },
    async switchAccount() { return { ok: true }; },
    async deleteAccount() { return { ok: true }; },
    async wake() {
      statusPayload = {
        ...statusPayload,
        state: 'waking',
        wake: { waking: true, phase: 'allocating', message: '正在申请 G4…', error: '', logs: ['a'] },
      };
      return { ok: true };
    },
    async cancelWake() { return { ok: true }; },
    async recover() { return { ok: true, message: '已无损恢复 Colab 服务连接' }; },
    async stop() { return { ok: true, message: '已释放 Colab 云端实例' }; },
  };

  let renders = 0;
  let runtimeChangedCalls = 0;
  const controller = sandbox.window.DesktopColabSettings.create({
    api: colabApi,
    renderCard: (title, sections, ok) => `<section class="${ok ? 'is-ok' : ''}"><h3>${title}</h3>${sections.join('')}</section>`,
    escapeHtml: s => String(s ?? '').replace(/[&<>"']/g, ch => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch])),
    onRender: () => { renders += 1; },
    onRuntimeChanged: () => { runtimeChangedCalls += 1; },
  });

  await controller.refresh(false);
  const html = controller.render('<div data-colab-pref></div>', '<div data-manual></div>', {});
  assert.doesNotMatch(html, /<details/i);
  assert.match(html, /Google Colab 云端算力/);
  assert.match(html, /user@example\.com/);
  assert.match(html, /82\.50 CU/);
  assert.match(html, /唤醒并连接 GPU/);
  assert.match(html, /data-colab-action="stop-all"[^>]*>关闭云端主机并释放实例/);
  assert.doesNotMatch(html, /class="desk-button--danger"\s+data-colab-action="stop-all"/);
  assert.match(html, /data-colab-manual-box\s+hidden/);

  // Non-Google OAuth authorize_url must be rejected.
  const makeClickEvent = (action, extra = {}) => ({
    preventDefault() {},
    target: {
      closest: sel => sel === '[data-colab-action]'
        ? {
            dataset: { colabAction: action, ...extra.dataset },
            disabled: false,
            closest: () => ({
              querySelector: q => extra.queries?.[q] || null,
            }),
          }
        : null,
    },
  });

  assert.equal(controller.handleClick(makeClickEvent('oauth-start')), true);
  await new Promise(r => setImmediate(r));
  let afterBadOauth = controller.render('', '', {});
  assert.match(afterBadOauth, /Google 授权链接校验失败/);

  // Valid Google origin is accepted.
  oauthUrl = 'https://accounts.google.com/o/oauth2/auth?client_id=123';
  assert.equal(controller.handleClick(makeClickEvent('oauth-start')), true);
  await new Promise(r => setImmediate(r));
  let afterGoodOauth = controller.render('', '', {});
  assert.match(afterGoodOauth, /data-colab-oauth-code/);
  assert.match(afterGoodOauth, /打开 Google 授权页/);

  // Wake -> finish polling transition dispatches desktop:easycolab-h3-settings-updated.
  assert.equal(controller.handleClick(makeClickEvent('wake')), true);
  await new Promise(r => setImmediate(r));
  // Failed wake must replace stale "已发起 G4 实例唤醒与部署" banner text with actual wake.error.
  statusPayload = {
    ...statusPayload,
    state: 'sleeping',
    runtime: { active: false, gpu: '', idle_remaining_seconds: null },
    wake: { waking: false, phase: 'error', message: '唤醒失败: timed out', error: 'timed out after 60 seconds', logs: ['err'] },
  };
  await controller.refresh(false, { silent: true });
  const failedWakeHtml = controller.render('<div data-colab-pref></div>', '<div data-manual></div>', {});
  assert.match(failedWakeHtml, /timed out after 60 seconds/);
  assert.doesNotMatch(failedWakeHtml, /已发起 G4 实例唤醒与部署/);

  // Re-wake -> ready transition dispatches desktop:easycolab-h3-settings-updated.
  assert.equal(controller.handleClick(makeClickEvent('wake')), true);
  await new Promise(r => setImmediate(r));
  statusPayload = {
    ...statusPayload,
    state: 'connected',
    runtime: { active: true, gpu: 'G4', idle_remaining_seconds: 1200 },
    wake: { waking: false, phase: 'ready', message: '', error: '', logs: ['done'] },
  };
  await controller.refresh(false);
  const connectedHtml = controller.render('<div data-colab-pref></div>', '<div data-manual></div>', {});
  assert.match(connectedHtml, /class="desk-button--danger"\s+data-colab-action="stop-all"/);
  assert.ok(runtimeChangedCalls >= 1);
  assert.ok(events.includes('desktop:easycolab-h3-settings-updated'));
  assert.ok(renders > 0);
  controller.stopPolling();
});

test('H3 canvas controller renders Colab wake, recover, and connected telemetry controls safely', async () => {
  const modelCtx = { window: {} };
  vm.runInNewContext(readScript('desktop-easycolab-h3-model.js'), modelCtx);
  const model = modelCtx.window.DesktopEasyColabH3Model;

  let currentCatalog = {
    ok: true,
    configured: false,
    connected: false,
    connection_source: 'none',
    auto_load_model: true,
    loaded_model_ids: [],
    gpu: {},
    models: [],
    colab: {
      sdk_available: true,
      has_accounts: true,
      active_email: 'user@example.com',
      state: 'sleeping',
      managed_active: false,
      gpu: 'G4',
      paid_balance: 77.5,
      burn_rate_hourly: 0.0,
      waking: false,
    },
  };

  const makeEl = () => ({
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
  });

  const elsByAttr = {
    '[data-easycolab-h3-status]': makeEl(),
    '[data-easycolab-h3-wake]': makeEl(),
    '[data-easycolab-h3-stop]': makeEl(),
    '[data-easycolab-h3-download]': makeEl(),
    '[data-easycolab-h3-load]': makeEl(),
    '[data-easycolab-h3-run]': makeEl(),
    '[data-easycolab-h3-resend]': makeEl(),
    '[data-easycolab-h3-source-hint]': makeEl(),
    '[data-easycolab-h3-runtime]': makeEl(),
    '[data-easycolab-h3-progress]': makeEl(),
    '[data-easycolab-h3-bar]': makeEl(),
    '[data-easycolab-h3-stage]': makeEl(),
    '[data-easycolab-h3-percent]': makeEl(),
    '[data-easycolab-h3-model]': makeEl(),
    '[data-easycolab-h3-fields]': makeEl(),
    '[data-easycolab-h3-feedback]': makeEl(),
    '[data-easycolab-h3-slots]': makeEl(),
    '[data-easycolab-h3-body]': makeEl(),
    '[data-easycolab-h3-header]': makeEl(),
  };

  const node = { id: 'h3-colab-1', type: 'easycolab_h3', modelId: 'minimax_h3_10eros_max', parameters: {}, status: 'idle', width: 640, height: 480 };
  const bodyEl = {
    scrollHeight: 480,
    style: {},
    querySelector: sel => elsByAttr[sel] || makeEl(),
    querySelectorAll: () => [],
    addEventListener() {},
    removeEventListener() {},
  };

  const listeners = new Map();
  const sandbox = {
    AbortController: class AbortController {
      constructor() { this.signal = {}; }
      abort() {}
    },
    setTimeout: () => 1,
    clearTimeout: () => {},
    window: {
      addEventListener(type, fn) { listeners.set(type, fn); },
      DesktopColabAPI: {
        wake: async () => ({ ok: true }),
        cancelWake: async () => ({ ok: true }),
        recover: async () => ({ ok: true }),
        stop: async () => ({ ok: true }),
      },
    },
  };
  vm.runInNewContext(readScript('desktop-canvas-easycolab-h3.js'), sandbox);
  const controller = sandbox.window.DesktopCanvasEasyColabH3.create({
    model,
    api: { catalog: async () => currentCatalog },
    getCanvas: () => ({ nodes: { [node.id]: node }, edges: [] }),
    getNodeState: id => (id === node.id ? node : null),
    getNodeElement: id => (id === node.id ? bodyEl : null),
    getImageReferences: () => [],
    getTextNodes: () => [],
    getNegativeTextNodes: () => [],
    materializeText: () => '',
    audioAssets: () => [],
    syncNode: () => {},
    saveState: () => {},
    reportStatus: () => {},
    setNodePrompt: () => {},
    updateLinkPath: () => {},
  });

  const initialHtml = controller.nodeHtml(node);
  assert.match(initialHtml, /data-easycolab-h3-wake/);
  assert.match(initialHtml, /data-easycolab-h3-stop/);

  controller.reconcile();
  const flush = () => new Promise(r => setTimeout(r, 10));
  await flush();

  // Sleeping with bound account: show "唤醒 GPU", hide stop.
  assert.equal(elsByAttr['[data-easycolab-h3-wake]'].hidden, false);
  assert.equal(elsByAttr['[data-easycolab-h3-wake]'].textContent, '唤醒 GPU');
  assert.equal(elsByAttr['[data-easycolab-h3-stop]'].hidden, true);
  assert.match(elsByAttr['[data-easycolab-h3-runtime]'].textContent, /77\.50 CU/);

  const reloadCatalog = async () => {
    listeners.get('desktop:easycolab-h3-settings-updated')?.();
    await flush();
  };

  // Waking state: show "取消唤醒".
  currentCatalog = {
    ...currentCatalog,
    colab: { ...currentCatalog.colab, state: 'waking', waking: true, wake_message: '正在申请 G4 GPU…' },
  };
  await reloadCatalog();
  assert.equal(elsByAttr['[data-easycolab-h3-wake]'].hidden, false);
  assert.equal(elsByAttr['[data-easycolab-h3-wake]'].textContent, '取消唤醒');
  assert.equal(elsByAttr['[data-easycolab-h3-status]'].textContent, '唤醒中');

  // Detached running VM: show "恢复连接" + "释放".
  currentCatalog = {
    ...currentCatalog,
    colab: { ...currentCatalog.colab, state: 'running_detached', waking: false },
  };
  await reloadCatalog();
  assert.equal(elsByAttr['[data-easycolab-h3-wake]'].hidden, false);
  assert.equal(elsByAttr['[data-easycolab-h3-wake]'].textContent, '恢复连接');
  assert.equal(elsByAttr['[data-easycolab-h3-stop]'].hidden, false);

  // Connected managed Colab with 0/4 weights: show download button, hide load button.
  currentCatalog = {
    ...currentCatalog,
    configured: true,
    connected: true,
    connection_source: 'managed_colab',
    model_states: {
      minimax_h3_10eros_max: { downloaded_count: 0, total_count: 4, all_downloaded: false, model_loaded: false },
    },
    gpu: { gpu_name: 'RTX PRO 6000', vram_free_gb: 88.2, vram_total_gb: 96.0 },
    colab: {
      ...currentCatalog.colab,
      state: 'connected',
      managed_active: true,
      burn_rate_hourly: 12.5,
      idle_remaining_seconds: 1140,
    },
  };
  await reloadCatalog();
  assert.equal(elsByAttr['[data-easycolab-h3-wake]'].hidden, true);
  assert.equal(elsByAttr['[data-easycolab-h3-stop]'].hidden, false);
  assert.equal(elsByAttr['[data-easycolab-h3-download]'].hidden, false);
  assert.equal(elsByAttr['[data-easycolab-h3-download]'].textContent, '下载权重 (0/4)');
  assert.equal(elsByAttr['[data-easycolab-h3-load]'].hidden, true);
  assert.equal(elsByAttr['[data-easycolab-h3-status]'].textContent, '待下载');
  assert.match(elsByAttr['[data-easycolab-h3-runtime]'].textContent, /12\.50 CU\/h/);
  assert.match(elsByAttr['[data-easycolab-h3-runtime]'].textContent, /19分后休眠/);

  // Actively downloading: show percentage & progress message, disable download button.
  currentCatalog = {
    ...currentCatalog,
    model_states: {
      minimax_h3_10eros_max: { downloaded_count: 2, total_count: 4, all_downloaded: false, model_loaded: false },
    },
    gpu: {
      ...currentCatalog.gpu,
      is_downloading: true,
      task_progress: 0.5,
      task_message: '正在下载权重 2/4',
    },
  };
  await reloadCatalog();
  assert.equal(elsByAttr['[data-easycolab-h3-download]'].hidden, false);
  assert.equal(elsByAttr['[data-easycolab-h3-download]'].disabled, true);
  assert.equal(elsByAttr['[data-easycolab-h3-download]'].textContent, '下载中 50%');
  assert.equal(elsByAttr['[data-easycolab-h3-status]'].textContent, '下载权重');
  assert.equal(elsByAttr['[data-easycolab-h3-source-hint]'].textContent, '正在下载权重 2/4');

  // Weights downloaded, not yet in VRAM: hide download, show load button.
  currentCatalog = {
    ...currentCatalog,
    model_states: {
      minimax_h3_10eros_max: { downloaded_count: 4, total_count: 4, all_downloaded: true, model_loaded: false },
    },
    gpu: { ...currentCatalog.gpu, is_downloading: false, task_progress: 0, task_message: '' },
  };
  await reloadCatalog();
  assert.equal(elsByAttr['[data-easycolab-h3-download]'].hidden, true);
  assert.equal(elsByAttr['[data-easycolab-h3-load]'].hidden, false);
  assert.equal(elsByAttr['[data-easycolab-h3-load]'].textContent, '加载模型');
  assert.equal(elsByAttr['[data-easycolab-h3-status]'].textContent, '待加载');

  // Model loaded in VRAM: hide both download and load buttons, show ready status.
  currentCatalog = {
    ...currentCatalog,
    loaded_model_ids: ['minimax_h3_10eros_max'],
    model_states: {
      minimax_h3_10eros_max: { downloaded_count: 4, total_count: 4, all_downloaded: true, model_loaded: true },
    },
  };
  await reloadCatalog();
  assert.equal(elsByAttr['[data-easycolab-h3-download]'].hidden, true);
  assert.equal(elsByAttr['[data-easycolab-h3-load]'].hidden, true);
  assert.equal(elsByAttr['[data-easycolab-h3-status]'].textContent, '已就绪');

  controller.disposeAll();
});

test('DesktopColabSettings renders cloud model weight/VRAM manager cleanly and triggers download/load/unload/poll', async () => {
  const scheduled = [];
  const { sandbox, events } = createTimerSandbox({
    setTimeout: (fn, ms) => {
      const handle = { fn, ms };
      scheduled.push(handle);
      return handle;
    },
  });
  vm.runInNewContext(readScript('desktop-colab-settings.js'), sandbox);

  const statusPayload = {
    ok: true,
    sdk: { available: true },
    state: 'connected',
    active_email: 'user@example.com',
    accounts: [{ email: 'user@example.com', is_active: true, paid_balance: 100.0, burn_rate_hourly: 12.0, active_assignments: 1, accelerators: ['G4'], status_ok: true }],
    total_active_vms: 1,
    total_burn_rate_hourly: 12.0,
    total_paid_balance: 100.0,
    runtime: { active: true, gpu: 'G4', idle_remaining_seconds: 1200 },
    wake: { waking: false, phase: 'ready', message: '', error: '', logs: [] },
    config: { default_gpu: 'G4', idle_timeout_minutes: 20, persistent_wake: true, race_accounts: false },
  };

  let h3CatalogPayload = {
    ok: true,
    configured: true,
    connected: true,
    loaded_model_ids: ['minimax_h3_image'],
    model_states: {
      minimax_h3_10eros_max: { downloaded_count: 0, total_count: 4, all_downloaded: false, model_loaded: false },
      minimax_h3_sulphur3: { downloaded_count: 4, total_count: 4, all_downloaded: true, model_loaded: false },
      minimax_h3: { downloaded_count: 0, total_count: 4, all_downloaded: false, model_loaded: false },
      minimax_h3_image: { downloaded_count: 4, total_count: 4, all_downloaded: true, model_loaded: true },
    },
    gpu: {
      gpu_name: 'RTX PRO 6000',
      vram_free_gb: 60.0,
      vram_total_gb: 96.0,
      ram_free_gb: 173.0,
      ram_total_gb: 177.0,
      disk_free_gb: 110.0,
      disk_total_gb: 236.0,
      is_downloading: false,
      is_loading_vram: false,
      task_progress: 0.0,
      task_message: '',
      current_model: '',
      active_model_id: '',
    },
    models: {
      video: [
        { id: 'minimax_h3_10eros_max', kind: 'video', short_label: '10Eros-Max', repo_id: 'TenStrip/10Eros-Max' },
        { id: 'minimax_h3_sulphur3', kind: 'video', short_label: 'Sulphur-3', repo_id: 'TenStrip/Sulphur-3' },
        { id: 'minimax_h3', kind: 'video', short_label: 'MiniMax-H3', repo_id: 'MiniMaxAI/MiniMax-H3' },
      ],
      image: [
        { id: 'minimax_h3_image', kind: 'image', short_label: 'H3-Image 4K', repo_id: 'MiniMaxAI/MiniMax-H3-Image' },
      ],
    },
  };

  const h3Calls = [];
  const h3Api = {
    async catalog(force = false) {
      h3Calls.push(['catalog', Boolean(force)]);
      return h3CatalogPayload;
    },
    async downloadModel(id) {
      h3Calls.push(['download', id]);
      h3CatalogPayload = {
        ...h3CatalogPayload,
        gpu: { ...h3CatalogPayload.gpu, is_downloading: true, task_progress: 0.25, task_message: `正在下载 ${id}`, current_model: id },
      };
      return { ok: true, message: `已开始下载 ${id}` };
    },
    async loadModel(id) {
      h3Calls.push(['load', id]);
      return { ok: true, message: `已开始加载 ${id}` };
    },
    async unloadModel(id) {
      h3Calls.push(['unload', id]);
      h3CatalogPayload = {
        ...h3CatalogPayload,
        loaded_model_ids: id ? h3CatalogPayload.loaded_model_ids.filter(x => x !== id) : [],
      };
      return { ok: true, message: id ? `已卸载 ${id}` : '已清空显存' };
    },
  };

  const notifications = [];
  const controller = sandbox.window.DesktopColabSettings.create({
    api: { async status() { return statusPayload; } },
    h3Api,
    renderCard: (title, sections, ok) => `<section class="${ok ? 'is-ok' : ''}"><h3>${title}</h3>${sections.join('')}</section>`,
    escapeHtml: s => String(s ?? '').replace(/[&<>"']/g, ch => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch])),
    onRender: () => {},
    notify: (msg, t) => notifications.push({ msg, tone: t }),
  });

  await controller.refresh(false);
  const html = controller.render('', '', { managed_connected: true });
  assert.doesNotMatch(html, /<details/i);
  assert.match(html, /云端模型权重与显存/);
  assert.match(html, /内存 173\.0\/177 GB 可用/);
  assert.match(html, /10Eros-Max/);
  assert.match(html, /Sulphur-3/);
  assert.match(html, /MiniMax-H3/);
  assert.match(html, /H3-Image 4K/);
  assert.match(html, /data-colab-action="model-download" data-colab-model-id="minimax_h3_10eros_max"[^>]*>下载权重/);
  assert.match(html, /data-colab-action="model-load" data-colab-model-id="minimax_h3_sulphur3"[^>]*>加载显存/);
  assert.match(html, /data-colab-action="model-unload" data-colab-model-id="minimax_h3_image"[^>]*>卸载显存/);
  assert.match(html, /data-colab-action="model-unload-all"/);

  const clickAction = (action, modelId = '') => controller.handleClick({
    preventDefault() {},
    target: {
      closest: sel => sel === '[data-colab-action]'
        ? { dataset: { colabAction: action, colabModelId: modelId }, disabled: false, closest: () => null }
        : null,
    },
  });

  assert.equal(clickAction('model-download', 'minimax_h3_10eros_max'), true);
  await new Promise(r => setImmediate(r));
  const downloadingHtml = controller.render('', '', { managed_connected: true });
  assert.match(downloadingHtml, /desk-colab-models__bar[\s\S]*data-colab-model-progress[\s\S]*data-colab-action="models-refresh"/);
  assert.match(downloadingHtml, /25% · 正在下载 minimax_h3_10eros_max/);
  assert.ok(scheduled.length >= 1, 'download should schedule polling');

  // Simulate load start -> completion transition and confirm explicit feedback + inline notice.
  h3Api.loadModel = async id => {
    h3Calls.push(['load', id]);
    h3CatalogPayload = {
      ...h3CatalogPayload,
      gpu: { ...h3CatalogPayload.gpu, is_downloading: false, is_loading_vram: true, task_progress: 0.4, task_message: `正在装载 ${id}`, active_model_id: id },
    };
    return { ok: true, message: `已开始加载 ${id}` };
  };
  assert.equal(clickAction('model-load', 'minimax_h3_sulphur3'), true);
  await new Promise(r => setImmediate(r));
  h3CatalogPayload = {
    ...h3CatalogPayload,
    loaded_model_ids: ['minimax_h3_image', 'minimax_h3_sulphur3'],
    gpu: { ...h3CatalogPayload.gpu, is_loading_vram: false, task_progress: 1.0, task_message: '就绪', vram_free_gb: 48.5 },
  };
  await controller.refresh(false, { silent: true });
  const loadedHtml = controller.render('', '', { managed_connected: true });
  assert.match(loadedHtml, /is-success"[^>]*data-colab-model-progress[^>]*>.*Sulphur-3 已加载到显存（剩余显存 48\.5 GB）/);
  assert.ok(notifications.some(n => n.tone === 'success' && /Sulphur-3 已加载到显存/.test(n.msg)));

  // Simulate failed VRAM load -> error toast & inline red notice.
  h3CatalogPayload = {
    ...h3CatalogPayload,
    loaded_model_ids: ['minimax_h3_image'],
    model_states: {
      ...h3CatalogPayload.model_states,
      minimax_h3: { downloaded_count: 29, total_count: 29, all_downloaded: true, model_loaded: false },
    },
    gpu: { ...h3CatalogPayload.gpu, is_loading_vram: false, task_progress: 0.25, task_message: '加载 MiniMax-H3 至显存失败: OOM' },
  };
  h3Api.loadModel = async id => {
    h3Calls.push(['load', id]);
    h3CatalogPayload = {
      ...h3CatalogPayload,
      gpu: { ...h3CatalogPayload.gpu, is_loading_vram: true, task_progress: 0.2, task_message: '正在加载 MiniMax-H3', active_model_id: id },
    };
    return { ok: true, message: `已开始加载 ${id}` };
  };
  assert.equal(clickAction('model-load', 'minimax_h3'), true);
  await new Promise(r => setImmediate(r));
  h3CatalogPayload = {
    ...h3CatalogPayload,
    gpu: { ...h3CatalogPayload.gpu, is_loading_vram: false, task_progress: 0.25, task_message: '加载 MiniMax-H3 至显存失败: CUDA OOM' },
  };
  await controller.refresh(false, { silent: true });
  const failedLoadHtml = controller.render('', '', { managed_connected: true });
  assert.match(failedLoadHtml, /is-error"[^>]*data-colab-model-progress[^>]*>.*CUDA OOM/);
  assert.ok(notifications.some(n => n.tone === 'error' && /CUDA OOM/.test(n.msg)));

  assert.equal(clickAction('model-unload', 'minimax_h3_image'), true);
  await new Promise(r => setImmediate(r));
  assert.equal(clickAction('model-unload-all', ''), true);
  await new Promise(r => setImmediate(r));

  assert.ok(h3Calls.some(([op, arg]) => op === 'download' && arg === 'minimax_h3_10eros_max'));
  assert.ok(h3Calls.some(([op, arg]) => op === 'load' && arg === 'minimax_h3_sulphur3'));
  assert.ok(h3Calls.some(([op, arg]) => op === 'unload' && arg === 'minimax_h3_image'));
  assert.ok(h3Calls.some(([op, arg]) => op === 'unload' && arg === ''));
  assert.ok(events.includes('desktop:easycolab-h3-settings-updated'));
  controller.stopPolling();
});

test('H3 canvas controller shows RAM telemetry and emits completion/error feedback on load transition', async () => {
  const modelCtx = { window: {} };
  vm.runInNewContext(readScript('desktop-easycolab-h3-model.js'), modelCtx);
  const model = modelCtx.window.DesktopEasyColabH3Model;

  const reports = [];
  let catalogData = {
    ok: true,
    configured: true,
    connected: true,
    connection_source: 'managed_colab',
    auto_load_model: false,
    loaded_model_ids: [],
    model_states: {
      minimax_h3_image: { downloaded_count: 27, total_count: 27, all_downloaded: true, model_loaded: false, cloud_registered: true },
    },
    gpu: {
      gpu_name: 'RTX PRO 6000',
      vram_free_gb: 94.4,
      vram_total_gb: 95.0,
      ram_free_gb: 173.0,
      ram_total_gb: 177.0,
      is_downloading: false,
      is_loading_vram: false,
      task_message: '',
    },
    colab: { has_accounts: true, state: 'connected', managed_active: true, burn_rate_hourly: 12.0 },
    models: {
      video: [],
      image: [{ id: 'minimax_h3_image', kind: 'image', label: 'MiniMax-H3-Image (33B · 4K)', short_label: 'H3-Image 4K', default_mode: 't2i', modes: [{ id: 't2i', label: '文生图', max_images: 0, max_audios: 0 }], defaults: { width: 2048, height: 2048, num_inference_steps: 6, seed: -1, batch_count: 1 } }],
    },
  };

  const makeEl = () => ({
    hidden: false, disabled: false, textContent: '', innerHTML: '', scrollHeight: 200, style: {}, className: '',
    classList: { toggle() {}, add() {}, remove() {} }, setAttribute() {}, querySelector: () => makeEl(),
  });
  const elsByAttr = {
    '[data-easycolab-h3-status]': makeEl(),
    '[data-easycolab-h3-wake]': makeEl(),
    '[data-easycolab-h3-stop]': makeEl(),
    '[data-easycolab-h3-download]': makeEl(),
    '[data-easycolab-h3-load]': makeEl(),
    '[data-easycolab-h3-run]': makeEl(),
    '[data-easycolab-h3-resend]': makeEl(),
    '[data-easycolab-h3-source-hint]': makeEl(),
    '[data-easycolab-h3-runtime]': makeEl(),
    '[data-easycolab-h3-progress]': makeEl(),
    '[data-easycolab-h3-bar]': makeEl(),
    '[data-easycolab-h3-stage]': makeEl(),
    '[data-easycolab-h3-percent]': makeEl(),
    '[data-easycolab-h3-model]': makeEl(),
    '[data-easycolab-h3-fields]': makeEl(),
    '[data-easycolab-h3-slots]': makeEl(),
    '[data-easycolab-h3-body]': makeEl(),
    '[data-easycolab-h3-header]': makeEl(),
  };

  const node = { id: 'h3-img-1', type: 'easycolab_h3', modelId: 'minimax_h3_image', parameters: {}, status: 'idle', width: 560, height: 480 };
  let clickHandler = null;
  const nodeEl = {
    scrollHeight: 480,
    style: {},
    querySelector: sel => elsByAttr[sel] || makeEl(),
    querySelectorAll: () => [],
    addEventListener(type, fn) { if (type === 'click') clickHandler = fn; },
    removeEventListener() {},
  };

  const listeners = new Map();
  const sandbox = {
    AbortController: class AbortController { constructor() { this.signal = {}; } abort() {} },
    setTimeout: () => 1,
    clearTimeout: () => {},
    window: {
      addEventListener(type, fn) { listeners.set(type, fn); },
      dispatchEvent() {},
      DesktopColabAPI: { wake: async () => ({}), stop: async () => ({}) },
    },
  };
  vm.runInNewContext(readScript('desktop-canvas-easycolab-h3.js'), sandbox);
  const controller = sandbox.window.DesktopCanvasEasyColabH3.create({
    model,
    api: {
      catalog: async () => catalogData,
      loadModel: async id => {
        catalogData = {
          ...catalogData,
          gpu: { ...catalogData.gpu, is_loading_vram: true, task_message: `正在装载 ${id}`, active_model_id: id },
        };
        return { ok: true, message: `已请求加载 ${id}` };
      },
    },
    getCanvas: () => ({ nodes: { [node.id]: node }, edges: [] }),
    getNodeState: id => (id === node.id ? node : null),
    getNodeElement: id => (id === node.id ? nodeEl : null),
    getImageReferences: () => [],
    getTextNodes: () => [],
    getNegativeTextNodes: () => [],
    materializeText: () => '',
    audioAssets: () => [],
    saveState: () => {},
    reportStatus: payload => reports.push(payload),
    applyNodeLayout: () => {},
    updateLinkPath: () => {},
  });

  controller.reconcile();
  const flush = () => new Promise(r => setTimeout(r, 10));
  await flush();
  assert.match(elsByAttr['[data-easycolab-h3-runtime]'].textContent, /显存 94\.4\/95G/);
  assert.match(elsByAttr['[data-easycolab-h3-runtime]'].textContent, /内存 173\.0\/177G/);

  // Click load button -> loading starts -> finishes cleanly -> success reportStatus fired.
  clickHandler({
    target: { closest: sel => sel === '[data-easycolab-h3-load]' ? {} : null },
  });
  await flush();
  catalogData = {
    ...catalogData,
    loaded_model_ids: ['minimax_h3_image'],
    model_states: { minimax_h3_image: { downloaded_count: 27, total_count: 27, all_downloaded: true, model_loaded: true, cloud_registered: true } },
    gpu: { ...catalogData.gpu, is_loading_vram: false, vram_free_gb: 60.0, task_message: '就绪' },
  };
  listeners.get('desktop:easycolab-h3-settings-updated')?.();
  await flush();
  assert.ok(reports.some(r => r.tone === 'success' && /H3-Image 4K 已加载到显存/.test(r.message)));
  controller.disposeAll();
});

test('desktop.html loads Colab styles/scripts in exact dependency order with cache keys and zero !important', () => {
  const html = fs.readFileSync(path.join(frontendDir, 'desktop.html'), 'utf8');
  const colabCssIdx = html.indexOf('styles/desktop-colab-settings.css');
  const graphiteCssIdx = html.indexOf('styles/desktop-graphite.css');
  assert.ok(colabCssIdx > 0 && graphiteCssIdx > colabCssIdx, 'desktop-colab-settings.css must precede desktop-graphite.css');

  const apiIdx = html.indexOf('scripts/desktop-colab-api.js');
  const h3ControllerIdx = html.indexOf('scripts/desktop-canvas-easycolab-h3.js');
  const colabSettingsIdx = html.indexOf('scripts/desktop-colab-settings.js');
  const mainSettingsIdx = html.indexOf('scripts/desktop-settings.js');
  assert.ok(apiIdx > 0 && h3ControllerIdx > apiIdx, 'desktop-colab-api.js must precede desktop-canvas-easycolab-h3.js');
  assert.ok(colabSettingsIdx > 0 && mainSettingsIdx > colabSettingsIdx, 'desktop-colab-settings.js must precede desktop-settings.js');

  for (const asset of [
    'styles/desktop-colab-settings.css',
    'styles/desktop-easycolab-h3.css',
    'scripts/desktop-colab-api.js',
    'scripts/desktop-canvas-easycolab-h3.js',
    'scripts/desktop-colab-settings.js',
    'scripts/desktop-settings.js',
  ]) {
    assert.ok(hasCacheKey(html, asset), `${asset} must carry a ?v= cache key in desktop.html`);
  }

  const colabCss = fs.readFileSync(path.join(stylesDir, 'desktop-colab-settings.css'), 'utf8');
  assert.doesNotMatch(colabCss, /!important/i);
});

test('H3 node copy uses Colab branding without EasyColab and syncHeight updates unconstrained node height', () => {
  const modelCtx = { window: {} };
  vm.runInNewContext(readScript('desktop-easycolab-h3-model.js'), modelCtx);
  const model = modelCtx.window.DesktopEasyColabH3Model;
  assert.equal(model.MENU_ITEMS.length, 1);
  assert.equal(model.MENU_ITEMS[0].title, 'Colab 云端节点');
  for (const item of model.MENU_ITEMS) {
    assert.doesNotMatch(`${item.title} ${item.subtitle}`, /EasyColab/i);
  }

  const node = { id: 'h3-height-1', type: 'easycolab_h3', modelId: 'minimax_h3_10eros_max', parameters: {}, status: 'idle', width: 680, height: 640 };
  const layoutCalls = [];
  const headerMock = { offsetHeight: 68, scrollHeight: 68 };
  const bodyInnerMock = { offsetHeight: 740, scrollHeight: 740 };
  const elMock = {
    style: { height: '640px' },
    get offsetHeight() {
      return this.style.height === 'auto' ? 842 : parseInt(this.style.height, 10) || 640;
    },
    get scrollHeight() {
      return 842;
    },
    querySelector(sel) {
      if (sel === '.desk-easycolab-h3__header') return headerMock;
      if (sel === '.desk-easycolab-h3__body') return bodyInnerMock;
      return {
        hidden: false, disabled: false, textContent: '', innerHTML: '', style: {}, className: '',
        classList: { toggle() {}, add() {}, remove() {} }, setAttribute() {}, querySelector: () => ({ textContent: '' }),
      };
    },
    querySelectorAll: () => [],
    addEventListener() {},
    removeEventListener() {},
  };

  const sandbox = {
    AbortController: class AbortController { constructor() { this.signal = {}; } abort() {} },
    setTimeout: () => 1,
    clearTimeout: () => {},
    window: { addEventListener() {}, DesktopColabAPI: { wake: async () => ({}), stop: async () => ({}) } },
  };
  vm.runInNewContext(readScript('desktop-canvas-easycolab-h3.js'), sandbox);
  const controller = sandbox.window.DesktopCanvasEasyColabH3.create({
    model,
    api: { catalog: async () => ({ ok: true, configured: false, connected: false, models: [] }) },
    getCanvas: () => ({ nodes: { [node.id]: node }, edges: [] }),
    getNodeState: id => (id === node.id ? node : null),
    getNodeElement: id => (id === node.id ? elMock : null),
    getImageReferences: () => [],
    getTextNodes: () => [],
    getNegativeTextNodes: () => [],
    materializeText: () => '',
    audioAssets: () => [],
    syncNode: () => {},
    saveState: () => {},
    reportStatus: () => {},
    setNodePrompt: () => {},
    applyNodeLayout: id => layoutCalls.push(id),
    updateLinkPath: () => {},
  });

  const html = controller.nodeHtml(node);
  assert.match(html, /Colab · 视频生成/);
  assert.match(html, /Google Colab · 10Eros-Max/);
  assert.match(html, /云端模型/);
  assert.match(html, /等待检查 Colab 状态/);
  assert.doesNotMatch(html.replace(/<[^>]+>/g, ' '), /EasyColab/i);

  controller.reconcile();
  assert.equal(node.height, 842);
  assert.equal(elMock.style.height, '842px');
  assert.ok(layoutCalls.includes(node.id));
  controller.disposeAll();
});

test('DesktopColabSettings keeps wake logs pinned to bottom by default, preserves manual scroll-up, and surfaces live wake.message', async () => {
  const rafQueue = [];
  const { sandbox } = createTimerSandbox({
    requestAnimationFrame: fn => {
      rafQueue.push(fn);
      return rafQueue.length;
    },
  });
  vm.runInNewContext(readScript('desktop-colab-settings.js'), sandbox);

  let statusPayload = {
    ok: true,
    sdk: { available: true },
    state: 'sleeping',
    active_email: 'user@example.com',
    accounts: [{ email: 'user@example.com', is_active: true, paid_balance: 100.0, burn_rate_hourly: 0.0, active_assignments: 0, accelerators: [], status_ok: true }],
    total_active_vms: 0,
    total_burn_rate_hourly: 0.0,
    total_paid_balance: 100.0,
    runtime: { active: false, gpu: '', idle_remaining_seconds: null },
    wake: {
      waking: false,
      phase: 'idle',
      message: '',
      error: '',
      logs: Array.from({ length: 18 }, (_, i) => `[22:20:${String(i).padStart(2, '0')}] line ${i + 1}`),
    },
    config: { default_gpu: 'G4', idle_timeout_minutes: 20, persistent_wake: true, race_accounts: false },
  };

  let preMock = null;
  const hostRoot = {
    querySelector(sel) {
      return sel === '[data-colab-logs-box] pre' ? preMock : null;
    },
  };

  let controller;
  const remount = () => {
    controller.captureDomState(hostRoot);
    const html = controller.render('', '', {});
    if (html.includes('data-colab-logs-box')) {
      const lineCount = (statusPayload.wake.logs || []).length;
      preMock = {
        clientHeight: 200,
        scrollHeight: lineCount * 20,
        scrollTop: 0,
        isConnected: true,
      };
    } else {
      preMock = null;
    }
    controller.syncDomState(hostRoot);
    while (rafQueue.length) {
      const fn = rafQueue.shift();
      fn();
    }
    return html;
  };

  controller = sandbox.window.DesktopColabSettings.create({
    api: {
      async status() { return statusPayload; },
      async wake() {
        statusPayload = {
          ...statusPayload,
          state: 'waking',
          wake: {
            waking: true,
            phase: 'allocating',
            message: '第 1 轮第 2/3 次申请 G4...',
            error: '',
            logs: Array.from({ length: 22 }, (_, i) => `[22:21:${String(i).padStart(2, '0')}] line ${i + 1}`),
          },
        };
        return { ok: true };
      },
    },
    renderCard: (title, sections) => `<section>${sections.join('')}</section>`,
    escapeHtml: s => String(s ?? '').replace(/[&<>"']/g, ch => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch])),
    onRender: () => { remount(); },
  });

  await controller.refresh(false);
  const clickAction = action => controller.handleClick({
    preventDefault() {},
    target: {
      closest: sel => sel === '[data-colab-action]'
        ? { dataset: { colabAction: action }, disabled: false, closest: () => null }
        : null,
    },
  });

  // 1. Opening logs via wake jumps directly to bottom AND displays live wake.message.
  assert.equal(clickAction('wake'), true);
  await new Promise(r => setImmediate(r));
  const wakeHtml = controller.render('', '', {});
  assert.match(wakeHtml, /第 1 轮第 2\/3 次申请 G4/);
  assert.ok(preMock, 'logs <pre> should render when waking');
  assert.equal(preMock.scrollTop, 22 * 20 - 200);

  // 2. Appending new log lines on subsequent poll stays pinned to bottom.
  statusPayload = {
    ...statusPayload,
    wake: {
      ...statusPayload.wake,
      message: '第 2 轮第 1/3 次申请 G4...',
      logs: Array.from({ length: 30 }, (_, i) => `[22:22:${String(i).padStart(2, '0')}] line ${i + 1}`),
    },
  };
  await controller.refresh(false, { silent: true });
  assert.equal(preMock.scrollTop, 30 * 20 - 200);

  // 3. Manual scroll-up (>16px from bottom) preserves reading offset across re-renders.
  preMock.scrollTop = 95;
  statusPayload = {
    ...statusPayload,
    wake: {
      ...statusPayload.wake,
      logs: Array.from({ length: 34 }, (_, i) => `[22:23:${String(i).padStart(2, '0')}] line ${i + 1}`),
    },
  };
  await controller.refresh(false, { silent: true });
  assert.equal(preMock.scrollTop, 95);

  // 4. Scrolling back near bottom (<=16px) resumes following bottom on next update.
  preMock.scrollTop = (34 * 20 - 200) - 10;
  statusPayload = {
    ...statusPayload,
    wake: {
      ...statusPayload.wake,
      logs: Array.from({ length: 38 }, (_, i) => `[22:24:${String(i).padStart(2, '0')}] line ${i + 1}`),
    },
  };
  await controller.refresh(false, { silent: true });
  assert.equal(preMock.scrollTop, 38 * 20 - 200);

  // 5. Scroll up again, close logs, then reopen via toggle-logs -> resets back to bottom.
  preMock.scrollTop = 40;
  assert.equal(clickAction('toggle-logs'), true);
  assert.equal(preMock, null);
  assert.equal(clickAction('toggle-logs'), true);
  assert.equal(preMock.scrollTop, 38 * 20 - 200);

  controller.stopPolling();
});

test('DesktopColabSettings opens log box and streams model download speed at 1500ms polling', async () => {
  const rafQueue = [];
  const scheduled = [];
  const { sandbox } = createTimerSandbox({
    setTimeout: (fn, ms) => {
      const handle = { fn, ms };
      scheduled.push(handle);
      return handle;
    },
    requestAnimationFrame: fn => {
      rafQueue.push(fn);
      return rafQueue.length;
    },
  });
  vm.runInNewContext(readScript('desktop-colab-settings.js'), sandbox);

  let statusPayload = {
    ok: true,
    sdk: { available: true },
    state: 'connected',
    active_email: 'user@example.com',
    accounts: [{ email: 'user@example.com', is_active: true, paid_balance: 100.0, burn_rate_hourly: 1.0, active_assignments: 1, accelerators: ['G4'], status_ok: true }],
    total_active_vms: 1,
    total_burn_rate_hourly: 1.0,
    total_paid_balance: 100.0,
    runtime: { active: true, gpu: 'G4', idle_remaining_seconds: 1200 },
    wake: { waking: false, phase: 'ready', message: 'Colab G4 已就绪', error: '', logs: ['[22:06:16] Colab G4 与推理隧道已就绪'] },
  };
  let h3CatalogPayload = {
    ok: true,
    configured: true,
    connected: true,
    loaded_model_ids: [],
    colab: { logs: ['[22:06:16] Colab G4 与推理隧道已就绪'] },
    models: {
      video: [{ id: 'minimax_h3_sulphur3', kind: 'video', short_label: 'Sulphur-3', repo_id: 'SulphurAI/Sulphur-3', summary: '视频' }],
      image: [],
    },
    model_states: { minimax_h3_sulphur3: { downloaded_count: 2, total_count: 6, all_downloaded: false, model_loaded: false } },
    gpu: { vram_free_gb: 94.4, vram_total_gb: 95.0, ram_free_gb: 173.3, ram_total_gb: 177.0, is_downloading: false, is_loading_vram: false, task_progress: 0, task_message: '就绪' },
  };

  let preMock = null;
  let lastHtml = '';
  const panelMock = {
    querySelector: sel => (sel === '[data-colab-logs-box] pre' ? preMock : null),
  };

  const controller = sandbox.window.DesktopColabSettings.create({
    api: { async status() { return statusPayload; } },
    h3Api: {
      async catalog() { return h3CatalogPayload; },
      async downloadModel(id) {
        h3CatalogPayload = {
          ...h3CatalogPayload,
          colab: {
            logs: [
              '[22:06:16] Colab G4 与推理隧道已就绪',
              '[22:10:01] [模型下载] 开始下载 Sulphur-3 权重（当前 2/6）...',
              '[22:10:03] [模型下载] 36% · [3/5] 正在下载 qwen3vl_32b_heretic_minimax_h3_nvfp4.safetensors (5.26/14.61 GB · 36% · 512.3 MB/s · 剩余 18s)',
            ],
          },
          gpu: {
            ...h3CatalogPayload.gpu,
            is_downloading: true,
            active_model_id: id,
            task_progress: 0.36,
            task_message: '[3/5] 正在下载 qwen3vl_32b_heretic_minimax_h3_nvfp4.safetensors (5.26/14.61 GB · 36% · 512.3 MB/s · 剩余 18s)',
            download_speed_text: '512.3 MB/s',
          },
        };
        return { ok: true, model_id: id, is_downloading: true };
      },
    },
    renderCard: (t, s) => `<div>${t}${s.join('')}</div>`,
    escapeHtml: s => String(s ?? ''),
    onRender: () => {
      controller.captureDomState(panelMock);
      lastHtml = controller.render('', '', { managed_connected: true });
      if (lastHtml.includes('data-colab-logs-box')) {
        const lines = (h3CatalogPayload.colab?.logs || []).length;
        if (!preMock) preMock = { scrollTop: 0, clientHeight: 160, scrollHeight: lines * 22, isConnected: true };
        else preMock.scrollHeight = lines * 22;
      } else {
        preMock = null;
      }
      controller.syncDomState(panelMock);
    },
  });

  await controller.refresh(false);
  assert.equal(preMock, null);

  assert.equal(controller.handleClick({
    preventDefault() {},
    target: {
      closest: sel => sel === '[data-colab-action]'
        ? { dataset: { colabAction: 'model-download', colabModelId: 'minimax_h3_sulphur3' }, disabled: false, closest: () => panelMock }
        : null,
    },
  }), true);
  await new Promise(r => setImmediate(r));

  assert.ok(preMock, 'clicking model-download opens log box automatically');
  assert.match(lastHtml, /\[模型下载\] 36% · \[3\/5\] 正在下载 qwen3vl_32b_heretic_minimax_h3_nvfp4\.safetensors \(5\.26\/14\.61 GB · 36% · 512\.3 MB\/s · 剩余 18s\)/);
  assert.match(lastHtml, /data-colab-model-progress[^>]*>[\s\S]*512\.3 MB\/s/);
  assert.equal(scheduled.at(-1)?.ms, 1500);
  controller.stopPolling();
});

test('Colab settings card keeps concise single-line labels, brief hint, and explanatory tooltips', async () => {
  const { sandbox } = createTimerSandbox();
  vm.runInNewContext(readScript('desktop-colab-settings.js'), sandbox);
  const controller = sandbox.window.DesktopColabSettings.create({
    api: { async status() { return { ok: true, sdk: { available: true }, state: 'sleeping', accounts: [], runtime: {}, wake: {} }; } },
    renderCard: (t, s) => `<section><h3>${t}</h3>${s.join('')}</section>`,
    escapeHtml: s => String(s ?? ''),
    onRender: () => {},
  });
  await controller.refresh(false);
  const cardHtml = controller.render('<div data-colab-pref></div>', '<div data-manual></div>', {});
  const hintMatch = cardHtml.match(/<p class="desk-settings-form__hint">([\s\S]*?)<\/p>/);
  assert.ok(hintMatch, 'Colab settings card must render top hint');
  const hintText = hintMatch[1].replace(/<[^>]+>/g, '').trim();
  assert.doesNotMatch(hintText, /EasyColab\s*桌面端/);
  assert.ok(hintText.length > 0 && hintText.length <= 32, `expected concise hint <= 32 chars, got ${hintText.length}: ${hintText}`);
  controller.stopPolling();

  const settingsSrc = readScript('desktop-settings.js');
  const renderInputMatch = settingsSrc.match(/function renderInput\([\s\S]+?\n  \}\n/);
  const renderCheckboxMatch = settingsSrc.match(/function renderCheckbox\([\s\S]+?\n  \}\n/);
  assert.ok(renderInputMatch && renderCheckboxMatch, 'renderInput and renderCheckbox helpers must exist');
  const helperCtx = vm.createContext({
    escapeHtml: s => String(s ?? '').replace(/[&<>"']/g, ch => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch])),
  });
  vm.runInContext(`${renderInputMatch[0]}\n${renderCheckboxMatch[0]}\nthis.renderInput = renderInput;\nthis.renderCheckbox = renderCheckbox;`, helperCtx);
  assert.match(helperCtx.renderInput('闲置释放 (分)', 'colab.idle_timeout_minutes', 20, { type: 'number', title: '闲置提示' }), /<label title="闲置提示">/);
  assert.match(helperCtx.renderInput('默认', 'x', ''), /<label>\s*<span>默认<\/span>/);
  assert.match(helperCtx.renderCheckbox('多账号抢卡', 'colab.race_accounts', false, { title: '竞速提示' }), /<label title="竞速提示">/);

  const colabBlock = settingsSrc.match(/const colabPrefHtml = `[\s\S]*?const easycolabReady =/);
  assert.ok(colabBlock, 'third-party-colab block must exist');
  for (const [label, field] of [
    ['闲置释放 (分)', 'colab.idle_timeout_minutes'],
    ['自动循环抢卡', 'colab.persistent_wake'],
    ['多账号抢卡', 'colab.race_accounts'],
    ['云端服务目录', 'colab.server_bundle_dir'],
  ]) {
    assert.ok(label.length <= 8, `label ${label} must fit cleanly on one line`);
    assert.ok(colabBlock[0].includes(`'${label}', '${field}'`), `missing concise label ${label} for ${field}`);
    assert.match(colabBlock[0], new RegExp(`${field.replace('.', '\\.')}[\\s\\S]{0,160}title:\\s*'[^']+'`));
  }
  assert.doesNotMatch(colabBlock[0], /render(?:Input|Checkbox)\('(?:闲置自动释放|算力紧张时自动循环抢卡|多账号并发竞速抢卡|自定义云端服务端目录)/);
});

test('Colab settings model list includes upscale_models and shows hot-sync hint when unregistered', async () => {
  const { sandbox } = createTimerSandbox();
  vm.runInNewContext(readScript('desktop-colab-settings.js'), sandbox);

  const downloadCalls = [];
  let statusPayload = {
    ok: true,
    sdk: { available: true },
    state: 'connected',
    active_email: 'user@example.com',
    accounts: [{ email: 'user@example.com', is_active: true, paid_balance: 50, burn_rate_hourly: 1, active_assignments: 1, accelerators: ['G4'], status_ok: true }],
    total_active_vms: 1,
    runtime: { active: true, gpu: 'G4' },
    wake: { waking: false, phase: 'ready', message: '就绪', logs: [] },
  };
  let catalogPayload = {
    ok: true,
    configured: true,
    connected: true,
    loaded_model_ids: [],
    colab: { logs: [] },
    models: {
      video: [{ id: 'minimax_h3_10eros_max', kind: 'video', short_label: '10Eros-Max', repo_id: 'TenStrip/10Eros-Max', summary: '视频生成' }],
      image: [],
    },
    upscale_models: {
      image: [
        {
          id: 'kandinsky_image_sr',
          kind: 'image',
          role: 'upscale',
          short_label: 'Kandinsky ImageSR 2.0',
          repo_id: 'PedroMarinhoDev/Kandinsky-SR-ComfyUI',
          summary: '1 步扩散图像超分',
        },
      ],
      video: [
        {
          id: 'kandinsky_video_sr',
          kind: 'video',
          role: 'upscale',
          short_label: 'Kandinsky VSR 2.0',
          repo_id: 'PedroMarinhoDev/Kandinsky-SR-ComfyUI',
          summary: '2 步视频超分',
        },
        {
          id: 'recavsr_upscaler',
          kind: 'video',
          role: 'upscale',
          short_label: 'ReCaVSR 4K',
          repo_id: 'kopper/ReCaVSR',
          summary: 'Wan2.2-5B 超分',
        },
      ],
    },
    model_states: {
      minimax_h3_10eros_max: { downloaded_count: 4, total_count: 4, all_downloaded: true, model_loaded: false, cloud_registered: true },
      kandinsky_image_sr: { downloaded_count: 0, total_count: 3, all_downloaded: false, model_loaded: false, cloud_registered: true },
      kandinsky_video_sr: { downloaded_count: 0, total_count: 0, all_downloaded: false, model_loaded: false, cloud_registered: false },
      recavsr_upscaler: { downloaded_count: 4, total_count: 4, all_downloaded: true, model_loaded: false, cloud_registered: true },
    },
    gpu: { vram_free_gb: 80.0, vram_total_gb: 96.0, is_downloading: false, is_loading_vram: false, task_progress: 0, task_message: '就绪' },
  };

  let html = '';
  const controller = sandbox.window.DesktopColabSettings.create({
    api: { async status() { return statusPayload; } },
    h3Api: {
      async catalog() { return catalogPayload; },
      async downloadModel(id) {
        downloadCalls.push(id);
        catalogPayload = {
          ...catalogPayload,
          gpu: { ...catalogPayload.gpu, is_downloading: true, active_model_id: id, task_progress: 0.25, task_message: '正在下载 Kandinsky ImageSR 2.0' },
        };
        return { ok: true, model_id: id, is_downloading: true };
      },
    },
    renderCard: (t, s) => `<section>${t}${s.join('')}</section>`,
    escapeHtml: s => String(s ?? ''),
    onRender: () => {
      html = controller.render('', '', { managed_connected: true });
    },
  });

  await controller.refresh(false);
  assert.match(html, /data-colab-model-row="kandinsky_image_sr"/);
  assert.match(html, /data-colab-model-row="kandinsky_video_sr"/);
  assert.match(html, /data-colab-model-row="recavsr_upscaler"/);
  assert.match(html, /<span class="desk-colab-model-row__kind">图像超分<\/span>/);
  assert.match(html, /<span class="desk-colab-model-row__kind">视频超分<\/span>/);
  assert.match(html, /待注册下载/);
  assert.match(html, /请先点击上方「无损探测恢复」热更新云端扩展/);
  assert.match(html, /data-colab-action="model-download" data-colab-model-id="kandinsky_image_sr"/);
  assert.match(html, /data-colab-action="model-load" data-colab-model-id="recavsr_upscaler"/);

  assert.equal(controller.handleClick({
    preventDefault() {},
    target: {
      closest: sel => sel === '[data-colab-action]'
        ? { dataset: { colabAction: 'model-download', colabModelId: 'kandinsky_image_sr' }, disabled: false, closest: () => null }
        : null,
    },
  }), true);
  await new Promise(r => setImmediate(r));
  assert.deepEqual(downloadCalls, ['kandinsky_image_sr']);
  assert.match(html, /25% · 正在下载 Kandinsky ImageSR 2\.0/);
  assert.match(html, /data-colab-action="model-download" data-colab-model-id="kandinsky_image_sr" disabled>下载中…/);

  // Complete download polling cycle -> modelLabelById resolves Kandinsky ImageSR 2.0 in completion notice.
  catalogPayload = {
    ...catalogPayload,
    model_states: {
      ...catalogPayload.model_states,
      kandinsky_image_sr: { downloaded_count: 3, total_count: 3, all_downloaded: true, model_loaded: false, cloud_registered: true },
    },
    gpu: { ...catalogPayload.gpu, is_downloading: false, active_model_id: 'kandinsky_image_sr', task_progress: 0, task_message: '就绪' },
  };
  await controller.refresh(false);
  assert.match(html, /Kandinsky ImageSR 2\.0 权重已下载完成（3\/3），可点击「加载显存」/);
  controller.stopPolling();
});
