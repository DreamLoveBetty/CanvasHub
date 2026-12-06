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

function makeHarness({ getGenerationEvents, getRuntimeRecentTasks, getStatus, storageMap = null, nodes = {} } = {}) {
  const elements = new Map();
  const timers = new Map();
  const selectedCanvasNodes = [];
  const documentListeners = new Map();
  const storage = storageMap || new Map();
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
        'deskStatusTipDetailEmpty',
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

  const filterButtons = ['active', 'failed', 'history'].map(key => {
    const btn = makeElement('', { dataset: { statusFilter: key } });
    btn.classList = makeClassList(key === 'active' ? ['is-active'] : []);
    btn.closest = sel => (sel === '[data-status-filter]' ? btn : null);
    return btn;
  });

  const ids = [
    'deskOutputTitle', 'deskOutputStatus', 'deskInputOutputStatus', 'deskStatusMessage',
    'deskStatusBarStatus', 'deskHistoryPanel', 'deskStatusTip', 'deskStatusTipTitle',
    'deskStatusTipCount', 'deskStatusTipSubtitle', 'deskStatusTipTasks', 'deskStatusTipFilters',
    'deskStatusTipClearDone', 'deskStatusTipTaskList', 'deskStatusTipTasksFoot', 'deskStatusTipDetailEmpty',
    'deskStatusTipDisplay',
    'deskStatusTipMetaSection', 'deskStatusTipMetaToggle', 'deskStatusTipMetaSummary',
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
    localStorage: {
      getItem: key => (storage.has(String(key)) ? storage.get(String(key)) : null),
      setItem: (key, value) => { storage.set(String(key), String(value)); },
      removeItem: key => { storage.delete(String(key)); }
    },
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
    getStatus: getStatus || (async () => ({})),
    getChatgptPoolStatus: async () => ({ enabled: false }),
    getRuntimeRecentTasks: getRuntimeRecentTasks || null,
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
    clickEmptyJump: key => {
      const html = elements.get('deskStatusTipDetailEmpty').innerHTML;
      assert.ok(html.includes(`data-status-jump="${key}"`), `missing jump button ${key} in:\n${html}`);
      const btn = makeElement('', { dataset: { statusJump: key } });
      btn.closest = sel => (sel === '[data-status-jump]' ? btn : null);
      clickElement(elements.get('deskStatusTipDetailEmpty'), btn);
    },
    clickClearDone: () => clickElement(elements.get('deskStatusTipClearDone')),
    clickLocate: () => clickElement(elements.get('deskStatusTipLocateBtn')),
    clickMetaToggle: () => clickElement(elements.get('deskStatusTipMetaToggle')),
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
    tipListHtml: () => elements.get('deskStatusTipTaskList').innerHTML,
    detailEmptyHtml: () => elements.get('deskStatusTipDetailEmpty').innerHTML,
    filterText: key => filterButtons.find(b => b.dataset.statusFilter === key)?.textContent || ''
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
  assert.equal(h.filterText('active'), '运行 1');
  assert.equal(h.filterText('failed'), '失败 1');
  assert.equal(h.filterText('history'), '历史 0');
  // Unread failure auto-lands on Failed tab so user immediately inspects the error.
  assert.equal(h.tipSubtitle(), '#edit_web_1');
  assert.match(h.tipRaw(), /APIError 1155/);
  assert.ok(h.tipListHtml().includes('data-task-key="task:edit_web_1"'));
  assert.ok(!h.tipListHtml().includes('data-task-key="task:comfy_1"'));

  // Switching to Running tab shows only the active ComfyUI task.
  h.clickFilter('active');
  assert.equal(h.tipSubtitle(), '#comfy_1');
  assert.ok(h.tipListHtml().includes('data-task-key="task:comfy_1"'));
  assert.ok(!h.tipListHtml().includes('data-task-key="task:edit_web_1"'));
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

test('filter, pin-on-click, locate-node, clear-by-tab, and canvas node selection all work cleanly', () => {
  const h = makeHarness();
  h.context.DesktopResults.applyTask({
    task_id: 'comfy_1',
    type: 'comfy',
    status: 'processing',
    progress: 33,
    progress_text: 'ComfyUI 采样中 33%'
  }, 'comfy1');
  h.context.DesktopResults.applyTask({
    task_id: 'hist_1',
    type: 'gpt',
    status: 'succeeded',
    progress_text: 'GPT 已完成'
  }, 'n_b');
  h.context.DesktopResults.applyTask({
    task_id: 'edit_1',
    type: 'google-edit',
    status: 'failed',
    error: 'Failed 1155',
    progress_text: 'Gemini Web 失败',
    params: { google_provider_route: 'google_web' }
  }, 'input');

  // Unread failure auto-lands on failed tab
  h.clickMessage();
  assert.ok(h.tipListHtml().includes('task:edit_1'));
  assert.ok(!h.tipListHtml().includes('task:comfy_1'));
  assert.equal(h.elements.get('deskStatusTipClearDone').hidden, false);
  assert.equal(h.elements.get('deskStatusTipClearDone').textContent, '清理失败 (1)');

  // History tab shows completed item with history clear button
  h.clickFilter('history');
  assert.ok(h.tipListHtml().includes('task:hist_1'));
  assert.ok(!h.tipListHtml().includes('task:comfy_1'));
  assert.equal(h.elements.get('deskStatusTipClearDone').textContent, '清空历史 (1)');

  // Active tab hides clear button and lets us pin ComfyUI
  h.clickFilter('active');
  assert.equal(h.elements.get('deskStatusTipClearDone').hidden, true);
  assert.ok(h.tipListHtml().includes('task:comfy_1'));
  assert.ok(!h.tipListHtml().includes('task:edit_1'));
  h.clickTaskRow('task:comfy_1');
  assert.equal(h.tipSubtitle(), '#comfy_1');
  assert.equal(h.elements.get('deskStatusTipLocateBtn').hidden, false);

  // While viewing active tab in open popover, a new failure on another task updates counts/tab badge without stealing active detail!
  h.context.DesktopResults.applyTask({
    task_id: 'gpt_new_fail',
    type: 'gpt',
    status: 'failed',
    error: 'Third task failed',
    progress_text: 'GPT 任务 3 失败'
  }, 'n_a');
  assert.equal(h.tipSubtitle(), '#comfy_1');
  assert.equal(h.filterText('failed'), '失败 2');
  assert.equal(h.elements.get('deskStatusTipCount').textContent, '运行 1 · 失败 2');

  // Locate node closes popover and selects canvas node
  h.clickLocate();
  assert.equal(h.tip().hidden, true);
  assert.deepEqual(h.selectedCanvasNodes, ['comfy1']);

  // Selecting another output node while closed updates bottom bar and focuses it when reopened
  h.taskRegistry.showStatus('n_a');
  assert.match(h.message(), /Third task failed/);
  h.clickMessage();
  assert.equal(h.tipSubtitle(), '#gpt_new_fail');

  // While open, showStatus on another domain switches directly to its tab & detail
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
  assert.ok(h.tipListHtml().includes('task:music_job_1'));

  // Switch to failed tab and clear only failed tasks
  h.clickFilter('failed');
  assert.equal(h.elements.get('deskStatusTipClearDone').textContent, '清理失败 (2)');
  h.clickClearDone();
  assert.equal(h.filterText('failed'), '失败 0');
  assert.equal(h.tip().dataset.emptyView, 'true');

  // Jump to history and clear history; active ComfyUI + music tasks remain running
  h.clickEmptyJump('history');
  assert.equal(h.elements.get('deskStatusTipClearDone').textContent, '清空历史 (1)');
  h.clickClearDone();
  assert.equal(h.filterText('history'), '历史 0');
  h.clickEmptyJump('active');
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
  for (const id of ['deskStatusTipCount', 'deskStatusTipTasks', 'deskStatusTipFilters', 'deskStatusTipTasksFoot', 'deskStatusTipDetailEmpty', 'deskStatusTipClearDone', 'deskStatusTipTaskList', 'deskStatusTipLocateBtn', 'deskStatusTipMetaSection', 'deskStatusTipMetaToggle', 'deskStatusTipMetaSummary']) {
    assert.ok(html.includes(`id="${id}"`), `missing #${id} in desktop.html`);
  }
  assert.ok(!html.includes('data-status-filter="all"'), 'legacy "all" tab should be removed');
  for (const key of ['active', 'failed', 'history']) {
    assert.ok(html.includes(`data-status-filter="${key}"`), `missing filter tab ${key} in desktop.html`);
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
    task_id: 'comfy_split_2',
    type: 'gpt',
    status: 'processing',
    progress: 22,
    progress_text: 'GPT 队列处理中 22%'
  }, 'n_a');
  h.context.DesktopResults.applyTask({
    task_id: 'web_split_3',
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
  assert.equal(h.elements.get('deskStatusTipCount').textContent, '运行 2 · 失败 1');
  assert.ok(h.tipListHtml().includes('data-progress="64"'));
  assert.ok(h.tipListHtml().includes('--task-progress:0.640'));

  // ArrowUp/ArrowDown cycles across the two active tasks without leaving the active tab.
  assert.equal(h.tipSubtitle(), '#comfy_split_2');
  for (const cb of taskList.listeners.keydown || []) {
    cb({ key: 'ArrowUp', preventDefault() {}, stopPropagation() {} });
  }
  assert.equal(h.tipSubtitle(), '#comfy_split_1');
  assert.equal(focusedSelectors.at(-1), '[data-task-key="task:comfy_split_1"]');

  // Narrow viewport falls back cleanly to compact stacked layout without crushing dock indicators.
  h.elements.get('deskStatusBarStatus').getBoundingClientRect = () => ({ left: 10, right: 510, top: 860, bottom: 896, width: 500, height: 36 });
  h.elements.get('deskHistoryPanel').hidden = true;
  h.clickFilter('active');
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
  // Two succeeded tasks default to empty Running tab; jump to History to inspect rows.
  assert.equal(h.tip().dataset.emptyView, 'true');
  assert.equal(h.elements.get('deskStatusTipCount').hidden, true);
  h.clickEmptyJump('history');

  const html = h.tipListHtml();
  assert.ok(html.includes('Colab · 7d7aab'), 'verbose status_label must not drop row title');
  assert.ok(!html.includes('Colab MiniMax H3 生成完成（云端已归档）'), 'verbose status_label must not be used directly as row badge');
  assert.ok(html.includes('>已完成<'), 'concise status label should be used as row badge');
});

test('restored history-only tasks default to active empty view, support quick jump, and open unread failures on Failed tab', () => {
  const h = makeHarness();
  for (let i = 1; i <= 8; i += 1) {
    h.context.DesktopResults.applyTask({
      task_id: `restored_${i}`,
      type: i % 2 === 0 ? 'gpt' : 'comfy',
      status: 'succeeded',
      progress_text: `历史任务 ${i} 已完成`
    }, `hist_node_${i}`);
  }

  h.clickMessage();
  assert.equal(h.filterText('active'), '运行 0');
  assert.equal(h.filterText('failed'), '失败 0');
  assert.equal(h.filterText('history'), '历史 8');
  assert.equal(h.elements.get('deskStatusTipCount').hidden, true);
  assert.equal(h.elements.get('deskStatusTipClearDone').hidden, true);
  assert.equal(h.tip().dataset.emptyView, 'true');
  assert.equal(h.elements.get('deskStatusTipDetailEmpty').hidden, false);
  assert.match(h.detailEmptyHtml(), /查看历史 \(8\)/);
  assert.equal(h.tipSubtitle(), '当前无进行中的后台任务');

  h.clickEmptyJump('history');
  assert.equal(h.tip().dataset.emptyView, 'false');
  assert.equal(h.elements.get('deskStatusTipDetailEmpty').hidden, true);
  assert.equal(h.tipSubtitle(), '#restored_8');
  assert.equal(h.elements.get('deskStatusTipClearDone').hidden, false);
  assert.equal(h.elements.get('deskStatusTipClearDone').textContent, '清空历史 (8)');

  // Unread failure lands automatically on Failed tab when reopened
  h.elements.get('deskStatusTipClose').listeners.click[0]({ stopPropagation() {}, preventDefault() {} });
  h.context.DesktopResults.applyTask({
    task_id: 'new_fail_1',
    type: 'google-edit',
    status: 'failed',
    error: 'Timeout',
    progress_text: '请求超时'
  }, 'input');

  h.clickMessage();
  assert.equal(h.tip().dataset.emptyView, 'false');
  assert.equal(h.tipSubtitle(), '#new_fail_1');
  assert.equal(h.elements.get('deskStatusTipCount').textContent, '失败 1');
  assert.equal(h.elements.get('deskStatusTipClearDone').textContent, '清理失败 (1)');

  // After failure was read, reopening returns cleanly to default Running empty view with both jumps
  h.elements.get('deskStatusTipClose').listeners.click[0]({ stopPropagation() {}, preventDefault() {} });
  h.clickMessage();
  assert.equal(h.tip().dataset.emptyView, 'true');
  assert.match(h.detailEmptyHtml(), /查看失败 \(1\)/);
  assert.match(h.detailEmptyHtml(), /查看历史 \(8\)/);
});

test('DesktopState.getStatusLabel returns Chinese labels for submitting/running/cancelling/cancelled/partial/interrupted and task list badge does not show raw submitting', () => {
  const h = makeHarness();
  const state = h.context.DesktopState;
  assert.equal(state.getStatusLabel('submitting'), '提交中');
  assert.equal(state.getStatusLabel('running'), '运行中');
  assert.equal(state.getStatusLabel('cancelling'), '停止中');
  assert.equal(state.getStatusLabel('cancelled'), '已取消');
  assert.equal(state.getStatusLabel('partial'), '部分完成');
  assert.equal(state.getStatusLabel('interrupted'), '已中断');

  h.taskRegistry.register('easycolab_h3', { client: () => ({}) });
  h.taskRegistry.report('easycolab_h3', {
    message: 'Colab · 图像生成 · 正在上传参考素材并提交任务',
    tone: 'info',
    task: {
      node_id: 'ec1',
      node_title: 'Colab · 图像生成 · ccba81',
      status: 'submitting',
      status_label: '正在上传参考素材并提交任务',
      progress_text: '正在上传参考素材并提交任务'
    }
  });
  h.taskRegistry.report('easycolab_h3', {
    message: 'Colab · 图像生成 · MiniMax-H3-Image 生成中',
    tone: 'info',
    task: {
      task_id: 'easycolab_h3_' + 'f'.repeat(32),
      node_id: 'ec2',
      node_title: 'Colab · 图像生成 · 864111',
      status: 'processing',
      progress: 81,
      progress_text: 'MiniMax-H3-Image 生成中'
    }
  });

  h.clickMessage();
  const html = h.tipListHtml();
  assert.ok(html.includes('>提交中<'), `expected submitting badge to render 提交中 in:\n${html}`);
  assert.ok(!html.includes('>submitting<'), `raw submitting must not appear as badge in:\n${html}`);
  assert.ok(html.includes('>81%<'), `expected 81% badge in:\n${html}`);
});

test('restoreActiveTasks does not seed terminal canvas outputs into statusStore, while keeping in-flight tasks', async () => {
  const h = makeHarness({
    getStatus: async id => (
      id === 't_run_1'
        ? { task_id: 't_run_1', type: 'comfy', status: 'processing', progress: 42, progress_text: '采样中 42%' }
        : { task_id: 't_done_1', type: 'gpt', status: 'succeeded', progress: 100, progress_text: 'GPT 完成', result_files: ['a.png'], image_paths: ['/gpt_outputs/a.png'] }
    )
  });
  h.context.DesktopState.state.outputs.comfy1 = {
    taskId: 't_run_1',
    type: 'comfy',
    status: 'processing',
    progressText: '采样中'
  };
  h.context.DesktopState.state.outputs.n_b = {
    taskId: 't_done_1',
    type: 'gpt',
    status: 'succeeded',
    progressText: 'GPT 完成',
    files: ['a.png'],
    imagePaths: ['/gpt_outputs/a.png'],
    createdAt: 500,
    finishedAt: 510
  };

  await h.context.DesktopResults.restoreActiveTasks();
  assert.equal(h.context.DesktopState.state.outputs.n_b.status, 'succeeded');
  assert.equal(h.context.DesktopState.state.outputs.n_b.imagePaths[0], '/gpt_outputs/a.png');

  h.clickMessage();
  assert.equal(h.tip().dataset.multi, 'false');
  assert.equal(h.elements.get('deskStatusTipTasks').hidden, true);
  assert.equal(h.tipSubtitle(), '#t_run_1');
});

test('loadRuntimeRecentTasks decouples status log from canvas nodes, prunes pre-boot domain polls, and persists boot-scoped clear watermarks', async () => {
  const storage = new Map();
  let runtimePayload = {
    server_boot_id: 'boot_A',
    server_started_at: 1000,
    tasks: [
      {
        task_id: 'boot_deleted_ok',
        task_domain: 'generation',
        type: 'gpt',
        status: 'succeeded',
        progress_text: '本轮已完成（节点已删）',
        node_title: 'GPT',
        created_at: 1005,
        finished_at: 1012
      },
      {
        task_id: 'boot_fail_1',
        task_domain: 'video_control',
        type: 'video_control',
        status: 'failed',
        error: 'OOM',
        progress_text: 'ReShot 失败',
        node_title: 'ReShot 视频控制',
        created_at: 1002,
        finished_at: 1008
      },
      {
        task_id: 'boot_fail_2',
        task_domain: 'video_understand',
        type: 'video_understand',
        status: 'failed',
        error: 'Timeout',
        progress_text: '视频理解超时',
        node_title: 'WeMM 视频理解',
        created_at: 1003,
        finished_at: 1009
      }
    ]
  };

  const h1 = makeHarness({
    storageMap: storage,
    getRuntimeRecentTasks: async () => runtimePayload
  });
  // Before loadRuntimeRecentTasks finishes, simulate a mounted domain controller reporting a pre-boot job
  h1.taskRegistry.register('music', { client: () => ({}) });
  h1.taskRegistry.report('music', {
    message: '音乐生成 · 已完成',
    tone: 'success',
    task: {
      task_id: 'old_preboot_music',
      node_id: 'music1',
      status: 'succeeded',
      progress_text: '音乐生成 · 已完成',
      created_at: 200,
      finished_at: 250
    }
  });
  h1.clickMessage();
  assert.equal(h1.tip().dataset.multi, 'false');
  assert.equal(h1.tipSubtitle(), '#old_preboot_music');

  await h1.context.DesktopResults.loadRuntimeRecentTasks();
  assert.equal(h1.tip().dataset.multi, 'true');
  assert.equal(h1.filterText('active'), '运行 0');
  assert.equal(h1.filterText('failed'), '失败 2');
  assert.equal(h1.filterText('history'), '历史 1');
  h1.clickFilter('history');
  assert.equal(h1.tipListHtml().includes('old_preboot_music'), false);

  // Clicking an old pre-boot canvas node must not resurrect pre-boot task back into statusStore
  h1.context.DesktopState.state.outputs.comfy1 = {
    taskId: 'old_canvas_comfy',
    type: 'comfy',
    status: 'succeeded',
    progressText: '昨日完成',
    files: ['old.png'],
    imagePaths: ['/image/old.png'],
    createdAt: 400,
    finishedAt: 410
  };
  h1.taskRegistry.showStatus('comfy1');
  assert.equal(h1.filterText('history'), '历史 1');

  // Inspect boot_deleted_ok (deleted canvas node -> locate button hidden)
  assert.ok(h1.tipListHtml().includes('task:boot_deleted_ok'));
  assert.equal(h1.elements.get('deskStatusTipLocateBtn').hidden, true);

  // Clear history (total drops 3 -> 2), then jump to failed (still multi=true with 2 failures) and clear failed
  h1.clickClearDone();
  assert.equal(h1.filterText('history'), '历史 0');
  assert.equal(h1.tip().dataset.multi, 'true');
  h1.clickEmptyJump('failed');
  assert.equal(h1.elements.get('deskStatusTipClearDone').textContent, '清理失败 (2)');
  h1.clickClearDone();
  assert.equal(h1.tip().dataset.multi, 'false');
  assert.equal(h1.message(), '就绪');

  // Reload browser while server is still on boot_A -> cleared tasks stay suppressed
  const h2 = makeHarness({
    storageMap: storage,
    getRuntimeRecentTasks: async () => runtimePayload
  });
  await h2.context.DesktopResults.loadRuntimeRecentTasks();
  h2.clickMessage();
  assert.equal(h2.tip().dataset.multi, 'false');
  assert.equal(h2.message(), '就绪');
  assert.ok(!h2.tipSubtitle().includes('boot_'));

  // Server restarts on boot_B -> new boot tasks appear cleanly and clear watermarks reset
  const bootBPayload = {
    server_boot_id: 'boot_B',
    server_started_at: 2000,
    tasks: [
      {
        task_id: 'boot_b_ok',
        task_domain: 'generation',
        type: 'comfy',
        status: 'succeeded',
        progress_text: '新服务启动后的任务',
        node_title: 'ComfyUI',
        created_at: 2001,
        finished_at: 2005
      }
    ]
  };
  const h3 = makeHarness({
    storageMap: storage,
    getRuntimeRecentTasks: async () => bootBPayload,
    nodes: { comfy_new: { id: 'comfy_new', type: 'comfy' } }
  });
  h3.context.DesktopState.state.outputs.comfy_new = {
    taskId: 'boot_b_ok',
    status: 'succeeded'
  };
  await h3.context.DesktopResults.loadRuntimeRecentTasks();
  h3.clickMessage();
  assert.equal(h3.tip().dataset.multi, 'false');
  assert.equal(h3.tipSubtitle(), '#boot_b_ok');
  assert.equal(h3.elements.get('deskStatusTipLocateBtn').hidden, false);
});

test('task metadata section collapses by default, toggles cleanly, and keeps detail panel scrollable', () => {
  const geomCss = fs.readFileSync(path.join(root, 'frontend/styles/desktop-settings-auth-geometry.css'), 'utf8');
  const detailRule = geomCss.match(/#deskStatusTip \.desk-status-tip__detail\s*\{([^}]+)\}/);
  assert.ok(detailRule && detailRule[1].includes('overflow-y: auto;'), 'detail panel must scroll vertically when metadata expands');
  const rawSectionRule = geomCss.match(/#deskStatusTip \.desk-status-tip__raw-section\s*\{([^}]+)\}/);
  assert.ok(rawSectionRule && /min-height:\s*\d+px;/.test(rawSectionRule[1]), 'raw log section must reserve minimum height');

  const h = makeHarness();
  h.context.DesktopResults.applyTask({
    task_id: 'gpt_meta_1',
    type: 'gpt',
    status: 'failed',
    stage: 'failed',
    last_run_id: 'run_meta_1',
    run_count: 1,
    error_code: 'chatgpt_pool.moderation_blocked',
    error_category: 'safety',
    display_error: 'ChatGPT 账号池请求被上游内容审核拦截',
    raw_error: 'Image request was blocked by upstream moderation: full detail line',
    params: { gpt_provider_route: 'chatgpt_pool' }
  }, 'input');
  h.context.DesktopResults.applyTask({
    task_id: 'gpt_meta_2',
    type: 'gpt',
    status: 'processing',
    progress: 30,
    progress_text: '生成中...'
  }, 'n_a');

  h.clickMessage();
  h.clickFilter('failed');

  const section = h.elements.get('deskStatusTipMetaSection');
  const toggle = h.elements.get('deskStatusTipMetaToggle');
  const summary = h.elements.get('deskStatusTipMetaSummary');
  const meta = h.elements.get('deskStatusTipMeta');

  assert.equal(section.hidden, false);
  assert.equal(section.dataset.collapsed, 'true');
  assert.equal(toggle.attributes['aria-expanded'], 'false');
  assert.equal(meta.hidden, true);
  assert.ok(meta.innerHTML.includes('chatgpt_pool.moderation_blocked'));
  assert.match(summary.textContent, /失败/);
  assert.match(summary.textContent, /账号池 API/);
  assert.match(summary.textContent, /\d+ 项$/);

  h.clickMetaToggle();
  assert.equal(section.dataset.collapsed, 'false');
  assert.equal(toggle.attributes['aria-expanded'], 'true');
  assert.equal(meta.hidden, false);
  assert.equal(summary.textContent, '收起');

  h.clickMetaToggle();
  assert.equal(section.dataset.collapsed, 'true');
  assert.equal(toggle.attributes['aria-expanded'], 'false');
  assert.equal(meta.hidden, true);
  assert.match(summary.textContent, /\d+ 项$/);

  // Empty filter view hides metadata container cleanly.
  h.clickFilter('history');
  assert.equal(section.hidden, true);
  assert.equal(meta.hidden, true);
});
