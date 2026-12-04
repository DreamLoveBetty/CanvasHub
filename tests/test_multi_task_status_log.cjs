const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const root = path.resolve(__dirname, '..');
const readScript = name => fs.readFileSync(path.join(root, 'frontend/scripts', name + '.js'), 'utf8');
const flush = async () => { for (let i = 0; i < 20; i += 1) await Promise.resolve(); };
const deferred = () => {
  let resolve, reject;
  const promise = new Promise((r, j) => { resolve = r; reject = j; });
  return { promise, resolve, reject };
};

function makeHarness({ getGenerationEvents, nodes = {} } = {}) {
  const elements = new Map();
  const timers = new Map();
  const selectedCanvasNodes = [];
  const documentListeners = new Map();
  let timerSeq = 0;

  function makeClassList(initial = []) {
    const set = new Set(initial);
    return {
      add: (...names) => names.forEach(n => set.add(n)),
      remove: (...names) => names.forEach(n => set.delete(n)),
      toggle(name, force) {
        if (force === undefined) {
          if (set.has(name)) set.delete(name);
          else set.add(name);
        } else if (force) set.add(name);
        else set.delete(name);
      },
      contains: name => set.has(name),
      toArray: () => [...set]
    };
  }

  function makeElement(id = '', extra = {}) {
    return {
      id,
      textContent: '',
      innerHTML: '',
      hidden: [
        'deskStatusTip',
        'deskStatusTipCount',
        'deskStatusTipTasks',
        'deskStatusTipTasksFoot',
        'deskStatusTipClearDone',
        'deskStatusTipLocateBtn',
        'deskStatusTipReauthBtn'
      ].includes(id),
      dataset: {},
      style: { setProperty(k, v) { this[k] = v; } },
      listeners: {},
      classList: makeClassList(),
      attributes: {},
      children: [],
      setAttribute(k, v) { this.attributes[k] = String(v); },
      replaceChildren(...nodes) {
        this.children = nodes;
        this.textContent = nodes.map(node => (typeof node === 'string' ? node : node?.textContent || '')).join('');
      },
      focus() {},
      contains(target) { return target === this || (Array.isArray(this.children) && this.children.includes(target)); },
      getBoundingClientRect: () => (
        id === 'deskStatusBarStatus'
          ? { left: 10, right: 1398, top: 860, bottom: 896, width: 1388, height: 36 }
          : id === 'deskHistoryPanel'
            ? { left: 1216, right: 1440, top: 36, bottom: 800, width: 224, height: 764 }
            : { width: 320, top: 820, left: 100, right: 1200, height: 400 }
      ),
      closest(selector) {
        if (selector === '.desk-status-tip__summary') return { classList: makeClassList() };
        return null;
      },
      querySelector: () => null,
      querySelectorAll: () => [],
      addEventListener(name, cb) {
        this.listeners[name] = this.listeners[name] || [];
        this.listeners[name].push(cb);
      },
      ...extra
    };
  }

  const filterButtons = ['all', 'active', 'failed'].map(key => {
    const btn = makeElement('', { dataset: { statusFilter: key } });
    btn.classList = makeClassList(key === 'all' ? ['is-active'] : []);
    btn.closest = sel => (sel === '[data-status-filter]' ? btn : null);
    return btn;
  });

  const ids = [
    'deskOutputTitle', 'deskOutputStatus', 'deskInputOutputStatus', 'deskStatusMessage',
    'deskStatusBarStatus', 'deskHistoryPanel', 'deskStatusTip', 'deskStatusTipTitle',
    'deskStatusTipCount', 'deskStatusTipSubtitle', 'deskStatusTipTasks', 'deskStatusTipFilters',
    'deskStatusTipClearDone', 'deskStatusTipTaskList', 'deskStatusTipTasksFoot', 'deskStatusTipDisplay',
    'deskStatusTipMeta', 'deskStatusTipRaw', 'deskStatusTipLocateBtn', 'deskStatusTipReauthBtn',
    'deskStatusTipCopy', 'deskStatusTipClose', 'deskServiceStatus', 'deskSidecarStatus',
    'deskFallbackStatus', 'deskArchiveStatus', 'deskTelegramStatus', 'deskProgressPercent',
    'deskProgressBar', 'deskInputProgressPercent', 'deskInputProgressBar', 'deskInputProgressStage',
    'deskInputProgressTimer', 'deskProgressFloat', 'deskResultGrid', 'deskSendOriginalBtn',
    'deskOutputPills', 'deskStopBtn'
  ];
  for (const id of ids) elements.set(id, makeElement(id));

  elements.get('deskStatusTipFilters').children = filterButtons;
  elements.get('deskStatusTipFilters').querySelectorAll = sel => (sel === '[data-status-filter]' ? filterButtons : []);
  elements.get('deskStatusTipTaskList').contains = function (target) { return target && target._owner === 'taskList'; };
  elements.get('deskStatusTip').contains = function (target) {
    if (!target) return false;
    if (target === this || filterButtons.includes(target)) return true;
    return target._owner === 'taskList';
  };

  const context = vm.createContext({
    console,
    AbortController,
    URL,
    URLSearchParams,
    ResizeObserver: undefined,
    MutationObserver: undefined,
    CSS: { escape: String },
    innerWidth: 1440,
    innerHeight: 900,
    location: { port: '18463', protocol: 'http:' },
    setTimeout(fn, ms) { const id = ++timerSeq; timers.set(id, { fn, ms }); return id; },
    clearTimeout(id) { timers.delete(id); },
    setInterval: () => ++timerSeq,
    clearInterval() {},
    requestAnimationFrame(fn) { const id = ++timerSeq; timers.set(id, { fn, ms: -1 }); return id; },
    cancelAnimationFrame(id) { timers.delete(id); },
    addEventListener() {},
    removeEventListener() {},
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    navigator: { clipboard: { writeText: async () => {} } },
    document: {
      getElementById: id => elements.get(id) || null,
      querySelector: () => null,
      querySelectorAll: () => [],
      addEventListener(name, cb) {
        const list = documentListeners.get(name) || [];
        list.push(cb);
        documentListeners.set(name, list);
      }
    }
  });
  context.window = context;

  for (const name of ['desktop-tasks', 'desktop-task-output-adapter', 'desktop-state', 'desktop-task-status-store', 'desktop-results']) {
    vm.runInContext(readScript(name), context);
  }

  Object.assign(context.DesktopState.state.canvas.nodes, {
    input: { id: 'input', type: 'input' },
    comfy1: { id: 'comfy1', type: 'comfy', title: 'Comfy 工作流 A' },
    n_a: { id: 'n_a', type: 'input' },
    n_b: { id: 'n_b', type: 'comfy' },
    music1: { id: 'music1', type: 'music_generate' },
    ...nodes
  });

  const taskRegistry = context.DesktopTasks.createRegistry({
    reportStatus: entry => context.DesktopResults.reportTaskStatus(entry)
  });
  context.DesktopCanvas = {
    getTaskRegistry: () => taskRegistry,
    selectNode: id => { selectedCanvasNodes.push(id); },
    refreshTaskNode() {},
    updateTaskProgress() {}
  };
  context.DesktopApi = {
    tasks: {
      generation: { cancel: async () => ({ status: 'canceled' }) },
      batch: { cancel: async () => ({}) }
    },
    getChatgptPoolStatus: async () => ({ enabled: false }),
    getGenerationEvents: getGenerationEvents || (async () => ({ events: [] }))
  };
  context.DesktopHistory = { loadHistory: async () => {} };
  context.DesktopResults.init();

  function clickElement(el, targetOverride = null) {
    const event = {
      target: targetOverride || el,
      stopPropagation() {},
      preventDefault() {}
    };
    for (const cb of el.listeners.click || []) cb(event);
  }

  function clickTaskRow(taskKey) {
    const html = elements.get('deskStatusTipTaskList').innerHTML;
    assert.ok(html.includes(`data-task-key="${taskKey}"`), `expected task row ${taskKey} in list:\n${html}`);
    const row = makeElement('', { dataset: { taskKey }, _owner: 'taskList' });
    row.closest = sel => (sel === '[data-task-key]' ? row : null);
    clickElement(elements.get('deskStatusTipTaskList'), row);
  }

  return {
    context,
    elements,
    taskRegistry,
    selectedCanvasNodes,
    clickMessage: () => clickElement(elements.get('deskStatusMessage')),
    clickFilter: key => {
      const btn = filterButtons.find(b => b.dataset.statusFilter === key);
      assert.ok(btn, `missing filter ${key}`);
      clickElement(elements.get('deskStatusTipFilters'), btn);
    },
    clickTaskRow,
    clickClearDone: () => clickElement(elements.get('deskStatusTipClearDone')),
    clickLocate: () => clickElement(elements.get('deskStatusTipLocateBtn')),
    flushFrames: () => {
      for (const [id, entry] of [...timers]) {
        if (entry.ms === -1) {
          timers.delete(id);
          entry.fn();
        }
      }
    },
    message: () => elements.get('deskStatusMessage').textContent,
    tone: () => elements.get('deskStatusMessage').dataset.tone,
    tip: () => elements.get('deskStatusTip'),
    tipTitle: () => elements.get('deskStatusTipTitle').textContent,
    tipSubtitle: () => elements.get('deskStatusTipSubtitle').textContent,
    tipRaw: () => elements.get('deskStatusTipRaw').textContent,
    tipListHtml: () => elements.get('deskStatusTipTaskList').innerHTML
  };
}

test('single task preserves legacy bottom bar text and hides concurrent task switcher', () => {
  const h = makeHarness();
  h.context.DesktopResults.applyTask({
    task_id: 'single_1',
    type: 'gpt',
    status: 'processing',
    progress: 40,
    progress_text: '生成中 1/4...'
  }, 'input');

  assert.equal(h.message(), '生成中 1/4...');
  h.clickMessage();
  assert.equal(h.tip().hidden, false);
  assert.equal(h.tip().dataset.multi, 'false');
  assert.equal(h.elements.get('deskStatusTipTasks').hidden, true);
});

test('ComfyUI routine polls cannot overwrite a concurrent Gemini Web failure', () => {
  const h = makeHarness();
  h.context.DesktopResults.applyTask({
    task_id: 'comfy_1',
    type: 'comfy',
    status: 'processing',
    progress: 15,
    progress_text: 'ComfyUI 正在执行节点 27...',
    params: { workflow: 'Krea2.json' }
  }, 'comfy1');

  h.context.DesktopResults.applyTask({
    task_id: 'edit_web_1',
    type: 'google-edit',
    status: 'failed',
    error: 'Gemini Web 上游拒绝请求或触发频率限制（错误码 1155）',
    raw_error: 'APIError 1155',
    error_code: 'web_upstream_rejected',
    progress_text: 'Gemini Web 上游拒绝请求（1155）',
    params: { google_provider_route: 'google_web' }
  }, 'input');

  assert.equal(h.tone(), 'error');
  assert.match(h.message(), /^运行 1 · 失败 1｜/);
  assert.match(h.message(), /1155/);

  // ComfyUI keeps polling every 2s: failure must remain visible!
  h.context.DesktopResults.applyTask({
    task_id: 'comfy_1',
    type: 'comfy',
    status: 'processing',
    progress: 22,
    progress_text: 'ComfyUI 正在执行节点 27...',
    params: { workflow: 'Krea2.json' }
  }, 'comfy1');
  h.context.DesktopResults.applyTask({
    task_id: 'comfy_1',
    type: 'comfy',
    status: 'processing',
    progress: 35,
    progress_text: 'ComfyUI 正在执行节点 27...',
    params: { workflow: 'Krea2.json' }
  }, 'comfy1');

  assert.equal(h.tone(), 'error');
  assert.match(h.message(), /^运行 1 · 失败 1｜/);
  assert.match(h.message(), /1155/);

  h.clickMessage();
  assert.equal(h.tip().dataset.multi, 'true');
  assert.equal(h.elements.get('deskStatusTipTasks').hidden, false);
  assert.equal(h.tipSubtitle(), '#edit_web_1');
  assert.match(h.tipRaw(), /APIError 1155/);
  assert.ok(h.tipListHtml().includes('data-task-key="task:comfy_1"'));
  assert.ok(h.tipListHtml().includes('data-task-key="task:edit_web_1"'));
});

test('two concurrent running tasks aggregate count and do not ping-pong focus on poll updates', () => {
  const h = makeHarness();
  h.context.DesktopResults.applyTask({
    task_id: 't_a',
    type: 'gpt',
    status: 'processing',
    progress: 10,
    progress_text: '任务 A 生成中...'
  }, 'n_a');
  h.context.DesktopResults.applyTask({
    task_id: 't_b',
    type: 'comfy',
    status: 'processing',
    progress: 20,
    progress_text: '任务 B 节点 5...'
  }, 'n_b');

  assert.match(h.message(), /^运行 2｜任务 B 节点 5/);
  // Subsequent routine poll from task A updates counts without stealing focus from B.
  h.context.DesktopResults.applyTask({
    task_id: 't_a',
    type: 'gpt',
    status: 'processing',
    progress: 35,
    progress_text: '任务 A 生成中 35%...'
  }, 'n_a');
  assert.match(h.message(), /^运行 2｜任务 B 节点 5/);

  // Routine poll from task B updates its own focused line cleanly.
  h.context.DesktopResults.applyTask({
    task_id: 't_b',
    type: 'comfy',
    status: 'processing',
    progress: 50,
    progress_text: '任务 B 节点 27...'
  }, 'n_b');
  assert.match(h.message(), /^运行 2｜任务 B 节点 27/);
});

test('filter, pin-on-click, locate-node, clear-terminal, and canvas node selection all work cleanly', () => {
  const h = makeHarness();
  h.context.DesktopResults.applyTask({
    task_id: 'comfy_1',
    type: 'comfy',
    status: 'processing',
    progress: 33,
    progress_text: 'ComfyUI 采样中 33%'
  }, 'comfy1');
  h.context.DesktopResults.applyTask({
    task_id: 'edit_1',
    type: 'google-edit',
    status: 'failed',
    error: 'Failed 1155',
    progress_text: 'Gemini Web 失败',
    params: { google_provider_route: 'google_web' }
  }, 'input');

  h.clickMessage();
  // Filter to active only
  h.clickFilter('active');
  assert.ok(h.tipListHtml().includes('task:comfy_1'));
  assert.ok(!h.tipListHtml().includes('task:edit_1'));

  // Filter to failed only
  h.clickFilter('failed');
  assert.ok(h.tipListHtml().includes('task:edit_1'));
  assert.ok(!h.tipListHtml().includes('task:comfy_1'));

  // Back to all and pin ComfyUI
  h.clickFilter('all');
  h.clickTaskRow('task:comfy_1');
  assert.equal(h.tipSubtitle(), '#comfy_1');
  assert.equal(h.elements.get('deskStatusTipLocateBtn').hidden, false);

  // While pinned in open popover, even a new failure on another task updates list without stealing detail!
  h.context.DesktopResults.applyTask({
    task_id: 'gpt_new_fail',
    type: 'gpt',
    status: 'failed',
    error: 'Third task failed',
    progress_text: 'GPT 任务 3 失败'
  }, 'n_a');
  assert.equal(h.tipSubtitle(), '#comfy_1');
  assert.ok(h.tipListHtml().includes('task:gpt_new_fail'));

  // Locate node closes popover and selects canvas node
  h.clickLocate();
  assert.equal(h.tip().hidden, true);
  assert.deepEqual(h.selectedCanvasNodes, ['comfy1']);

  // Clear terminal removes failed tasks while retaining active ComfyUI task
  h.clickMessage();
  h.clickClearDone();
  assert.equal(h.elements.get('deskStatusTipTasks').hidden, true);
  assert.equal(h.tipSubtitle(), '#comfy_1');
  assert.equal(h.message(), 'ComfyUI 采样中 33%');

  // Selecting another output node switches focus via taskRegistry.showStatus('n_a')
  h.taskRegistry.showStatus('n_a');
  assert.equal(h.tipSubtitle(), '#gpt_new_fail');
  assert.match(h.message(), /Third task failed/);

  // Extended domain registered on taskRegistry propagates explicitFocus on showStatus
  h.taskRegistry.register('music', {
    client: () => ({}),
    showStatus: id => {
      if (id === 'music1') {
        h.taskRegistry.report('music', {
          message: '音乐生成 · 运行中',
          tone: 'busy',
          task: {
            task_id: 'music_job_1',
            node_id: 'music1',
            status: 'running',
            progress_text: '音乐生成 · 声学合成'
          }
        });
      }
    }
  });
  h.taskRegistry.showStatus('music1');
  assert.equal(h.tipSubtitle(), '#music_job_1');
});

test('async generation-events loading appends timeline only to matching focused task', async () => {
  const gates = { run_a: deferred(), run_b: deferred() };
  const h = makeHarness({
    getGenerationEvents: runId => gates[runId].promise
  });

  h.context.DesktopResults.applyTask({
    task_id: 'task_a',
    type: 'google-edit',
    status: 'failed',
    error: 'Error A',
    raw_error: 'Raw A',
    last_run_id: 'run_a',
    progress_text: 'Task A failed'
  }, 'input');
  h.context.DesktopResults.applyTask({
    task_id: 'task_b',
    type: 'gpt',
    status: 'failed',
    error: 'Error B',
    raw_error: 'Raw B',
    last_run_id: 'run_b',
    progress_text: 'Task B failed'
  }, 'n_a');

  // Open tip (shows task_b) and trigger fetch for run_b, then switch immediately to task_a (triggers run_a)
  h.clickMessage();
  assert.equal(h.tipSubtitle(), '#task_b');
  h.clickTaskRow('task:task_a');
  assert.equal(h.tipSubtitle(), '#task_a');

  // Resolve stale run_b first -> must NOT pollute task_a's raw box!
  gates.run_b.resolve({
    events: [{ created_at: 1796305370, stage: 'calling_api', message: 'STALE_B_EVENT' }]
  });
  await flush();
  assert.equal(h.tipSubtitle(), '#task_a');
  assert.doesNotMatch(h.tipRaw(), /STALE_B_EVENT/);

  // Resolve run_a -> MUST append task_a's timeline!
  gates.run_a.resolve({
    events: [{ created_at: 1796305393, stage: 'failed', message: 'EVENT_FOR_A' }]
  });
  await flush();
  assert.match(h.tipRaw(), /Raw A/);
  assert.match(h.tipRaw(), /EVENT_FOR_A/);
});

test('desktop.html loads desktop-task-status-store before desktop-results and contains concurrent DOM hooks', () => {
  const html = fs.readFileSync(path.join(root, 'frontend/desktop.html'), 'utf8');
  assert.ok(html.indexOf('scripts/desktop-task-status-store.js') > html.indexOf('scripts/desktop-file-results.js'));
  assert.ok(html.indexOf('scripts/desktop-task-status-store.js') < html.indexOf('scripts/desktop-results.js'));
  for (const id of ['deskStatusTipCount', 'deskStatusTipTasks', 'deskStatusTipFilters', 'deskStatusTipTasksFoot', 'deskStatusTipClearDone', 'deskStatusTipTaskList', 'deskStatusTipLocateBtn']) {
    assert.ok(html.includes(`id="${id}"`), `missing #${id} in desktop.html`);
  }
});

test('multi-task popover uses 660px split layout, compact narrow fallback, count pill, progress bar, and arrow-key navigation', () => {
  const h = makeHarness();
  const focusedSelectors = [];
  const taskList = h.elements.get('deskStatusTipTaskList');
  taskList.querySelector = sel => ({ focus() { focusedSelectors.push(sel); } });

  h.context.DesktopResults.applyTask({
    task_id: 'comfy_split_1',
    type: 'comfy',
    status: 'processing',
    progress: 64,
    progress_text: 'ComfyUI 采样中 64%'
  }, 'comfy1');
  h.clickMessage();
  assert.equal(h.elements.get('deskStatusTipCount').hidden, true);
  assert.equal(h.tip().dataset.multi, 'false');
  assert.equal(h.tip().style.width, '280px');

  h.context.DesktopResults.applyTask({
    task_id: 'web_split_2',
    type: 'google-edit',
    status: 'failed',
    error: 'Upstream 1155',
    progress_text: 'Gemini Web 失败',
    params: { google_provider_route: 'google_web' }
  }, 'input');
  h.flushFrames();

  assert.equal(h.tip().dataset.multi, 'true');
  assert.equal(h.tip().dataset.layout, 'split');
  assert.equal(h.tip().style.width, '660px');
  assert.equal(h.elements.get('deskStatusBarStatus').style['--desk-status-dock-width'], '400px');
  assert.equal(h.elements.get('deskStatusTipCount').hidden, false);
  assert.equal(h.elements.get('deskStatusTipCount').textContent, '运行 1 · 失败 1');
  assert.ok(h.tipListHtml().includes('data-progress="64"'));
  assert.ok(h.tipListHtml().includes('--task-progress:0.640'));

  // ArrowDown moves selection from running task to failed task (list is ordered busy then error).
  assert.equal(h.tipSubtitle(), '#web_split_2');
  for (const cb of taskList.listeners.keydown || []) {
    cb({ key: 'ArrowUp', preventDefault() {}, stopPropagation() {} });
  }
  assert.equal(h.tipSubtitle(), '#comfy_split_1');
  assert.equal(focusedSelectors.at(-1), '[data-task-key="task:comfy_split_1"]');

  // Narrow viewport falls back cleanly to compact stacked layout without crushing dock indicators.
  h.elements.get('deskStatusBarStatus').getBoundingClientRect = () => ({ left: 10, right: 510, top: 860, bottom: 896, width: 500, height: 36 });
  h.elements.get('deskHistoryPanel').hidden = true;
  h.clickFilter('all');
  h.flushFrames();
  assert.equal(h.tip().dataset.layout, 'compact');
  assert.equal(h.tip().style.width, '444px');
});

test('task list rows do not flex-shrink on overflow and long domain status_label stays concise', () => {
  const geomCss = fs.readFileSync(path.join(root, 'frontend/styles/desktop-settings-auth-geometry.css'), 'utf8');
  const itemRule = geomCss.match(/#deskStatusTip \.desk-status-tip__task-item\s*\{([^}]+)\}/);
  assert.ok(itemRule && itemRule[1].includes('flex: 0 0 auto;'), 'task items must not shrink in flex list');
  const badgeRule = geomCss.match(/#deskStatusTip \.desk-status-tip__task-badge\s*\{([^}]+)\}/);
  assert.ok(
    badgeRule && /max-width:\s*\d+px;/.test(badgeRule[1]) && badgeRule[1].includes('text-overflow: ellipsis;'),
    'task badge must constrain width and ellipsis'
  );

  const h = makeHarness();
  h.taskRegistry.register('colab', { client: () => ({}) });
  h.taskRegistry.register('music', { client: () => ({}) });
  h.taskRegistry.report('colab', {
    message: 'Colab · 视频生成 · Colab MiniMax H3',
    tone: 'success',
    task: {
      task_id: 'colab_1',
      node_id: 'colab1',
      node_title: 'Colab · 7d7aab',
      detail_title: 'Colab 视频生成',
      status: 'succeeded',
      status_label: 'Colab MiniMax H3 生成完成（云端已归档）',
      progress_text: 'Colab · 视频生成 · Colab MiniMax H3'
    }
  });
  h.taskRegistry.report('music', {
    message: '音乐生成 · 已完成',
    tone: 'success',
    task: {
      task_id: 'music_2',
      node_id: 'music1',
      node_title: 'mlx-Yue 音乐生成 · 7d7aab',
      status: 'succeeded',
      status_label: '已完成',
      progress_text: '音乐生成 · 已完成'
    }
  });
  h.clickMessage();

  const html = h.tipListHtml();
  assert.ok(html.includes('Colab · 7d7aab'), 'verbose status_label must not drop row title');
  assert.ok(!html.includes('Colab MiniMax H3 生成完成（云端已归档）'), 'verbose status_label must not be used directly as row badge');
  assert.ok(html.includes('>已完成<'), 'concise status label should be used as row badge');
});
