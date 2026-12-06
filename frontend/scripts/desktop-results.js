(function () {
  let pollTimer = null;
  const pollTimers = new Map();
  const batchPollTimers = new Map();
  let sidecarStatusTimer = null;
  let serviceLiveDot = null;
  let transientTimer = null;
  let progressTimerId = null;
  const DEFAULT_STATUS_MESSAGE = '就绪';
  const STATUS_COPY_LABEL = '复制';
  const DEFAULT_RESULT_NODE_ID = 'input';
  let progressTimerResultNodeId = DEFAULT_RESULT_NODE_ID;
  let bottomStatusMessage = DEFAULT_STATUS_MESSAGE;
  let bottomStatusTone = 'info';
  let statusTipOpen = false;
  let statusTipMetaExpanded = false;
  // Task details belong to task reports/resetOutput, never to transient notices.
  let statusTipTask = null;
  let statusTipRawText = '';
  let statusTipCopyTimer = null;
  let statusDockFrame = null;
  let statusDockResizeObserver = null;
  let statusDockHistoryObserver = null;
  let statusStore = null;
  const STATUS_CLEAR_STORAGE_KEY = 'desktop_status_clear_state_v1';
  let runtimeBoot = { loaded: false, bootId: '', startedAt: 0, taskIds: new Set() };
  let clearedState = { bootId: '', failed: {}, history: {} };
  const generationEventsCache = new Map();
  const generationEventsInflight = new Set();
  const STATUS_TONE_CLASSES = [
    'desk-status-chip--ok',
    'desk-status-chip--warn',
    'desk-status-chip--error',
    'desk-status-chip--checking'
  ];
  const els = {};

  function $(id) {
    return document.getElementById(id);
  }

  function escapeHtml(value) {
    return String(value || '').replace(/[&<>"']/g, char => ({
      '&': '&amp;',
      '<': '&lt;',
      '>': '&gt;',
      '"': '&quot;',
      "'": '&#39;'
    }[char]));
  }

  function toPositiveInt(value, fallback = 0) {
    const parsed = parseInt(value, 10);
    return Number.isFinite(parsed) && parsed > 0 ? parsed : fallback;
  }

  function getTaskParams(task) {
    return task?.params && typeof task.params === 'object' ? task.params : {};
  }

  function getRequestedImageCount(task, output) {
    const params = getTaskParams(task);
    return toPositiveInt(
      task?.requested_image_count || params.image_count || params.imageCount || output?.requestedImageCount,
      toPositiveInt(task?.image_count, toPositiveInt(output?.files?.length, 1))
    );
  }

  function isBrowserFallback(task, output) {
    return false;
  }

  function uniqueFiles(files) {
    return [...new Set((files || []).filter(Boolean))];
  }

  function resultFileToImagePath(task, filename) {
    const safeName = String(filename || '').trim();
    if (!safeName) return '';
    if (/^(?:https?:|data:|blob:)/i.test(safeName) || safeName.startsWith('/image/') || safeName.startsWith('/gpt_outputs/')) {
      return safeName;
    }
    const type = String(task?.type || task?.provider || '').toLowerCase();
    if (type === 'gpt-file' || type === 'layout-export') return '';
    const encoded = safeName.split('/').map(part => encodeURIComponent(part)).join('/');
    return type.startsWith('gpt') ? `/gpt_outputs/${encoded}` : `/image/${encoded}`;
  }

  function normalizeTaskImagePaths(task, resultFiles = []) {
    // Video tasks report their files as video_paths; their result_file is never an image.
    if (Array.isArray(task?.video_paths) && task.video_paths.length) return [];
    const explicit = Array.isArray(task?.image_paths) && task.image_paths.length
      ? task.image_paths
      : (Array.isArray(task?.imagePaths) ? task.imagePaths : []);
    const primary = task?.primary_image_path
      || task?.primaryImagePath
      || task?.image_path
      || task?.imagePath
      || task?.result_file
      || task?.output_file
      || task?.primaryFile
      || '';
    if (explicit.length || primary) return uniqueFiles([...explicit, resultFileToImagePath(task, primary)].filter(Boolean));
    return uniqueFiles((resultFiles || []).map(file => resultFileToImagePath(task, file)));
  }

  function collectElements() {
    [
      'deskOutputTitle',
      'deskOutputStatus',
      'deskInputOutputStatus',
      'deskStatusMessage',
      'deskStatusBarStatus',
      'deskHistoryPanel',
      'deskStatusTip',
      'deskStatusTipTitle',
      'deskStatusTipCount',
      'deskStatusTipSubtitle',
      'deskStatusTipTasks',
      'deskStatusTipFilters',
      'deskStatusTipClearDone',
      'deskStatusTipTaskList',
      'deskStatusTipTasksFoot',
      'deskStatusTipDetailEmpty',
      'deskStatusTipDisplay',
      'deskStatusTipMetaSection',
      'deskStatusTipMetaToggle',
      'deskStatusTipMetaSummary',
      'deskStatusTipMeta',
      'deskStatusTipRaw',
      'deskStatusTipLocateBtn',
      'deskStatusTipReauthBtn',
      'deskStatusTipCopy',
      'deskStatusTipClose',
      'deskServiceStatus',
      'deskSidecarStatus',
      'deskFallbackStatus',
      'deskArchiveStatus',
      'deskTelegramStatus',
      'deskProgressPercent',
      'deskProgressBar',
      'deskInputProgressPercent',
      'deskInputProgressBar',
      'deskInputProgressStage',
      'deskInputProgressTimer',
      'deskProgressFloat',
      'deskResultGrid',
      'deskSendOriginalBtn',
      'deskOutputPills',
      'deskStopBtn'
    ].forEach(id => {
      els[id] = $(id);
    });
  }

  function setStatusPill(status) {
    const pill = els.deskOutputStatus;
    if (!pill) return;
    pill.classList.remove('is-busy', 'is-success', 'is-error');
    if (DesktopState.isInFlight(status)) pill.classList.add('is-busy');
    if (DesktopState.isSuccess(status)) pill.classList.add('is-success');
    if (DesktopState.isFailure(status)) pill.classList.add('is-error');
    pill.textContent = DesktopState.getStatusLabel(status);
  }

  function getResultNode(resultNodeId = DEFAULT_RESULT_NODE_ID) {
    return document.querySelector(`.desk-node[data-node-id="${CSS.escape(resultNodeId)}"]`);
  }

  function getResultEls(resultNodeId = DEFAULT_RESULT_NODE_ID) {
    const node = getResultNode(resultNodeId);
    if (!node) return {};
    const isInputNode = node.classList.contains('desk-node--input');
    return {
      title: node.querySelector('[data-output-title]') || (resultNodeId === 'output' ? els.deskOutputTitle : null),
      status: node.querySelector('[data-output-status]') || (resultNodeId === 'output' ? els.deskOutputStatus : els.deskInputOutputStatus),
      progressPercent: isInputNode ? els.deskInputProgressPercent : (node.querySelector('[data-progress-percent]') || (resultNodeId === 'output' ? els.deskProgressPercent : null)),
      progressBar: isInputNode ? els.deskInputProgressBar : (node.querySelector('[data-progress-bar]') || (resultNodeId === 'output' ? els.deskProgressBar : null)),
      progressWrap: isInputNode ? null : node.querySelector('.desk-progress-wrap, .desk-progress-float'),
      progressStage: isInputNode ? els.deskInputProgressStage : node.querySelector('[data-progress-stage]'),
      progressTimer: isInputNode ? els.deskInputProgressTimer : node.querySelector('[data-progress-timer]'),
      grid: node.querySelector('[data-result-grid]') || (resultNodeId === 'output' ? els.deskResultGrid : null),
      sendOriginal: node.querySelector('[data-send-original]') || (resultNodeId === 'output' ? els.deskSendOriginalBtn : null),
      copyPrompt: node.querySelector('[data-copy-prompt]'),
      batchControls: node.querySelector('[data-batch-controls]'),
      batchPause: node.querySelector('[data-batch-pause]'),
      batchCancel: node.querySelector('[data-batch-cancel]'),
      pills: node.querySelector('[data-output-pills]') || (resultNodeId === 'output' ? els.deskOutputPills : null)
    };
  }

  function getOutputState(resultNodeId = DEFAULT_RESULT_NODE_ID) {
    if (!DesktopState.state.outputs[resultNodeId]) {
      DesktopState.state.outputs[resultNodeId] = {
        status: 'idle',
        stage: '',
        progressText: '',
        startedAt: 0,
        heartbeatAt: 0,
        createdAt: 0,
        finishedAt: 0,
        files: [],
        imagePaths: [],
        primaryFile: '',
        primaryImagePath: '',
        type: 'gpt',
        error: '',
        taskId: '',
        fileManifest: null,
        selectedFiles: [],
        selectionInitialized: false
      };
    }
    return DesktopState.state.outputs[resultNodeId];
  }

  function taskFromOutputSnapshot(output = {}, taskId = '') {
    return {
      task_id: taskId || output.taskId || output.task_id || '',
      status: output.status || 'idle',
      stage: output.stage || '',
      progress_text: output.progressText || output.progress_text || '',
      progress: Number(output.progress || 0) || 0,
      prompt: output.prompt || '',
      type: output.type || 'gpt',
      params: output.params || {},
      result_file: output.primaryFile || output.result_file || '',
      output_file: output.primaryFile || output.output_file || '',
      result_files: Array.isArray(output.files) ? output.files : [],
      output_files: Array.isArray(output.files) ? output.files : [],
      image_paths: Array.isArray(output.imagePaths) ? output.imagePaths : [],
      requested_image_count: output.requestedImageCount || output.requested_image_count || undefined,
      started_at: output.startedAt || output.started_at || 0,
      heartbeat_at: output.heartbeatAt || output.heartbeat_at || 0,
      created_at: output.createdAt || output.created_at || 0,
      finished_at: output.finishedAt || output.finished_at || 0,
      error: output.error || '',
      display_error: output.displayError || output.display_error || '',
      raw_error: output.rawError || output.raw_error || '',
      error_code: output.errorCode || output.error_code || '',
      error_category: output.errorCategory || output.error_category || '',
      last_run_id: output.lastRunId || output.last_run_id || '',
      run_count: output.runCount || output.run_count || 0,
      file_manifest: output.fileManifest || output.file_manifest || null
    };
  }

  function outputHasVisibleState(output = {}) {
    if (!output || typeof output !== 'object') return false;
    if (DesktopState.isInFlight(output.status)) return true;
    if (DesktopState.isSuccess(output.status) || DesktopState.isFailure(output.status) || String(output.status || '') === 'canceled') return true;
    return Boolean(
      (Array.isArray(output.files) && output.files.length)
      || (Array.isArray(output.imagePaths) && output.imagePaths.length)
      || output.error
      || output.displayError
      || output.progressText
      || output.batchId
    );
  }

  function applyPersistedOutputSnapshot(resultNodeId, output = {}, options = {}) {
    if (!outputHasVisibleState(output)) return;
    const taskId = output.taskId || output.task_id || '';
    applyTask(taskFromOutputSnapshot(output, taskId), resultNodeId, options);
  }

  function toEpochSeconds(value) {
    const num = Number(value || 0);
    if (!Number.isFinite(num) || num <= 0) return 0;
    return num > 1e11 ? num / 1000 : num;
  }

  function extractTaskEventSeconds(task = {}) {
    const finished = toEpochSeconds(task.finished_at ?? task.finishedAt);
    const created = toEpochSeconds(task.created_at ?? task.createdAt);
    const best = Math.max(finished, created);
    if (best > 0) return best;
    return toEpochSeconds(task.updated_at ?? task.updatedAt);
  }

  function loadClearedState(bootId = '') {
    const fallback = { bootId: String(bootId || ''), failed: {}, history: {} };
    try {
      const raw = window.localStorage?.getItem?.(STATUS_CLEAR_STORAGE_KEY);
      if (!raw) return fallback;
      const parsed = JSON.parse(raw);
      if (!parsed || typeof parsed !== 'object') return fallback;
      if (bootId && parsed.bootId && parsed.bootId !== bootId) return fallback;
      return {
        bootId: String(parsed.bootId || bootId || ''),
        failed: parsed.failed && typeof parsed.failed === 'object' ? { ...parsed.failed } : {},
        history: parsed.history && typeof parsed.history === 'object' ? { ...parsed.history } : {}
      };
    } catch (error) {
      return fallback;
    }
  }

  function saveClearedState() {
    try {
      window.localStorage?.setItem?.(STATUS_CLEAR_STORAGE_KEY, JSON.stringify(clearedState));
    } catch (error) {}
  }

  function resetClearedStateForBoot(bootId = '') {
    const nextBoot = String(bootId || '').trim();
    if (!nextBoot) return;
    const inMemoryBoot = String(clearedState.bootId || '').trim();
    if (!inMemoryBoot) {
      const stored = loadClearedState(nextBoot);
      if (stored.bootId === nextBoot) {
        clearedState = {
          bootId: nextBoot,
          failed: { ...stored.failed, ...(clearedState.failed || {}) },
          history: { ...stored.history, ...(clearedState.history || {}) }
        };
      } else {
        clearedState = {
          bootId: nextBoot,
          failed: { ...(clearedState.failed || {}) },
          history: { ...(clearedState.history || {}) }
        };
      }
      saveClearedState();
      return;
    }
    if (inMemoryBoot === nextBoot) return;
    const stored = loadClearedState(nextBoot);
    clearedState = stored.bootId === nextBoot
      ? stored
      : { bootId: nextBoot, failed: {}, history: {} };
    saveClearedState();
  }

  function isSuppressedByBootOrClear(task = {}, category = '', identityKey = '') {
    if (category === 'busy') {
      if (identityKey) {
        let changed = false;
        if (clearedState.failed && Object.prototype.hasOwnProperty.call(clearedState.failed, identityKey)) {
          delete clearedState.failed[identityKey];
          changed = true;
        }
        if (clearedState.history && Object.prototype.hasOwnProperty.call(clearedState.history, identityKey)) {
          delete clearedState.history[identityKey];
          changed = true;
        }
        if (changed) saveClearedState();
      }
      return false;
    }
    const filterKey = category === 'error' ? 'failed' : 'history';
    const bucket = clearedState[filterKey] || {};
    const clearedAt = Number(bucket[identityKey] || 0);
    const evSec = extractTaskEventSeconds(task);
    const taskId = String(task?.task_id || task?.taskId || task?.id || task?.batch_id || '').trim();
    if (clearedAt > 0 && ((evSec > 0 && evSec <= clearedAt) || (!evSec && Boolean(taskId)))) {
      return true;
    }
    if (runtimeBoot.loaded && runtimeBoot.startedAt > 0) {
      if (taskId && runtimeBoot.taskIds.has(taskId)) {
        return false;
      }
      if (evSec > 0 && evSec < Math.floor(runtimeBoot.startedAt)) {
        return true;
      }
      if (evSec === 0 && taskId && !runtimeBoot.taskIds.has(taskId)) {
        return true;
      }
    }
    return false;
  }

  function recordRuntimeLiveTaskId(task = {}, category = '') {
    const taskId = String(task?.task_id || task?.taskId || task?.id || task?.batch_id || '').trim();
    if (!taskId) return;
    if (category === 'busy' || runtimeBoot.loaded) {
      runtimeBoot.taskIds.add(taskId);
    }
  }

  function findCanvasNodeForTask(taskId = '') {
    const id = String(taskId || '').trim();
    if (!id) return null;
    const outputs = DesktopState.state?.outputs || {};
    const nodes = DesktopState.state?.canvas?.nodes || {};
    for (const [nodeId, output] of Object.entries(outputs)) {
      if (!output || typeof output !== 'object') continue;
      if (String(output.taskId || output.task_id || '').trim() === id && nodes[nodeId]) {
        return nodes[nodeId];
      }
    }
    for (const node of Object.values(nodes)) {
      if (!node || typeof node !== 'object') continue;
      const candidate = String(node.jobId || node.resultJobId || '').trim();
      if (candidate === id) return node;
    }
    return null;
  }

  function resetOutputTiming(output) {
    if (!output || typeof output !== 'object') return;
    output.startedAt = 0;
    output.heartbeatAt = 0;
    output.createdAt = 0;
    output.finishedAt = 0;
  }

  function renderBottomStatus() {
    if (!els.deskStatusMessage) return;
    els.deskStatusMessage.textContent = bottomStatusMessage || DEFAULT_STATUS_MESSAGE;
    els.deskStatusMessage.dataset.tone = bottomStatusTone || 'info';
    els.deskStatusMessage.title = '点击查看任务状态详情';
    scheduleStatusTipPosition();
    if (statusTipOpen) renderStatusTip();
  }

  function setBottomStatus(message = DEFAULT_STATUS_MESSAGE, tone = 'info') {
    bottomStatusMessage = message || DEFAULT_STATUS_MESSAGE;
    bottomStatusTone = tone || 'info';
    if (!transientTimer) renderBottomStatus();
  }

  function ensureStatusStore() {
    if (!statusStore && window.DesktopTaskStatusStore?.create) {
      statusStore = window.DesktopTaskStatusStore.create({ maxHistory: 20 });
    }
    return statusStore;
  }

  function currentStatusKey() {
    return ensureStatusStore()?.getSelected()?.key || statusTipTask?.task_id || '';
  }

  function syncSelectedStatusFromStore({ renderBottom = true } = {}) {
    const store = ensureStatusStore();
    if (!store) return false;
    const selected = store.getSelected();
    statusTipTask = selected ? buildStatusTipTask(selected.task) : null;
    if (statusTipTask && selected) {
      statusTipTask.status_tone = selected.tone;
    }
    if (renderBottom) {
      const summary = store.formatBottomBar(DEFAULT_STATUS_MESSAGE);
      setBottomStatus(summary.message, summary.tone);
    }
    return true;
  }

  function enrichOutputTaskSnapshot(task = {}, output = null, resultNodeId = DEFAULT_RESULT_NODE_ID) {
    const source = task && typeof task === 'object' ? task : {};
    const params = getTaskParams(source);
    const outParams = output?.params && typeof output.params === 'object' ? output.params : {};
    const mergedParams = { ...outParams, ...params };
    const node = DesktopState.state?.canvas?.nodes?.[resultNodeId];
    const nodeType = String(node?.type || source.type || output?.type || '').toLowerCase();
    const googleRoute = String(mergedParams.google_provider_route || '').toLowerCase();
    let defaultRoute = source.provider_route || source.route || '';
    if (!defaultRoute) {
      if (googleRoute === 'google_web') defaultRoute = 'google_web';
      else if (nodeType === 'comfy') defaultRoute = 'comfy';
    }
    let nodeTitle = source.node_title || '';
    if (!nodeTitle) {
      const explicitNodeName = String(node?.title || node?.alias || '').trim();
      const baseLabel = googleRoute === 'google_web'
        ? 'Gemini Web'
        : nodeType === 'comfy'
          ? (mergedParams.workflow_label || mergedParams.workflow || 'ComfyUI')
          : nodeType === 'kandinsky_sr'
            ? 'Kandinsky SR 2.0'
            : nodeType === 'upscale'
              ? '本地高清放大'
              : nodeType.includes('google')
                ? 'Google'
                : nodeType.includes('gpt')
                  ? 'GPT'
                  : '图像生成';
      const shortNode = resultNodeId ? (['input', 'output'].includes(resultNodeId) ? '' : resultNodeId.slice(-6)) : '';
      nodeTitle = explicitNodeName || (shortNode ? `${baseLabel} · ${shortNode}` : baseLabel);
    }
    return {
      ...source,
      node_id: source.node_id || resultNodeId || '',
      node_title: nodeTitle,
      ...(defaultRoute ? { provider_route: defaultRoute } : {}),
      params: mergedParams
    };
  }

  function focusOutputNodeStatus(nodeId) {
    const targetNodeId = String(nodeId || '').trim();
    if (!targetNodeId) return;
    const store = ensureStatusStore();
    const matched = store?.selectByNode(targetNodeId);
    if (matched) {
      if (statusTipOpen && store.filterForCategory) {
        store.setFilter(store.filterForCategory(matched.category));
      }
      syncSelectedStatusFromStore({ renderBottom: true });
      scheduleStatusTipPosition();
      if (statusTipOpen) renderStatusTip();
      return;
    }
    const output = DesktopState.state?.outputs?.[targetNodeId];
    if (!output || !outputHasVisibleState(output)) return;
    const snapshot = enrichOutputTaskSnapshot(taskFromOutputSnapshot(output, output.taskId || ''), output, targetNodeId);
    const status = String(snapshot.status || 'idle');
    const tone = DesktopState.isFailure(status)
      ? 'error'
      : (DesktopState.isSuccess(status) ? 'success' : 'info');
    if (store) {
      const category = window.DesktopTaskStatusStore?.classifyCategory?.(status, tone) || 'info';
      const identity = window.DesktopTaskStatusStore?.resolveIdentity?.(snapshot) || { key: '' };
      if (isSuppressedByBootOrClear(snapshot, category, identity.key)) {
        return;
      }
      recordRuntimeLiveTaskId(snapshot, category);
      const selected = store.upsert(snapshot, {
        message: snapshot.display_error || snapshot.error || snapshot.progress_text || DesktopState.getStatusLabel(status),
        tone,
        explicitFocus: true,
        isTipOpen: statusTipOpen
      });
      if (statusTipOpen && selected && store.filterForCategory) {
        store.setFilter(store.filterForCategory(selected.category));
      }
      syncSelectedStatusFromStore({ renderBottom: true });
    } else {
      statusTipTask = buildStatusTipTask(snapshot, output);
      setBottomStatus(snapshot.display_error || snapshot.error || snapshot.progress_text || DEFAULT_STATUS_MESSAGE, tone);
    }
    scheduleStatusTipPosition();
    if (statusTipOpen) renderStatusTip();
  }

  // Shared status presentation port. Does not create image outputs, poll jobs,
  // change provider controls or take ownership of a domain's task lifecycle.
  function reportTaskStatus({ task, message, tone = 'info', explicitFocus = false }) {
    const store = ensureStatusStore();
    if (store) {
      const built = buildStatusTipTask(task);
      built.status_tone = tone;
      const category = window.DesktopTaskStatusStore?.classifyCategory?.(built.status, tone) || 'info';
      const identity = window.DesktopTaskStatusStore?.resolveIdentity?.(built) || { key: '' };
      if (isSuppressedByBootOrClear(built, category, identity.key)) {
        return;
      }
      recordRuntimeLiveTaskId(built, category);
      const isExplicit = Boolean(explicitFocus || task?.explicit_focus);
      const selected = store.upsert(built, {
        message: message || built.progress_text || DEFAULT_STATUS_MESSAGE,
        tone,
        explicitFocus: isExplicit,
        isTipOpen: statusTipOpen
      });
      if (statusTipOpen && isExplicit && selected && store.filterForCategory) {
        store.setFilter(store.filterForCategory(selected.category));
      }
      syncSelectedStatusFromStore({ renderBottom: true });
      scheduleStatusTipPosition();
      if (statusTipOpen && transientTimer) renderStatusTip();
      return;
    }
    statusTipTask = buildStatusTipTask(task);
    statusTipTask.status_tone = tone;
    setBottomStatus(message || task?.progress_text || DEFAULT_STATUS_MESSAGE, tone);
    scheduleStatusTipPosition();
    if (statusTipOpen && transientTimer) renderStatusTip();
  }

  function setStatusChipTone(chip, tone = 'ok') {
    if (!chip) return;
    const safeTone = STATUS_TONE_CLASSES.includes(`desk-status-chip--${tone}`) ? tone : 'ok';
    chip.classList.remove(...STATUS_TONE_CLASSES);
    chip.classList.add(`desk-status-chip--${safeTone}`);
    chip.dataset.tone = safeTone;
  }

  function compactText(value) {
    return String(value || '').replace(/\s+/g, ' ').trim();
  }

  function firstStatusLine(value) {
    const line = String(value || '')
      .split(/\r?\n/)
      .map(item => item.trim())
      .find(Boolean) || '';
    return compactText(line);
  }

  function truncateStatusText(value, limit = 180) {
    const text = compactText(value);
    return text.length > limit ? `${text.slice(0, limit - 1)}…` : text;
  }

  function looksLikeRawFailure(value) {
    const text = String(value || '');
    if (!text) return false;
    if (/[\u4e00-\u9fff]/.test(text) && text.length < 120) return false;
    return /(?:Traceback|HTTPSConnectionPool|HTTPConnectionPool|SSLError|SSLEOFError|Max retries exceeded|Exception|RuntimeError|ValueError|TypeError|Error:|_ssl\.c|api\.[A-Za-z0-9.-]+|\/v\d+\/)/i.test(text);
  }

  function summarizeStatusDisplay(value) {
    return statusDisplayInfo(value).text;
  }

  function statusDisplayInfo(value) {
    const text = String(value || '').trim();
    if (!text) return { text: '', rawSummary: false };
    const firstLine = firstStatusLine(text);
    if (!firstLine) return { text: '', rawSummary: false };
    const rawSummary = looksLikeRawFailure(text);
    return {
      text: rawSummary ? truncateStatusText(firstLine, 170) : truncateStatusText(text, 220),
      rawSummary
    };
  }

  function localizeStatusTipText(value) {
    return window.DesktopI18n?.translate?.(value) || value;
  }

  function formatStatusRaw(value) {
    if (value == null || value === '') return '';
    if (typeof value === 'object') {
      try {
        return JSON.stringify(value, null, 2);
      } catch (error) {
        return String(value);
      }
    }
    const text = String(value || '').trim();
    if (!text) return '';
    try {
      const parsed = JSON.parse(text);
      return JSON.stringify(parsed, null, 2);
    } catch (error) {
      return text;
    }
  }

  function readableRoute(value) {
    const route = String(value || '').trim();
    const labels = {
      codex: '本地 Codex',
      mlx_yue: '本地 mlx-Yue',
      chatgpt_pool: '账号池 API',
      third_party_image_api: '第三方 API',
      google_gen: 'Google 生成',
      google_edit: 'Google 编辑',
      google_web: 'Gemini Web',
      google_web_gen: 'Gemini Web 生成',
      google_web_edit: 'Gemini Web 编辑',
      comfy: 'ComfyUI',
      gpt_pool: '账号池 API',
      gpt_pool_fallback: 'GPT 托底',
      gpt_pool_fallback_edit: 'GPT 编辑托底',
      codex_edit: 'Codex 编辑',
      third_party_image_api_edit: '第三方编辑 API',
      chatgpt_pool_editable: '账号池文件 API'
    };
    return labels[route] || route;
  }

  function inferStatusRoute(task = null, output = null) {
    const params = getTaskParams(task);
    const explicitRoute = task?.gpt_provider_route
      || task?.provider_route
      || task?.route
      || params.gpt_provider_route
      || params.provider_route
      || params.route
      || output?.params?.gpt_provider_route
      || output?.params?.provider_route
      || output?.params?.route
      || '';
    if (explicitRoute) return explicitRoute;
    const type = String(task?.type || output?.type || '').toLowerCase();
    const provider = String(task?.provider || output?.provider || '').toLowerCase();
    const joined = `${provider} ${type}`;
    if (joined.includes('google-edit')) return 'google_edit';
    if (joined.includes('google')) return 'google_gen';
    if (joined.includes('third_party') || joined.includes('third-party')) return type.includes('edit') ? 'third_party_image_api_edit' : 'third_party_image_api';
    if (joined.includes('pool') || joined.includes('chatgpt')) return 'chatgpt_pool';
    if (joined.includes('codex') || joined.includes('gpt')) return type.includes('edit') ? 'codex_edit' : 'codex';
    return '';
  }

  function statusTipMetaRows(task = null, output = null) {
    const route = inferStatusRoute(task, output);
    const rows = [
      ['状态', task?.status_label || DesktopState.getStatusLabel(task?.status || output?.status || 'idle')],
      ['节点', task?.node_title || ''],
      ['操作', task?.operation_label || ''],
      ['任务 ID', task?.task_id || output?.taskId || ''],
      ['Run ID', task?.last_run_id || output?.lastRunId || ''],
      ['错误码', task?.error_code || output?.errorCode || ''],
      ['分类', task?.error_category || output?.errorCategory || ''],
      ['线路', readableRoute(route)],
      ['阶段', task?.stage || output?.stage || ''],
      ['用时', task?.elapsed_text || ''],
      ['次数', task?.run_count ? `${task.run_count}` : '']
    ];
    return rows.filter(([, value]) => value !== undefined && value !== null && String(value).trim() !== '');
  }

  function formatStatusTipMetaSummary(rows = [], expanded = false) {
    if (expanded) return localizeStatusTipText('收起');
    const findVal = label => {
      const entry = rows.find(([k]) => k === label);
      return entry ? String(entry[1] ?? '').trim() : '';
    };
    const statusVal = findVal('状态');
    const secondaryVal = findVal('线路') || findVal('分类') || findVal('阶段');
    const countVal = localizeStatusTipText(`${rows.length} 项`);
    const parts = [];
    [statusVal, secondaryVal, countVal].forEach(val => {
      if (val && !parts.includes(val)) parts.push(val);
    });
    return parts.join(' · ');
  }

  function syncStatusTipMetaToggle(rows = []) {
    if (!Array.isArray(rows) || !rows.length) {
      if (els.deskStatusTipMetaSection) els.deskStatusTipMetaSection.hidden = true;
      if (els.deskStatusTipMeta) els.deskStatusTipMeta.hidden = true;
      return;
    }
    if (els.deskStatusTipMetaSection) {
      els.deskStatusTipMetaSection.hidden = false;
      els.deskStatusTipMetaSection.dataset.collapsed = String(!statusTipMetaExpanded);
    }
    els.deskStatusTipMetaToggle?.setAttribute?.('aria-expanded', String(statusTipMetaExpanded));
    if (els.deskStatusTipMetaSummary) {
      els.deskStatusTipMetaSummary.textContent = formatStatusTipMetaSummary(rows, statusTipMetaExpanded);
    }
    if (els.deskStatusTipMeta) {
      els.deskStatusTipMeta.hidden = !statusTipMetaExpanded;
    }
  }

  function getStatusTipTask() {
    return statusTipTask || buildStatusTipTask({ status: 'idle', progress_text: DEFAULT_STATUS_MESSAGE });
  }

  function buildStatusTipTask(task = null, output = null) {
    const source = task && typeof task === 'object' ? task : {};
    const hasSourceTaskId = Object.prototype.hasOwnProperty.call(source, 'task_id') || Object.prototype.hasOwnProperty.call(source, 'taskId');
    const sourceTaskId = Object.prototype.hasOwnProperty.call(source, 'task_id') ? source.task_id : source.taskId;
    const outputTaskId = output?.taskId ?? output?.task_id;
    // Never stitch an explicit new/empty task ID onto a previous task's data.
    const liveOutput = output && (!hasSourceTaskId || (sourceTaskId && sourceTaskId === outputTaskId)) ? output : {};
    const sourceValue = (snakeName, camelName, fallback = '') => {
      if (Object.prototype.hasOwnProperty.call(source, snakeName)) return source[snakeName];
      if (camelName && Object.prototype.hasOwnProperty.call(source, camelName)) return source[camelName];
      return fallback;
    };
    return {
      ...source,
      task_id: sourceValue('task_id', 'taskId', liveOutput?.taskId || liveOutput?.task_id || ''),
      status: sourceValue('status', '', liveOutput?.status || 'idle'),
      stage: sourceValue('stage', '', liveOutput?.stage || ''),
      progress_text: sourceValue('progress_text', 'message', liveOutput?.progressText || ''),
      progress: sourceValue('progress', 'progressPercent', liveOutput?.progress || 0),
      error: sourceValue('error', '', liveOutput?.error || ''),
      display_error: sourceValue('display_error', 'displayError', liveOutput?.displayError || ''),
      raw_error: sourceValue('raw_error', 'rawError', liveOutput?.rawError || ''),
      error_code: sourceValue('error_code', 'errorCode', liveOutput?.errorCode || ''),
      error_category: sourceValue('error_category', 'errorCategory', liveOutput?.errorCategory || ''),
      last_run_id: sourceValue('last_run_id', 'lastRunId', liveOutput?.lastRunId || ''),
      run_count: sourceValue('run_count', 'runCount', liveOutput?.runCount || 0),
      type: sourceValue('type', '', liveOutput?.type || ''),
      provider: sourceValue('provider', '', liveOutput?.provider || ''),
      params: { ...getTaskParams(Object.prototype.hasOwnProperty.call(source, 'params') ? source : liveOutput) }
    };
  }

  // One horizontal dock for both the footer label and its task details. The
  // expanded history is a DOM layout anchor, not a dependency on history state.
  function calculateStatusDock({ statusLeft, statusRight, historyLeft, preferredWidth }) {
    const right = Math.max(statusLeft, Math.min(statusRight, historyLeft ?? statusRight));
    const available = right - statusLeft;
    // Keep a small scrollable indicator area even in a narrow desktop window.
    const width = Math.min(preferredWidth, available, Math.max(72, available - 56));
    return { left: right - width, right, width, trailing: statusRight - right };
  }

  function updateStatusTipPosition() {
    const panel = els.deskStatusTip;
    const trigger = els.deskStatusMessage;
    if (!panel || !trigger) return;
    const viewportPadding = 10;
    const status = els.deskStatusBarStatus;
    const statusRect = status?.getBoundingClientRect();
    const history = els.deskHistoryPanel;
    const historyRect = history?.getBoundingClientRect();
    const historyVisible = history && !history.hidden && !history.classList.contains('is-collapsed')
      && historyRect.width > 0 && historyRect.height > 0
      && historyRect.left < window.innerWidth && historyRect.right > 0;
    const extended = Boolean(statusTipTask?.raw_detail);
    const hasMultipleTasks = Boolean(statusStore && statusStore.counts().total > 1);
    const bounds = {
      statusLeft: statusRect?.left ?? viewportPadding,
      statusRight: statusRect?.right ?? window.innerWidth - viewportPadding,
      historyLeft: historyVisible ? historyRect.left : null
    };
    const footerDock = calculateStatusDock({
      ...bounds,
      preferredWidth: (extended || hasMultipleTasks) ? 400 : 280
    });
    const panelDock = hasMultipleTasks
      ? calculateStatusDock({ ...bounds, preferredWidth: 660 })
      : footerDock;
    status?.style.setProperty('--desk-status-dock-width', `${footerDock.width}px`);
    status?.style.setProperty('--desk-status-dock-trailing', `${footerDock.trailing}px`);
    panel.dataset.extended = String(extended);
    panel.dataset.multi = String(hasMultipleTasks);
    panel.dataset.layout = (hasMultipleTasks && panelDock.width < 540) ? 'compact' : 'split';
    panel.style.width = `${panelDock.width}px`;
    panel.style.left = `${panelDock.left}px`;
    panel.style.right = 'auto';
    if (!panel.hidden) {
      const rect = trigger.getBoundingClientRect();
      panel.style.bottom = `${Math.max(viewportPadding, window.innerHeight - rect.top + 10)}px`;
    }
  }

  function scheduleStatusTipPosition() {
    if (statusDockFrame !== null) return;
    statusDockFrame = window.requestAnimationFrame(() => {
      statusDockFrame = null;
      updateStatusTipPosition();
    });
  }

  function bindStatusDockLayout() {
    if (statusDockFrame != null) window.cancelAnimationFrame(statusDockFrame);
    statusDockFrame = null;
    statusDockResizeObserver?.disconnect();
    statusDockHistoryObserver?.disconnect();
    window.removeEventListener('resize', scheduleStatusTipPosition);
    window.addEventListener('resize', scheduleStatusTipPosition);
    if (window.ResizeObserver) {
      statusDockResizeObserver = new window.ResizeObserver(scheduleStatusTipPosition);
      [els.deskStatusBarStatus, els.deskHistoryPanel].filter(Boolean)
        .forEach(element => statusDockResizeObserver.observe(element));
    }
    if (window.MutationObserver && els.deskHistoryPanel) {
      statusDockHistoryObserver = new window.MutationObserver(scheduleStatusTipPosition);
      statusDockHistoryObserver.observe(els.deskHistoryPanel, { attributes: true, attributeFilter: ['class', 'hidden'] });
    }
    scheduleStatusTipPosition();
  }

  function formatEventClock(epochSeconds) {
    const ts = Number(epochSeconds || 0);
    if (!ts) return '';
    const date = new Date(ts > 1e12 ? ts : ts * 1000);
    if (Number.isNaN(date.getTime())) return '';
    const pad = n => String(n).padStart(2, '0');
    return `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
  }

  function formatGenerationEventsSection(events) {
    if (!Array.isArray(events) || !events.length) return '';
    const lines = events.slice(-24).map(evt => {
      const clock = formatEventClock(evt?.created_at);
      const stage = evt?.stage ? `[${evt.stage}] ` : '';
      const msg = compactText(evt?.message || evt?.event_type || '');
      return `${clock ? `[${clock}] ` : ''}${stage}${msg}`.trim();
    }).filter(Boolean);
    return lines.length ? `事件时间线 (${events.length} 条)：\n${lines.join('\n')}` : '';
  }

  function maybeLoadGenerationEvents(task) {
    const runId = String(task?.last_run_id || '').trim();
    const getEventsFn = window.DesktopApi?.getGenerationEvents;
    if (!statusTipOpen || !runId || typeof getEventsFn !== 'function') return '';
    const cached = generationEventsCache.get(runId);
    const isTerminal = !DesktopState.isInFlight(task?.status);
    const stale = !cached || (!cached.terminal && (Date.now() - cached.fetchedAt > 3000));
    if (stale && !generationEventsInflight.has(runId)) {
      const expectedKey = currentStatusKey();
      generationEventsInflight.add(runId);
      Promise.resolve(getEventsFn(runId, { limit: 50 }))
        .then(payload => {
          const items = Array.isArray(payload?.events) ? payload.events : [];
          generationEventsCache.set(runId, {
            events: items,
            terminal: isTerminal,
            fetchedAt: Date.now()
          });
          if (statusTipOpen && (currentStatusKey() === expectedKey || statusTipTask?.last_run_id === runId)) {
            renderStatusTip();
          }
        })
        .catch(() => {})
        .finally(() => {
          generationEventsInflight.delete(runId);
        });
    }
    return cached ? formatGenerationEventsSection(cached.events) : '';
  }

  const MONO_META_LABELS = new Set(['任务 ID', 'Run ID', '错误码', '分类', '阶段']);

  function switchStatusTipFilter(nextFilter) {
    const store = statusStore;
    if (!store) return;
    const normalized = store.setFilter(nextFilter);
    const items = store.list(normalized);
    if (items.length > 0) {
      const selected = store.getSelected();
      const target = (selected && store.isPinned?.() && items.some(item => item.key === selected.key))
        ? selected
        : items[0];
      store.select(target.key, { pin: true });
      syncSelectedStatusFromStore({ renderBottom: true });
    }
    renderStatusTip();
  }

  function renderStatusTipEmptyDetail(activeFilter, storeCounts = {}) {
    const titleByFilter = {
      active: '运行中的任务',
      failed: '失败的任务',
      history: '历史任务'
    };
    const subtitleByFilter = {
      active: '当前无进行中的后台任务',
      failed: '暂无异常或失败记录',
      history: '暂无已完成的历史记录'
    };
    const bodyByFilter = {
      active: '画布中触发生成、编辑或推理后，实时进度与日志会显示在这里。',
      failed: '所有任务运行正常，暂时没有需要处理的失败记录。',
      history: '已完成、已保存或已取消的任务记录会归档在这里。'
    };
    if (els.deskStatusTipTitle) els.deskStatusTipTitle.textContent = titleByFilter[activeFilter] || '任务状态';
    if (els.deskStatusTipSubtitle) els.deskStatusTipSubtitle.textContent = subtitleByFilter[activeFilter] || '';
    if (els.deskStatusTipDetailEmpty) {
      const actions = [];
      if (activeFilter !== 'active' && (storeCounts.active || 0) > 0) {
        actions.push(`<button type="button" data-status-jump="active">查看运行 (${storeCounts.active})</button>`);
      }
      if (activeFilter !== 'failed' && (storeCounts.failed || 0) > 0) {
        actions.push(`<button type="button" data-status-jump="failed">查看失败 (${storeCounts.failed})</button>`);
      }
      if (activeFilter !== 'history' && (storeCounts.history || 0) > 0) {
        actions.push(`<button type="button" data-status-jump="history">查看历史 (${storeCounts.history})</button>`);
      }
      els.deskStatusTipDetailEmpty.innerHTML = ''
        + `<strong>${escapeHtml(subtitleByFilter[activeFilter] || '暂无任务')}</strong>`
        + `<p>${escapeHtml(bodyByFilter[activeFilter] || '')}</p>`
        + (actions.length ? `<div class="desk-status-tip__empty-actions">${actions.join('')}</div>` : '');
      els.deskStatusTipDetailEmpty.hidden = false;
    }
  }

  function renderStatusTipTasks(selectedKey) {
    const container = els.deskStatusTipTasks;
    const store = statusStore;
    if (!container || !store) {
      if (container) container.hidden = true;
      return;
    }
    const summary = store.counts();
    const showList = summary.total > 1;
    container.hidden = !showList;
    if (!showList) return;
    const activeFilter = store.getFilter();
    if (els.deskStatusTipFilters) {
      const countsByFilter = { active: summary.active, failed: summary.failed, history: summary.history };
      const labelsByFilter = { active: '运行', failed: '失败', history: '历史' };
      const ariaLabelsByFilter = { active: '运行中的任务', failed: '失败的任务', history: '历史任务' };
      els.deskStatusTipFilters.querySelectorAll?.('[data-status-filter]')?.forEach(button => {
        const key = button.dataset.statusFilter || 'active';
        const isCurrent = key === activeFilter;
        button.classList?.toggle?.('is-active', isCurrent);
        button.setAttribute?.('aria-selected', isCurrent ? 'true' : 'false');
        button.setAttribute?.('title', `${ariaLabelsByFilter[key] || labelsByFilter[key] || key} (${countsByFilter[key] ?? 0})`);
        button.textContent = `${labelsByFilter[key] || key} ${countsByFilter[key] ?? 0}`;
      });
    }
    const clearConfig = activeFilter === 'failed' && summary.failed > 0
      ? `清理失败 (${summary.failed})`
      : (activeFilter === 'history' && summary.history > 0 ? `清空历史 (${summary.history})` : '');
    if (els.deskStatusTipTasksFoot) {
      els.deskStatusTipTasksFoot.hidden = !clearConfig;
    }
    if (els.deskStatusTipClearDone) {
      els.deskStatusTipClearDone.hidden = !clearConfig;
      if (clearConfig) els.deskStatusTipClearDone.textContent = clearConfig;
    }
    if (els.deskStatusTipTaskList) {
      const items = store.list(activeFilter);
      if (!items.length) {
        const emptyText = activeFilter === 'active'
          ? '暂无运行中的任务'
          : (activeFilter === 'failed' ? '暂无失败任务' : '暂无历史任务');
        els.deskStatusTipTaskList.innerHTML = `<div class="desk-status-tip__task-empty">${emptyText}</div>`;
        return;
      }
      els.deskStatusTipTaskList.innerHTML = items.map(item => {
        const taskItem = item.task || {};
        const isSelected = item.key === selectedKey;
        const title = taskItem.node_title
          || taskItem.detail_title
          || readableRoute(inferStatusRoute(taskItem))
          || item.taskId
          || '任务';
        const pct = Number(taskItem.progress || 0);
        const hasProgress = item.category === 'busy' && Number.isFinite(pct) && pct > 0 && pct < 100;
        const explicitStatusLabel = compactText(taskItem.status_label || '');
        const badge = hasProgress
          ? `${Math.round(pct)}%`
          : (explicitStatusLabel && explicitStatusLabel.length <= 8
            ? explicitStatusLabel
            : DesktopState.getStatusLabel(taskItem.status || 'idle'));
        const summaryLine = compactText(item.message || taskItem.progress_text || DEFAULT_STATUS_MESSAGE);
        const progressAttrs = hasProgress
          ? ` data-progress="${Math.round(pct)}" style="--task-progress:${Math.max(0.04, Math.min(1, pct / 100)).toFixed(3)}"`
          : '';
        return `<button type="button" class="desk-status-tip__task-item${isSelected ? ' is-selected' : ''}" role="option" aria-selected="${isSelected ? 'true' : 'false'}" data-task-key="${escapeHtml(item.key)}" data-category="${escapeHtml(item.category)}"${progressAttrs}>`
          + `<i class="desk-status-tip__task-dot" aria-hidden="true"></i>`
          + `<span class="desk-status-tip__task-title">${escapeHtml(title)}</span>`
          + `<span class="desk-status-tip__task-badge">${escapeHtml(badge)}</span>`
          + `<span class="desk-status-tip__task-summary">${escapeHtml(summaryLine)}</span>`
          + `</button>`;
      }).join('');
    }
  }

  function renderStatusTip() {
    const panel = els.deskStatusTip;
    if (!panel) return;
    const storeCounts = statusStore?.counts?.() || null;
    const isMulti = Boolean(storeCounts && storeCounts.total > 1);
    const activeFilter = statusStore?.getFilter?.() || 'active';
    const filteredItems = (isMulti && statusStore) ? statusStore.list(activeFilter) : [];
    let selectedItem = statusStore?.getSelected() || null;
    if (isMulti && filteredItems.length > 0 && (!selectedItem || !filteredItems.some(item => item.key === selectedItem.key))) {
      statusStore.select(filteredItems[0].key, { pin: false });
      syncSelectedStatusFromStore({ renderBottom: false });
      selectedItem = statusStore.getSelected() || null;
    }
    const isEmptyFilterView = isMulti && filteredItems.length === 0;
    const task = getStatusTipTask();
    panel.dataset.extended = String(Boolean(!isEmptyFilterView && task?.raw_detail));
    panel.dataset.multi = String(isMulti);
    panel.dataset.emptyView = String(isEmptyFilterView);
    panel.dataset.hasError = String(Boolean(storeCounts && storeCounts.failed > 0));
    renderStatusTipTasks(selectedItem?.key || '');
    if (els.deskStatusTipCount) {
      if (isMulti && (storeCounts.active > 0 || storeCounts.failed > 0)) {
        const parts = [];
        if (storeCounts.active > 0) parts.push(`运行 ${storeCounts.active}`);
        if (storeCounts.failed > 0) parts.push(`失败 ${storeCounts.failed}`);
        els.deskStatusTipCount.textContent = parts.join(' · ');
        els.deskStatusTipCount.hidden = false;
      } else {
        els.deskStatusTipCount.textContent = '';
        els.deskStatusTipCount.hidden = true;
      }
    }
    if (isEmptyFilterView) {
      renderStatusTipEmptyDetail(activeFilter, storeCounts || {});
      statusTipRawText = '';
      if (els.deskStatusTipMetaSection) {
        els.deskStatusTipMetaSection.hidden = true;
      }
      if (els.deskStatusTipMeta) {
        els.deskStatusTipMeta.hidden = true;
      }
      if (els.deskStatusTipLocateBtn) {
        els.deskStatusTipLocateBtn.hidden = true;
        els.deskStatusTipLocateBtn.dataset.nodeId = '';
      }
      if (els.deskStatusTipReauthBtn) {
        els.deskStatusTipReauthBtn.hidden = true;
      }
      resetStatusTipCopyButton();
      panel.dataset.tone = 'info';
      scheduleStatusTipPosition();
      return;
    }
    if (els.deskStatusTipDetailEmpty) {
      els.deskStatusTipDetailEmpty.hidden = true;
    }
    const status = String(task?.status || 'idle');
    const displaySource = task?.display_error
      || task?.progress_text
      || task?.message
      || task?.error
      || DEFAULT_STATUS_MESSAGE;
    const displayInfo = statusDisplayInfo(displaySource);
    const displayMessage = displayInfo.text;
    const baseRaw = formatStatusRaw(
      task?.raw_detail
      || task?.raw_error
      || task?.rawError
      || task?.error
      || task?.progress_text
      || ''
    );
    const timelineSection = maybeLoadGenerationEvents(task);
    const rawCombined = [baseRaw, timelineSection].filter(Boolean).join('\n\n');
    statusTipRawText = [
      displayMessage ? `用户可读信息：${displayMessage}` : '',
      rawCombined ? `原始返回信息：\n${rawCombined}` : '',
      task?.error_code ? `错误码：${task.error_code}` : '',
      task?.error_category ? `错误分类：${task.error_category}` : '',
      task?.task_id ? `task_id：${task.task_id}` : '',
      task?.last_run_id ? `run_id：${task.last_run_id}` : ''
    ].filter(Boolean).join('\n\n');
    if (els.deskStatusTipTitle) els.deskStatusTipTitle.textContent = task?.detail_title || (DesktopState.isFailure(status) ? '生成失败详情' : '任务状态详情');
    if (els.deskStatusTipSubtitle) els.deskStatusTipSubtitle.textContent = task?.task_id ? `#${task.task_id}` : '当前任务';
    if (els.deskStatusTipDisplay) {
      els.deskStatusTipDisplay.textContent = displayMessage || DEFAULT_STATUS_MESSAGE;
      els.deskStatusTipDisplay.closest('.desk-status-tip__summary')?.classList.toggle('is-raw-summary', displayInfo.rawSummary);
    }
    if (els.deskStatusTipRaw) els.deskStatusTipRaw.textContent = rawCombined || '暂无原始返回信息';
    if (els.deskStatusTipLocateBtn) {
      const targetNodeId = String(task?.node_id || '').trim();
      const canLocate = Boolean(
        targetNodeId
        && DesktopState.state?.canvas?.nodes?.[targetNodeId]
        && typeof window.DesktopCanvas?.selectNode === 'function'
      );
      els.deskStatusTipLocateBtn.hidden = !canLocate;
      els.deskStatusTipLocateBtn.dataset.nodeId = canLocate ? targetNodeId : '';
    }
    if (els.deskStatusTipReauthBtn) {
      const errorCode = String(task?.error_code || '');
      const needsWebReauth = DesktopState.isFailure(status) && (
        errorCode === 'web_auth_expired'
        || /Web 登录态已失效|未找到已登录的 Gemini/.test(`${displaySource} ${rawCombined}`)
      );
      els.deskStatusTipReauthBtn.hidden = !needsWebReauth;
    }
    const metaRows = statusTipMetaRows(task);
    if (els.deskStatusTipMeta) {
      els.deskStatusTipMeta.innerHTML = metaRows
        .map(([label, value]) => {
          const text = String(value);
          const monoClass = MONO_META_LABELS.has(label) ? ' class="is-mono"' : '';
          return `<div><dt>${escapeHtml(label)}</dt><dd${monoClass} title="${escapeHtml(text)}">${escapeHtml(text)}</dd></div>`;
        })
        .join('');
    }
    syncStatusTipMetaToggle(metaRows);
    resetStatusTipCopyButton();
    panel.dataset.tone = task?.status_tone || (DesktopState.isFailure(status) ? 'error' : (DesktopState.isSuccess(status) ? 'success' : (DesktopState.isInFlight(status) ? 'busy' : 'info')));
    scheduleStatusTipPosition();
  }

  function openStatusTip() {
    const panel = els.deskStatusTip;
    if (!panel) return;
    if (statusStore) {
      const openFilter = statusStore.resolveOpenFilter?.() || 'active';
      statusStore.setFilter(openFilter);
      const openItems = statusStore.list(openFilter);
      const selected = statusStore.getSelected();
      if (openItems.length && (!selected || !openItems.some(item => item.key === selected.key))) {
        statusStore.select(openItems[0].key, { pin: false });
      }
    }
    statusStore?.markSelectedRead();
    syncSelectedStatusFromStore({ renderBottom: true });
    statusTipOpen = true;
    panel.hidden = false;
    els.deskStatusMessage?.setAttribute('aria-expanded', 'true');
    renderStatusTip();
    updateStatusTipPosition();
  }

  function closeStatusTip() {
    const panel = els.deskStatusTip;
    statusTipOpen = false;
    statusStore?.clearPin();
    if (panel) panel.hidden = true;
    els.deskStatusMessage?.setAttribute('aria-expanded', 'false');
  }

  function toggleStatusTip() {
    if (statusTipOpen) closeStatusTip();
    else openStatusTip();
  }

  function setStatusTipCopyState(state) {
    const button = els.deskStatusTipCopy;
    if (!button) return;
    if (!button.dataset.defaultLabel) button.dataset.defaultLabel = STATUS_COPY_LABEL;
    if (statusTipCopyTimer) {
      window.clearTimeout(statusTipCopyTimer);
      statusTipCopyTimer = null;
    }
    button.classList.toggle('is-copied', state === 'copied');
    button.classList.toggle('is-copy-error', state === 'error');
    button.textContent = state === 'copied'
      ? localizeStatusTipText('已复制')
      : state === 'error'
        ? localizeStatusTipText('复制失败')
        : localizeStatusTipText(button.dataset.defaultLabel || STATUS_COPY_LABEL);
    if (state === 'copied' || state === 'error') {
      statusTipCopyTimer = window.setTimeout(() => resetStatusTipCopyButton(), 1600);
    }
  }

  function resetStatusTipCopyButton() {
    const button = els.deskStatusTipCopy;
    if (!button) return;
    if (statusTipCopyTimer) {
      window.clearTimeout(statusTipCopyTimer);
      statusTipCopyTimer = null;
    }
    button.classList.remove('is-copied', 'is-copy-error');
    button.textContent = localizeStatusTipText(button.dataset.defaultLabel || STATUS_COPY_LABEL);
  }

  function setSidecarStatus(text, tone = 'checking', title = '') {
    const chip = els.deskSidecarStatus;
    if (!chip) return;
    setStatusChipTone(chip, tone);
    chip.textContent = text || '账号池 未知';
    chip.title = title || chip.textContent;
  }

  // Codex -> account-pool fallback only runs when the pool is enabled, online and has an account.
  function setFallbackStatus(text, tone, title = '') {
    const chip = els.deskFallbackStatus;
    if (!chip) return;
    setStatusChipTone(chip, tone);
    chip.textContent = text;
    chip.title = title || text;
  }

  // Loading the page proves the service was up; afterwards only a request that got no HTTP
  // response at all means it went away. Any HTTP status, 401 included, still means online.
  function setServiceStatus(online) {
    const chip = els.deskServiceStatus;
    if (!chip) return;
    serviceLiveDot ||= chip.querySelector('.desk-live-dot');
    const port = window.location.port || (window.location.protocol === 'https:' ? '443' : '80');
    chip.classList.toggle('desk-status-chip--service', online);
    setStatusChipTone(chip, online ? 'ok' : 'error');
    chip.replaceChildren(...(online && serviceLiveDot ? [serviceLiveDot] : []), `服务 ${port} ${online ? '在线' : '离线'}`);
    chip.title = online ? `本地服务 ${port} 在线` : `无法连接本地服务 ${port}，请确认服务仍在运行`;
  }

  function isNetworkFailure(error) {
    return Boolean(error?.isProxyError) || error?.name === 'TypeError';
  }

  function statusParamEnabled(params, camelName, snakeName, fallbackSelector, fallback = true) {
    if (params && Object.prototype.hasOwnProperty.call(params, camelName)) return params[camelName] !== false;
    if (params && Object.prototype.hasOwnProperty.call(params, snakeName)) return params[snakeName] !== false;
    const fallbackInput = document.querySelector(fallbackSelector);
    return fallbackInput ? Boolean(fallbackInput.checked) : fallback;
  }

  function globalOutputControlParams(params = {}) {
    const source = params && typeof params === 'object' ? params : {};
    const output = DesktopState.state.output || {};
    const hasGlobalArchive = Object.prototype.hasOwnProperty.call(output, 'archiveEnabled');
    const hasGlobalTelegram = Object.prototype.hasOwnProperty.call(output, 'telegramEnabled');
    return {
      ...source,
      archiveEnabled: hasGlobalArchive
        ? output.archiveEnabled !== false
        : statusParamEnabled(source, 'archiveEnabled', 'archive_enabled', '#deskArchiveToggle', true),
      telegramEnabled: hasGlobalTelegram
        ? output.telegramEnabled !== false
        : statusParamEnabled(source, 'telegramEnabled', 'telegram_enabled', '#deskTelegramToggle', true)
    };
  }

  function renderOutputStatusChips(params = {}, status = '', output = null) {
    const chipOutput = output && typeof output === 'object' ? output : getOutputState();
    const normalizedStatus = String(status || '').toLowerCase();
    const controls = globalOutputControlParams(params);
    const archiveEnabled = controls.archiveEnabled !== false;
    const telegramEnabled = controls.telegramEnabled !== false;
    if (els.deskArchiveStatus) {
      els.deskArchiveStatus.textContent = archiveEnabled ? '归档开启' : '归档关闭';
      setStatusChipTone(els.deskArchiveStatus, archiveEnabled ? 'ok' : 'warn');
      els.deskArchiveStatus.title = archiveEnabled ? '结果会保存到归档目录' : '当前任务关闭归档';
    }
    if (els.deskTelegramStatus) {
      const telegramFailed = normalizedStatus === 'telegram_failed';
      els.deskTelegramStatus.textContent = telegramFailed ? DesktopState.getStatusLabel('telegram_failed') : (telegramEnabled ? 'Telegram 开启' : 'Telegram 关闭');
      setStatusChipTone(els.deskTelegramStatus, telegramFailed ? 'warn' : (telegramEnabled ? 'ok' : 'warn'));
      els.deskTelegramStatus.title = telegramFailed
        ? (chipOutput.displayError || chipOutput.error || chipOutput.progressText || '结果已生成，尚未发送到 Telegram。点击查看详情。')
        : (telegramEnabled ? '结果会发送到 Telegram' : '当前任务关闭 Telegram 发送');
    }
  }

  function getLiveOutputControlParams(params = {}) {
    const source = params && typeof params === 'object' ? params : {};
    return globalOutputControlParams(source);
  }

  function refreshOutputConfigStatus(resultNodeId = DEFAULT_RESULT_NODE_ID, params = null, options = {}) {
    const output = getOutputState(resultNodeId);
    const status = output.status || DesktopState.state.output.status || 'idle';
    const liveParams = getLiveOutputControlParams(params || output.params || {});
    if (options.updateBottom !== false) renderOutputStatusChips(liveParams, status);
    renderPills({ status, params: liveParams }, resultNodeId);
  }

  function renderSidecarStatus(payload) {
    const pool = payload?.chatgpt_pool || payload || {};
    const stats = pool.stats || {};
    const active = Number(stats.active || 0);
    const available = Number(stats.available ?? active);
    const inflight = Number(stats.inflight || 0);
    const limited = Number(stats.limited || 0);
    const abnormal = Number(stats.abnormal || 0);
    const total = Number(stats.total || 0);
    if (!pool.enabled) {
      setSidecarStatus('账号池 未启用', 'warn', 'ChatGPT account-pool sidecar is disabled');
      setFallbackStatus('GPT 托底 未启用', 'warn', '账号池未启用，本地 Codex 失败时不会托底');
      return;
    }
    if (pool.online) {
      const countText = total > 0 ? ` ${available}/${total}` : '';
      const busyText = inflight > 0 ? ` · 忙 ${inflight}` : '';
      const issueText = limited || abnormal ? ` · 限流/异常 ${limited}/${abnormal}` : '';
      const tone = available > 0 ? 'ok' : 'warn';
      setSidecarStatus(
        `账号池 在线${countText}${busyText}`,
        tone,
        `Sidecar online${total ? `, available ${available}/${total}` : ''}${busyText}${issueText}`
      );
      if (available > 0) {
        setFallbackStatus('GPT 托底 可用', 'ok', `本地 Codex 失败时切到账号池托底（可用账号 ${available}${total ? `/${total}` : ''}）`);
      } else {
        setFallbackStatus('GPT 托底 无可用账号', 'warn', `账号池在线但没有可用账号${issueText}，本地 Codex 失败时无法托底`);
      }
      return;
    }
    setSidecarStatus('账号池 离线', 'error', pool.health_error || 'Sidecar health check failed');
    setFallbackStatus('GPT 托底 不可用', 'error', '账号池离线，本地 Codex 失败时无法托底');
  }

  async function refreshSidecarStatus() {
    if (!window.DesktopApi?.getChatgptPoolStatus) {
      setSidecarStatus('账号池 未加载', 'warn');
      setFallbackStatus('GPT 托底 未知', 'warn', '账号池状态接口未加载');
      return;
    }
    try {
      const payload = await window.DesktopApi.getChatgptPoolStatus();
      setServiceStatus(true);
      renderSidecarStatus(payload);
    } catch (error) {
      const networkFailure = isNetworkFailure(error);
      setServiceStatus(!networkFailure);
      // Before sign-in the status call is refused; the pool itself is not known to be offline.
      if (!networkFailure && window.isMiniappAuthReady?.() === false) {
        setSidecarStatus('账号池 未验证', 'checking', '输入访问密码后读取账号池状态');
      } else {
        setSidecarStatus('账号池 离线', 'error', error?.message || '账号池状态读取失败');
      }
      setFallbackStatus('GPT 托底 未知', 'warn', '无法读取账号池状态，本地 Codex 失败时能否托底未知');
    }
  }

  function startSidecarStatusPolling() {
    if (sidecarStatusTimer) window.clearInterval(sidecarStatusTimer);
    else window.addEventListener('miniapp:auth-state-change', event => {
      if (event.detail?.authenticated) refreshSidecarStatus();
    });
    refreshSidecarStatus();
    sidecarStatusTimer = window.setInterval(refreshSidecarStatus, 30000);
  }

  function setProgress(percent, resultNodeId = DEFAULT_RESULT_NODE_ID) {
    const resultEls = getResultEls(resultNodeId);
    const safePercent = Math.max(0, Math.min(100, Number(percent) || 0));
    if (resultEls.progressBar) {
      resultEls.progressBar.style.width = `${safePercent}%`;
      resultEls.progressBar.parentElement?.style.setProperty('--progress-percent', `${safePercent}%`);
    }
    const progressPercentValue = resultEls.progressPercent?.querySelector?.('[data-progress-percent-value]') || resultEls.progressPercent;
    if (progressPercentValue) progressPercentValue.textContent = `${safePercent}%`;
  }

  function setProgressVisibility(visible, resultNodeId = DEFAULT_RESULT_NODE_ID) {
    const resultEls = getResultEls(resultNodeId);
    const resultNode = getResultNode(resultNodeId);
    const overlay = resultNode?.classList?.contains('desk-node--input') ? els.deskProgressFloat : null;
    if (!resultEls.progressWrap && !overlay) return;
    if (overlay) {
      if (visible) {
        window.DesktopCanvas?.updateInputProgressOverlay?.(resultNodeId);
        overlay.dataset.resultNodeId = resultNodeId;
        overlay.classList.add('is-visible');
        overlay.setAttribute('aria-hidden', 'false');
      } else if (!overlay.dataset.resultNodeId || overlay.dataset.resultNodeId === resultNodeId) {
        overlay.classList.remove('is-visible');
        overlay.setAttribute('aria-hidden', 'true');
      }
    } else {
      resultEls.progressWrap.classList.toggle('is-visible', Boolean(visible));
      resultEls.progressWrap.setAttribute('aria-hidden', visible ? 'false' : 'true');
    }
  }

  function getProgressStartTime(task, output) {
    const startedAt = Number(task?.started_at || output?.startedAt || output?.started_at || 0);
    if (Number.isFinite(startedAt) && startedAt > 0) return startedAt * (startedAt < 1e12 ? 1000 : 1);
    const heartbeatAt = Number(task?.heartbeat_at || output?.heartbeatAt || 0);
    if (Number.isFinite(heartbeatAt) && heartbeatAt > 0) return heartbeatAt * (heartbeatAt < 1e12 ? 1000 : 1);
    const updatedAt = Number(task?.updated_at || task?.created_at || output?.updatedAt || 0);
    if (Number.isFinite(updatedAt) && updatedAt > 0) return updatedAt * (updatedAt < 1e12 ? 1000 : 1);
    return Date.now();
  }

  function formatElapsed(ms) {
    const totalSeconds = Math.max(0, Math.floor(ms / 1000));
    const hours = Math.floor(totalSeconds / 3600);
    const minutesPart = Math.floor((totalSeconds % 3600) / 60);
    const seconds = totalSeconds % 60;
    if (hours > 0) {
      return `${String(hours).padStart(2, '0')}:${String(minutesPart).padStart(2, '0')}:${String(seconds).padStart(2, '0')}`;
    }
    const minutesOnly = Math.floor(totalSeconds / 60);
    return `${String(minutesOnly).padStart(2, '0')}:${String(seconds).padStart(2, '0')}`;
  }

  function toEpochMs(value) {
    const numeric = Number(value || 0);
    if (!Number.isFinite(numeric) || numeric <= 0) return 0;
    return numeric < 1e12 ? numeric * 1000 : numeric;
  }

  function updateProgressTimer(resultNodeId = progressTimerResultNodeId || DEFAULT_RESULT_NODE_ID) {
    const output = getOutputState(resultNodeId);
    const task = {
      started_at: output.startedAt,
      heartbeat_at: output.heartbeatAt,
      created_at: output.createdAt
    };
    const resultEls = getResultEls(resultNodeId);
    if (!resultEls.progressTimer) return;
    if (!DesktopState.isInFlight(output.status)) {
      const startedMs = toEpochMs(output.startedAt || output.createdAt);
      const finishedMs = toEpochMs(output.finishedAt || output.heartbeatAt || output.createdAt);
      resultEls.progressTimer.textContent = startedMs && finishedMs
        ? formatElapsed(Math.max(0, finishedMs - startedMs))
        : '00:00';
      return;
    }
    const startTime = getProgressStartTime(task, output);
    resultEls.progressTimer.textContent = formatElapsed(Date.now() - startTime);
  }

  function startProgressTimer(resultNodeId = DEFAULT_RESULT_NODE_ID) {
    progressTimerResultNodeId = resultNodeId || DEFAULT_RESULT_NODE_ID;
    if (progressTimerId) window.clearInterval(progressTimerId);
    updateProgressTimer(progressTimerResultNodeId);
    progressTimerId = window.setInterval(() => updateProgressTimer(progressTimerResultNodeId), 1000);
  }

  function stopProgressTimer(resultNodeId = '') {
    if (resultNodeId && progressTimerResultNodeId !== resultNodeId) return;
    if (!progressTimerId) return;
    window.clearInterval(progressTimerId);
    progressTimerId = null;
  }

  function getPrimaryItem(resultNodeId = DEFAULT_RESULT_NODE_ID) {
    const { state } = DesktopState;
    const output = getOutputState(resultNodeId);
    return {
      task_id: output.taskId || state.selectedTaskId,
      primaryFile: output.primaryFile,
      result_file: output.primaryFile,
      output_file: output.primaryFile,
      image_paths: output.imagePaths,
      imagePaths: output.imagePaths,
      type: output.type || state.provider,
      prompt: output.prompt || state.prompt
    };
  }

  function getExportFiles(resultNodeId = DEFAULT_RESULT_NODE_ID) {
    const output = getOutputState(resultNodeId);
    if (window.DesktopFileResults?.isFileResultNode?.(resultNodeId)) {
      const primary = output.fileManifest?.primary?.relative_path || output.params?.file_manifest?.primary?.relative_path || output.primaryFile;
      return primary ? [primary] : [];
    }
    const files = Array.isArray(output.files) ? output.files.filter(Boolean) : [];
    if (files.length) {
      const available = new Set(files);
      return uniqueFiles(output.selectedFiles).filter(file => available.has(file));
    }
    return output.primaryFile ? [output.primaryFile] : [];
  }

  function syncSelectedFiles(output, nextFiles) {
    const files = uniqueFiles(nextFiles);
    const previousFiles = uniqueFiles(output.files);
    if (!files.length) {
      output.selectedFiles = [];
      output.selectionInitialized = false;
      return;
    }
    if (!output.selectionInitialized) {
      output.selectedFiles = files;
      output.selectionInitialized = true;
      return;
    }
    const previousFileSet = new Set(previousFiles);
    const nextFileSet = new Set(files);
    const selected = uniqueFiles(output.selectedFiles).filter(file => nextFileSet.has(file));
    files.forEach(file => {
      if (!previousFileSet.has(file) && !selected.includes(file)) selected.push(file);
    });
    output.selectedFiles = selected;
  }

  function toggleSelectedFile(resultNodeId, file) {
    if (!file) return;
    const output = getOutputState(resultNodeId);
    const available = new Set(output.files || []);
    if (!available.has(file)) return;
    const selected = new Set(output.selectedFiles || []);
    if (selected.has(file)) selected.delete(file);
    else selected.add(file);
    output.selectedFiles = uniqueFiles([...selected]).filter(item => available.has(item));
    output.selectionInitialized = true;
    if (window.DesktopFileResults?.isFileResultNode?.(resultNodeId)) {
      window.DesktopFileResults.render(resultNodeId, output, { status: output.status, params: output.params });
    } else {
      renderImages(resultNodeId);
    }
    renderActions(resultNodeId);
    renderPills({ status: output.status, params: output.params }, resultNodeId);
    DesktopState.saveSettings();
  }

  function renderImages(resultNodeId = DEFAULT_RESULT_NODE_ID) {
    const resultEls = getResultEls(resultNodeId);
    const grid = resultEls.grid;
    if (!grid) return;
    const output = getOutputState(resultNodeId);
    const paths = output.imagePaths || [];
    const files = output.files || [];
    const displayPaths = paths.slice(0, 8);
    const requestedCount = Math.max(displayPaths.length, toPositiveInt(output.requestedImageCount, displayPaths.length));
    const selected = new Set(output.selectedFiles || []);
    grid.classList.toggle('is-single', displayPaths.length === 1);
    grid.classList.toggle('is-multi', displayPaths.length > 1);
    if (displayPaths.length) grid.dataset.count = String(displayPaths.length);
    else delete grid.dataset.count;
    if (!paths.length) {
      grid.innerHTML = `
        <div class="desk-result-empty">
          <strong>结果会出现在这里</strong>
          <span>连接模型节点后点击生成。</span>
        </div>
      `;
      return;
    }

    grid.innerHTML = displayPaths.map((path, index) => {
      const file = files[index] || '';
      const isSelected = !!file && selected.has(file);
      return `
      <div class="desk-result-card${displayPaths.length === 1 ? ' is-primary' : ''}${isSelected ? ' is-selected' : ''}" data-result-card data-file="${escapeHtml(file)}">
        <img src="${escapeHtml(path)}" alt="生成结果 ${index + 1}" loading="lazy" decoding="async">
        ${requestedCount > 1 ? `<span class="desk-result-index">${index + 1}/${requestedCount}</span>` : ''}
        ${file ? `
          <button type="button" class="desk-result-select" data-select-file="${escapeHtml(file)}" aria-pressed="${isSelected ? 'true' : 'false'}" title="${isSelected ? '取消选择' : '选择图片'}" aria-label="${isSelected ? '取消选择' : '选择'}生成结果 ${index + 1}">
            <svg viewBox="0 0 24 24" aria-hidden="true"><path d="m5 12 4 4 10-10"></path></svg>
          </button>
        ` : ''}
        <button type="button" class="desk-result-open" data-file="${escapeHtml(file)}" data-path="${escapeHtml(path)}" title="打开原图" aria-label="打开原图 ${index + 1}">
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path d="M14 5h5v5"></path>
            <path d="M10 14 19 5"></path>
            <path d="M19 14v4a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1h4"></path>
          </svg>
        </button>
        <button type="button" class="desk-result-to-canvas" data-result-to-canvas="${index}" title="回流到画布" aria-label="把生成结果 ${index + 1} 放到画布">
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <rect x="4" y="5" width="16" height="14" rx="3"></rect>
            <path d="M9 12h6"></path>
            <path d="M12 9v6"></path>
          </svg>
        </button>
        <button type="button" class="desk-result-edit" data-result-edit="${index}" title="继续编辑" aria-label="继续编辑生成结果 ${index + 1}">
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path d="M4 20h4l10-10a2.8 2.8 0 0 0-4-4L4 16v4Z"></path>
            <path d="M13 7l4 4"></path>
          </svg>
        </button>
      </div>
    `;
    }).join('');

    grid.querySelectorAll('[data-result-card]').forEach(card => {
      card.addEventListener('click', event => {
        if (event.target.closest('button')) return;
        toggleSelectedFile(resultNodeId, card.dataset.file || '');
      });
    });

    grid.querySelectorAll('[data-select-file]').forEach(button => {
      button.addEventListener('click', () => {
        toggleSelectedFile(resultNodeId, button.dataset.selectFile || '');
      });
    });

    grid.querySelectorAll('button[data-path]').forEach(button => {
      button.addEventListener('click', () => {
        window.open(button.dataset.path, '_blank', 'noopener');
      });
    });

    grid.querySelectorAll('[data-result-to-canvas]').forEach(button => {
      button.addEventListener('click', event => {
        event.stopPropagation();
        const index = toPositiveInt(button.dataset.resultToCanvas, 0);
        window.DesktopCanvas?.createImageNodeFromResult?.(resultNodeId, index)
          ?.catch(error => showError(error, resultNodeId));
      });
    });
    grid.querySelectorAll('[data-result-edit]').forEach(button => {
      button.addEventListener('click', event => {
        event.stopPropagation();
        const index = toPositiveInt(button.dataset.resultEdit, 0);
        const path = displayPaths[index] || '';
        const file = files[index] || '';
        window.DesktopCanvas?.continueEditFromHistoryItem?.({
          imageUrl: path,
          title: file || `生成结果 ${index + 1}`,
          file,
          prompt: output.prompt || '',
          taskId: output.taskId || '',
          provider: output.type || '',
          source: 'result-node'
        })?.catch(error => showError(error, resultNodeId));
      });
    });
  }

  function isBatchActive(output = {}) {
    return Boolean(output.batchId && !['completed', 'missing'].includes(String(output.batchStatus || '')));
  }

  function batchScope(output = {}) {
    const counts = output.batchCounts || {};
    const total = Number(counts.total || 0);
    const finished = (Number(counts.succeeded || 0) + Number(counts.failed || 0) + Number(counts.canceled || 0));
    const remaining = Number(counts.queued || 0) + Number(counts.processing || 0) + Number(counts.running || 0);
    return { total, finished, remaining: remaining || Math.max(0, total - finished) };
  }

  function confirmCancelBatch(output, confirmFn = window.confirm) {
    const scope = batchScope(output);
    const totalLabel = scope.total || '未知';
    const message = `确认取消当前批量？将停止剩余 ${scope.remaining} 个未完成任务（共 ${totalLabel} 个，已完成 ${scope.finished} 个）。已生成的结果会保留。`;
    return Boolean(confirmFn(message));
  }

  function describeStopAllScope(entries = []) {
    const outputs = Object.values(DesktopState.state.outputs || {});
    let single = 0;
    let batches = 0;
    let batchRemaining = 0;
    for (const entry of entries) {
      const key = String(entry.key || '');
      const marker = 'batch:';
      if (key.includes(marker)) {
        batches += 1;
        const batchId = key.slice(key.lastIndexOf(marker) + marker.length);
        const output = outputs.find(item => item?.batchId === batchId);
        const scope = batchScope(output || {});
        batchRemaining += scope.remaining || 1;
      } else {
        single += 1;
      }
    }
    return { total: single + batchRemaining, single, batches, batchRemaining, entryCount: entries.length };
  }

  function confirmStopAllTasks(entries, confirmFn = window.confirm) {
    const scope = describeStopAllScope(entries);
    const countLabel = scope.total || scope.entryCount;
    const detail = scope.batches
      ? `（单任务 ${scope.single} 个，批量 ${scope.batches} 组剩余 ${scope.batchRemaining} 个）`
      : '';
    const message = `确认停止全部正在进行的任务？将影响 ${countLabel} 个任务${detail}。已生成的结果会保留。`;
    return Boolean(confirmFn(message));
  }

  function syncExportAndBatchActions(resultEls = {}, output = {}, options = {}) {
    const batchActive = isBatchActive(output);
    const hasSelection = (options.selectedCount ?? (Array.isArray(output.selectedFiles) ? output.selectedFiles.length : 0) ?? 0) > 0
      || (Array.isArray(output.files) && output.files.length > 0 && options.selectedCount == null);
    const promptText = options.prompt ?? output.prompt ?? '';
    if (resultEls.sendOriginal) {
      delete resultEls.sendOriginal.dataset.batchAction;
      if (!resultEls.sendOriginal.dataset.busy) {
        resultEls.sendOriginal.textContent = '手动发送';
      }
      resultEls.sendOriginal.disabled = Boolean(resultEls.sendOriginal.dataset.busy) || !hasSelection;
    }
    if (resultEls.copyPrompt) {
      delete resultEls.copyPrompt.dataset.batchAction;
      resultEls.copyPrompt.textContent = '复制提示词';
      resultEls.copyPrompt.disabled = !promptText;
    }
    if (resultEls.batchPause) {
      resultEls.batchPause.hidden = !batchActive;
      resultEls.batchPause.disabled = !batchActive;
      resultEls.batchPause.textContent = output.batchStatus === 'paused' ? '继续批量' : '暂停批量';
      if (batchActive) {
        resultEls.batchPause.dataset.batchAction = output.batchStatus === 'paused' ? 'resume' : 'pause';
      } else {
        delete resultEls.batchPause.dataset.batchAction;
      }
    }
    if (resultEls.batchCancel) {
      resultEls.batchCancel.hidden = !batchActive;
      resultEls.batchCancel.disabled = !batchActive;
      resultEls.batchCancel.textContent = '取消批量';
      if (batchActive) resultEls.batchCancel.dataset.batchAction = 'cancel';
      else delete resultEls.batchCancel.dataset.batchAction;
    }
    if (resultEls.batchControls) {
      resultEls.batchControls.hidden = !batchActive;
    }
    return resultEls;
  }

  function renderActions(resultNodeId = DEFAULT_RESULT_NODE_ID) {
    const resultEls = getResultEls(resultNodeId);
    const output = getOutputState(resultNodeId);
    if (resultEls.sendOriginal && window.DesktopFileResults?.isFileResultNode?.(resultNodeId)) {
      window.DesktopFileResults.renderActions(resultNodeId, output, resultEls);
      return;
    }
    const selectedFiles = getExportFiles(resultNodeId);
    syncExportAndBatchActions(resultEls, output, {
      selectedCount: selectedFiles.length,
      prompt: output.prompt || DesktopState.state.prompt || ''
    });
  }

  function renderPills(task, resultNodeId = DEFAULT_RESULT_NODE_ID) {
    const resultEls = getResultEls(resultNodeId);
    const wrap = resultEls.pills;
    if (!wrap) return;
    const status = task?.status || DesktopState.state.output.status;
    const output = getOutputState(resultNodeId);
    if (window.DesktopFileResults?.isFileResultNode?.(resultNodeId)) {
      window.DesktopFileResults.renderPills(task, resultNodeId, output, wrap);
      return;
    }
    const taskParams = getTaskParams(task);
    const params = Object.keys(taskParams).length ? taskParams : (output.params || {});
    const imageCount = output.files?.length || output.imagePaths?.length || 0;
    const requestedCount = Math.max(imageCount, getRequestedImageCount(task, output));
    const selectedCount = getExportFiles(resultNodeId).length;
    const isFallback = isBrowserFallback(task, output);
    const isPartial = imageCount > 0 && requestedCount > imageCount;
    // Without images the first pill states the task outcome, matching the header status pill;
    // an in-flight task already leads with its busy pill.
    let resultPill = null;
    if (imageCount) {
      resultPill = {
        text: requestedCount > 1 ? `已出 ${imageCount}/${requestedCount} 张` : `已出 ${imageCount} 张`,
        tone: isPartial ? 'warning' : 'success'
      };
    } else if (DesktopState.isFailure(status)) {
      resultPill = { text: DesktopState.getStatusLabel(status), tone: 'error' };
    } else if (status === 'canceled') {
      resultPill = { text: DesktopState.getStatusLabel(status) };
    } else if (!DesktopState.isInFlight(status)) {
      resultPill = { text: '等待结果' };
    }
    const pills = [
      resultPill,
      imageCount > 1 ? { text: `已选 ${selectedCount}`, tone: selectedCount ? '' : 'warning' } : null,
      params.resolution ? { text: `${String(params.resolution).toUpperCase()} · ${params.ratio || '默认比例'}` } : null,
      isFallback ? { text: '托底中', tone: 'warning' } : null,
      isPartial ? { text: DesktopState.isInFlight(status) ? '部分生成中' : '部分完成', tone: 'warning' } : null
    ];
    if (DesktopState.isInFlight(status)) pills.unshift({ text: imageCount ? '生成中' : '队列处理中', tone: 'busy' });
    if (task?.transport_error_type) pills.push({ text: `传输：${task.transport_error_type}`, tone: 'warning' });
    if (task?.ttfb_ms) pills.push({ text: `TTFB ${task.ttfb_ms}ms` });
    wrap.innerHTML = pills.filter(Boolean).map(pill => {
      const tone = pill.tone ? ` class="is-${escapeHtml(pill.tone)}"` : '';
      return `<span${tone}>${escapeHtml(pill.text)}</span>`;
    }).join('');
  }

  function applyTask(task, resultNodeId = DEFAULT_RESULT_NODE_ID, options = {}) {
    const { state } = DesktopState;
    const output = getOutputState(resultNodeId);
    const status = String(task?.status || 'idle');
    const resultFiles = Array.isArray(task?.result_files) && task.result_files.length
      ? task.result_files
      : (Array.isArray(task?.output_files) ? task.output_files : []);
    const imagePaths = normalizeTaskImagePaths(task, resultFiles);
    const params = getTaskParams(task);
    renderOutputStatusChips(params, status, output);
    syncSelectedFiles(output, resultFiles);
    const nowSeconds = Math.floor(Date.now() / 1000);
    const incomingStartedAt = Number(task?.started_at || task?.created_at || 0);
    const incomingHeartbeatAt = Number(task?.heartbeat_at || 0);
    const incomingCreatedAt = Number(task?.created_at || 0);
    const incomingFinishedAt = Number(task?.finished_at || 0);

    output.status = status;
    output.stage = task?.stage || '';
    output.progressText = task?.progress_text || task?.message || '';
    output.progress = Math.max(0, Math.min(100, Number(task?.progress ?? task?.progress_percent ?? task?.progressPercent ?? output.progress ?? 0) || 0));
    output.startedAt = incomingStartedAt > 0
      ? incomingStartedAt
      : (incomingCreatedAt > 0 ? incomingCreatedAt : (DesktopState.isInFlight(status) ? (output.startedAt || nowSeconds) : (output.startedAt || 0)));
    output.heartbeatAt = incomingHeartbeatAt > 0 ? incomingHeartbeatAt : (DesktopState.isInFlight(status) ? (output.heartbeatAt || nowSeconds) : 0);
    output.createdAt = incomingCreatedAt > 0
      ? incomingCreatedAt
      : (DesktopState.isInFlight(status) ? (output.createdAt || nowSeconds) : (output.createdAt || 0));
    output.finishedAt = incomingFinishedAt > 0
      ? incomingFinishedAt
      : (DesktopState.isInFlight(status) ? 0 : (incomingCreatedAt > 0 ? incomingCreatedAt : (output.finishedAt || 0)));
    output.files = resultFiles;
    output.imagePaths = imagePaths;
    output.videoPaths = Array.isArray(task?.video_paths) ? task.video_paths : [];
    output.videoMetadata = task?.video_metadata || null;
    output.primaryFile = task?.result_file || task?.output_file || resultFiles[0] || '';
    output.primaryImagePath = imagePaths[0] || '';
    output.type = task?.type || output.type || state.provider;
    output.error = task?.error || '';
    output.displayError = task?.display_error || task?.displayError || '';
    output.rawError = task?.raw_error || task?.rawError || '';
    output.errorCode = task?.error_code || task?.errorCode || '';
    output.errorCategory = task?.error_category || task?.errorCategory || '';
    output.lastRunId = task?.last_run_id || task?.lastRunId || '';
    output.runCount = task?.run_count || task?.runCount || 0;
    output.taskId = Object.prototype.hasOwnProperty.call(task || {}, 'task_id') || Object.prototype.hasOwnProperty.call(task || {}, 'taskId')
      ? (task?.task_id || task?.taskId || '')
      : (output.taskId || '');
    output.prompt = task?.prompt || output.prompt || '';
    output.params = params;
    output.fileManifest = task?.file_manifest || params.file_manifest || output.fileManifest || null;
    output.requestedImageCount = getRequestedImageCount(task, output);
    output.isBrowserFallback = isBrowserFallback(task, output);
    output.isPartialResult = resultFiles.length > 0 && output.requestedImageCount > resultFiles.length;

    if (resultNodeId === DEFAULT_RESULT_NODE_ID || resultNodeId === 'output') {
      state.output = { ...state.output, ...output };
      state.selectedTaskId = output.taskId || state.selectedTaskId;
    }

    const resultEls = getResultEls(resultNodeId);
    if (resultEls.title) {
      resultEls.title.textContent = DesktopState.isSuccess(status)
        ? '生成完成'
        : DesktopState.isFailure(status)
          ? '任务失败'
          : status === 'canceled'
            ? '已取消'
            : DesktopState.isInFlight(status)
              ? '正在生成'
              : '等待运行';
    }
    if (resultEls.status) {
      resultEls.status.classList.remove('is-busy', 'is-success', 'is-error', 'is-canceled');
      if (DesktopState.isInFlight(status)) resultEls.status.classList.add('is-busy');
      if (DesktopState.isSuccess(status)) resultEls.status.classList.add('is-success');
      if (DesktopState.isFailure(status)) resultEls.status.classList.add('is-error');
      if (status === 'canceled') resultEls.status.classList.add('is-canceled');
      resultEls.status.textContent = DesktopState.getStatusLabel(status);
    }
    setProgressVisibility(DesktopState.isInFlight(status), resultNodeId);
    setProgress(DesktopState.estimateProgress(task), resultNodeId);
    if (resultEls.progressStage) {
      resultEls.progressStage.textContent = output.progressText || DesktopState.getStatusLabel(status);
    }
    const resultNode = getResultNode(resultNodeId);
    let materialRoot = resultEls.progressWrap;
    if (resultNode?.classList.contains('desk-node--input')) {
      materialRoot = resultNode.querySelector('[data-input-material-progress]');
      if (!materialRoot && DesktopState.isInFlight(status)) {
        // The classic single floating overlay remains compatible. New materials
        // are node-relative so simultaneous image tasks cannot overwrite each other.
        materialRoot = document.createElement('div');
        materialRoot.className = 'desk-input-material-progress';
        materialRoot.setAttribute('data-input-material-progress', '');
        resultNode.appendChild(materialRoot);
      }
    }
    if (materialRoot) {
      const labels = { gpt: 'GPT · 图像生成', google: '图像生成', comfy: 'ComfyUI',
        upscale: '本地高清放大', kandinsky_sr: 'Kandinsky SR 2.0 · 生成式超分', file_output: '文件生成' };
      const nodeType = resultNode?.dataset.nodeType || state.canvas?.nodes?.[resultNodeId]?.type;
      const resolvedLabel = labels[nodeType] || window.DesktopLocalExtensions?.resultLabel?.(nodeType)
        || labels[output.type] || window.DesktopLocalExtensions?.resultLabel?.(output.type) || '图像生成';
      const progressModel = window.DesktopProgressModel;
      const reported = Number(task?.progress ?? task?.progress_percent ?? task?.progressPercent);
      const hasReported = Number.isFinite(reported) && reported > 0;
      const startedAt = output.startedAt || output.createdAt;
      const stageIndex = task?.progress_stage_index, stageCount = task?.progress_stage_count;
      // Real receipts win; cloud tasks advance by observable stage, estimating only inside the generating stage.
      const staged = hasReported ? null : progressModel?.stagePercent?.(stageIndex, stageCount,
        task?.progress_stage_kind === 'generating' ? task?.estimated_duration_seconds : null, startedAt);
      const estimated = hasReported || staged != null ? null
        : progressModel?.estimatedPercent?.(task?.estimated_duration_seconds, startedAt);
      window.DesktopCanvas?.updateTaskProgress?.(materialRoot, {
        visible: DesktopState.isInFlight(status), running: DesktopState.isInFlight(status), taskId: output.taskId,
        percent: hasReported ? reported : (staged ?? estimated ?? null),
        valueLabel: staged != null ? `${stageIndex}/${stageCount} · ${Math.round(staged)}%`
          : (estimated == null ? '' : `约 ${Math.round(estimated)}%`),
        title: output.progressText || DesktopState.getStatusLabel(status),
        detail: resolvedLabel,
        startedAt: output.startedAt || output.createdAt, finishedAt: output.finishedAt,
      }, resultNode);
    }
    if (resultEls.progressTimer) {
      if (DesktopState.isInFlight(status)) {
        startProgressTimer(resultNodeId);
      } else {
        stopProgressTimer(resultNodeId);
        const startedMs = toEpochMs(output.startedAt || output.createdAt);
        const finishedMs = toEpochMs(output.finishedAt || output.heartbeatAt || output.createdAt);
        resultEls.progressTimer.textContent = startedMs && finishedMs
          ? formatElapsed(Math.max(0, finishedMs - startedMs))
          : '00:00';
      }
    }
    let nextBottomMessage = '';
    let nextBottomTone = '';
    if (DesktopState.isInFlight(status)) {
      nextBottomMessage = output.progressText || DesktopState.getStatusLabel(status);
      nextBottomTone = 'info';
    } else if (DesktopState.isFailure(status)) {
      nextBottomMessage = output.displayError || output.error || output.progressText || DesktopState.getStatusLabel(status);
      nextBottomTone = 'error';
    } else if (status === 'canceled') {
      nextBottomMessage = output.progressText || DesktopState.getStatusLabel(status);
      nextBottomTone = 'info';
    } else if (DesktopState.isSuccess(status)) {
      nextBottomMessage = output.progressText || DesktopState.getStatusLabel(status);
      nextBottomTone = 'success';
    } else if (resultNodeId === DEFAULT_RESULT_NODE_ID || resultNodeId === 'output') {
      nextBottomMessage = DEFAULT_STATUS_MESSAGE;
      nextBottomTone = 'info';
    }
    if (nextBottomTone) {
      const store = ensureStatusStore();
      const snapshot = enrichOutputTaskSnapshot(task, output, resultNodeId);
      if (store) {
        const category = window.DesktopTaskStatusStore?.classifyCategory?.(snapshot.status, nextBottomTone)
          || (nextBottomTone === 'error' ? 'error' : 'info');
        const identity = window.DesktopTaskStatusStore?.resolveIdentity?.(snapshot) || { key: '' };
        const skipStore = Boolean(options?.skipStatusStore)
          || isSuppressedByBootOrClear(snapshot, category, identity.key);
        if (!skipStore) {
          recordRuntimeLiveTaskId(snapshot, category);
          store.upsert(snapshot, {
            message: nextBottomMessage,
            tone: nextBottomTone,
            explicitFocus: Boolean(options?.explicitFocus),
            isTipOpen: statusTipOpen
          });
        }
        syncSelectedStatusFromStore({ renderBottom: true });
      } else if (!options?.skipStatusStore) {
        statusTipTask = buildStatusTipTask(snapshot, output);
        setBottomStatus(nextBottomMessage, nextBottomTone);
      }
    }
    if (window.DesktopFileResults?.isFileResultNode?.(resultNodeId)) {
      window.DesktopFileResults.render(resultNodeId, output, task);
    } else {
      renderImages(resultNodeId);
    }
    renderActions(resultNodeId);
    renderPills(task, resultNodeId);
    window.DesktopCanvas?.refreshTaskNode?.(resultNodeId);
    if (DesktopState.isSuccess(status) && output.imagePaths?.length) {
      window.DesktopCanvas?.runUpscaleChainsForOutput?.(resultNodeId, output)
        ?.then(count => {
          if (count) showTransientMessage(count > 1 ? `${count} 个高清放大节点已开始处理。` : '高清放大节点已开始处理。');
        })
        .catch(() => {});
      window.DesktopCanvas?.populateResultImageNodes?.(resultNodeId, output)
        ?.then(count => {
          if (count) showTransientMessage(count > 1 ? `${count} 个图片节点已更新。` : '图片节点已更新。');
        })
        .catch(() => {});
    }
    if (DesktopState.isSuccess(status) && output.videoPaths.length) {
      const count = window.DesktopCanvas?.populateResultVideoNodes?.(resultNodeId, output) || 0;
      if (count) showTransientMessage(count > 1 ? `${count} 个视频节点已更新。` : '视频节点已更新。');
    }
    DesktopState.saveSettings();
    if (statusTipOpen) renderStatusTip();
  }

  function resetOutput(options = {}) {
    const { state } = DesktopState;
    stopPolling();
    if (!options.keepTaskId) {
      state.selectedTaskId = '';
    }
    state.output.status = 'idle';
    state.output.stage = '';
    state.output.progressText = '';
    state.output.files = [];
    state.output.imagePaths = [];
    state.output.primaryFile = '';
    state.output.primaryImagePath = '';
    state.output.error = '';
    state.output.displayError = '';
    state.output.rawError = '';
    state.output.errorCode = '';
    state.output.errorCategory = '';
    state.output.lastRunId = '';
    state.output.runCount = 0;
    state.output.startedAt = 0;
    state.output.heartbeatAt = 0;
    state.output.createdAt = 0;
    state.output.finishedAt = 0;
    state.outputs[DEFAULT_RESULT_NODE_ID] = {
      ...(state.outputs[DEFAULT_RESULT_NODE_ID] || {}),
      status: 'idle',
      stage: '',
      progressText: '',
      files: [],
      imagePaths: [],
      primaryFile: '',
      primaryImagePath: '',
      error: '',
      displayError: '',
      rawError: '',
      errorCode: '',
      errorCategory: '',
      lastRunId: '',
      runCount: 0,
      taskId: options.keepTaskId ? (state.outputs[DEFAULT_RESULT_NODE_ID]?.taskId || '') : '',
      startedAt: 0,
      heartbeatAt: 0,
      createdAt: 0,
      finishedAt: 0
    };
    statusTipTask = null;
    applyTask({ status: 'idle', progress_text: '尚未提交任务' }, DEFAULT_RESULT_NODE_ID);
    updateProgressTimer(DEFAULT_RESULT_NODE_ID);
  }

  function renderIdleProviderHint() {
    if (DesktopState.state.output.status !== 'idle') return;
    const provider = DesktopState.getProviderLabel(DesktopState.state.provider);
    setBottomStatus(`当前模型：${provider}`, 'info');
  }

  function stopPolling() {
    if (pollTimer) {
      window.clearTimeout(pollTimer);
      pollTimer = null;
    }
    batchPollTimers.forEach(timer => window.clearTimeout(timer));
    batchPollTimers.clear();
  }

  function stopResultPolling(resultNodeId) {
    const timer = pollTimers.get(resultNodeId);
    if (timer) window.clearTimeout(timer);
    pollTimers.delete(resultNodeId);
  }

  function stopBatchPolling(resultNodeId) {
    const timer = batchPollTimers.get(resultNodeId);
    if (timer) window.clearTimeout(timer);
    batchPollTimers.delete(resultNodeId);
  }

  function schedulePoll(taskId, delay = 1800) {
    stopPolling();
    pollTimer = window.setTimeout(() => pollTask(taskId), delay);
  }

  function scheduleResultPoll(resultNodeId, taskId, delay = 1800) {
    stopResultPolling(resultNodeId);
    pollTimers.set(resultNodeId, window.setTimeout(() => pollResultTask(resultNodeId, taskId), delay));
  }

  function scheduleBatchPoll(resultNodeId, batchId, delay = 1800) {
    stopBatchPolling(resultNodeId);
    batchPollTimers.set(resultNodeId, window.setTimeout(() => pollBatch(resultNodeId, batchId), delay));
  }

  async function pollTask(taskId) {
    if (!taskId) return;
    try {
      const task = await DesktopApi.getStatus(taskId);
      applyTask(task, DEFAULT_RESULT_NODE_ID);
      if (DesktopState.isInFlight(task.status)) {
        schedulePoll(taskId, task.status === 'queued' ? 2400 : 1800);
      } else {
        stopPolling();
        DesktopHistory.loadHistory().catch(() => {});
      }
    } catch (error) {
      showError(error, DEFAULT_RESULT_NODE_ID);
      schedulePoll(taskId, 5000);
    }
  }

  async function pollResultTask(resultNodeId, taskId) {
    if (!taskId) return;
    try {
      const task = await DesktopApi.getStatus(taskId);
      applyTask({ ...task, task_id: taskId }, resultNodeId);
      if (DesktopState.isInFlight(task.status)) {
        scheduleResultPoll(resultNodeId, taskId, task.status === 'queued' ? 2400 : 1800);
      } else {
        stopResultPolling(resultNodeId);
        DesktopHistory.loadHistory().catch(() => {});
      }
    } catch (error) {
      showError(error, resultNodeId);
      scheduleResultPoll(resultNodeId, taskId, 5000);
    }
  }

  function batchProgressText(summary) {
    const counts = summary?.counts || {};
    const total = counts.total || 0;
    const done = (counts.succeeded || 0) + (counts.failed || 0) + (counts.canceled || 0);
    const parts = [`批量 ${done}/${total}`];
    if (counts.processing) parts.push(`生成中 ${counts.processing}`);
    if (counts.queued) parts.push(`排队 ${counts.queued}`);
    if (counts.succeeded) parts.push(`成功 ${counts.succeeded}`);
    if (counts.failed) parts.push(`失败 ${counts.failed}`);
    if (counts.canceled) parts.push(`取消 ${counts.canceled}`);
    return parts.join(' · ');
  }

  function applyBatchSummary(summary, resultNodeId = DEFAULT_RESULT_NODE_ID) {
    const output = getOutputState(resultNodeId);
    output.batchId = summary?.batch_id || output.batchId || '';
    output.batchStatus = summary?.status || '';
    output.batchControl = summary?.control || '';
    output.batchCounts = summary?.counts || null;
    const tasks = Array.isArray(summary?.tasks) ? summary.tasks : [];
    const resultFiles = uniqueFiles(tasks.flatMap(task => (
      Array.isArray(task?.result_files) && task.result_files.length
        ? task.result_files
        : (Array.isArray(task?.output_files) ? task.output_files : [])
    )));
    const imagePaths = uniqueFiles(tasks.flatMap(task => normalizeTaskImagePaths(task, (
      Array.isArray(task?.result_files) && task.result_files.length
        ? task.result_files
        : (Array.isArray(task?.output_files) ? task.output_files : [])
    ))));
    syncSelectedFiles(output, resultFiles);
    output.files = resultFiles;
    output.imagePaths = imagePaths;
    output.primaryFile = resultFiles[0] || output.primaryFile || '';
    output.primaryImagePath = imagePaths[0] || output.primaryImagePath || '';
    const counts = summary?.counts || {};
    const completed = summary?.status === 'completed';
    const status = completed ? (counts.failed ? 'failed' : 'succeeded') : 'processing';
    applyTask({
      task_id: output.taskId || output.batchId,
      status,
      progress_text: batchProgressText(summary),
      prompt: output.prompt || '',
      type: output.type || 'batch',
      result_files: resultFiles,
      output_files: resultFiles,
      image_paths: imagePaths,
      requested_image_count: output.requestedImageCount || Math.max(resultFiles.length, imagePaths.length, counts.total || 0),
      params: { batch_id: output.batchId }
    }, resultNodeId);
  }

  async function pollBatch(resultNodeId, batchId) {
    if (!batchId) return;
    try {
      const summary = await DesktopApi.getBatch(batchId);
      applyBatchSummary(summary, resultNodeId);
      if (summary.status !== 'completed' && summary.status !== 'missing') {
        scheduleBatchPoll(resultNodeId, batchId, 2200);
      } else {
        stopBatchPolling(resultNodeId);
        DesktopHistory.loadHistory().catch(() => {});
      }
    } catch (error) {
      showError(error, resultNodeId);
      scheduleBatchPoll(resultNodeId, batchId, 5000);
    }
  }

  function collectRestoreEntries() {
    const taskEntries = [];
    const batchEntries = [];
    const seenTasks = new Set();
    const seenBatches = new Set();
    const outputs = DesktopState.state.outputs || {};

    function addTask(resultNodeId, taskId, output = {}, options = {}) {
      const id = String(taskId || '').trim();
      if (!id) return;
      const key = `${resultNodeId}:${id}`;
      if (seenTasks.has(key)) return;
      seenTasks.add(key);
      taskEntries.push({ resultNodeId, taskId: id, output, force: options.force === true });
    }

    function addBatch(resultNodeId, batchId, output = {}) {
      const id = String(batchId || '').trim();
      if (!id) return;
      const key = `${resultNodeId}:${id}`;
      if (seenBatches.has(key)) return;
      seenBatches.add(key);
      batchEntries.push({ resultNodeId, batchId: id, output });
    }

    Object.entries(outputs).forEach(([resultNodeId, output]) => {
      if (!output || typeof output !== 'object') return;
      const taskId = output.taskId || output.task_id || '';
      if (taskId && outputHasVisibleState(output)) {
        addTask(resultNodeId, taskId, output);
      }
      const batchId = output.batchId || output.batch_id || '';
      const batchStatus = String(output.batchStatus || output.batch_status || '');
      if (batchId && !['completed', 'missing'].includes(batchStatus)) {
        addBatch(resultNodeId, batchId, output);
      }
    });

    const selectedTaskId = String(DesktopState.state.selectedTaskId || '').trim();
    if (selectedTaskId) {
      addTask(DEFAULT_RESULT_NODE_ID, selectedTaskId, outputs[DEFAULT_RESULT_NODE_ID] || {}, { force: true });
    }

    return { taskEntries, batchEntries };
  }

  async function restoreTaskEntry(entry) {
    const { resultNodeId, taskId, output } = entry;
    if (outputHasVisibleState(output)) {
      applyPersistedOutputSnapshot(resultNodeId, output, {
        skipStatusStore: !DesktopState.isInFlight(output?.status)
      });
    }
    try {
      const task = await DesktopApi.getStatus(taskId);
      const fullTask = { ...task, task_id: taskId };
      const shouldFeedStore = DesktopState.isInFlight(task.status);
      applyTask(fullTask, resultNodeId, { skipStatusStore: !shouldFeedStore });
      if (DesktopState.isInFlight(task.status)) {
        scheduleResultPoll(resultNodeId, taskId, task.status === 'queued' ? 1800 : 1200);
      } else {
        stopResultPolling(resultNodeId);
        DesktopHistory.loadHistory().catch(() => {});
      }
      return task;
    } catch (error) {
      showError(error, resultNodeId);
      if (DesktopState.isInFlight(output?.status)) {
        scheduleResultPoll(resultNodeId, taskId, 5000);
      }
      throw error;
    }
  }

  async function loadRuntimeRecentTasks(limit = 20) {
    const getter = DesktopApi?.getRuntimeRecentTasks;
    if (typeof getter !== 'function') return null;
    const payload = await getter(limit);
    if (!payload || typeof payload !== 'object') return payload;
    const bootId = String(payload.server_boot_id || '').trim();
    const startedAt = toEpochSeconds(payload.server_started_at);
    const items = Array.isArray(payload.tasks) ? payload.tasks : [];

    const prevBootId = runtimeBoot.bootId;
    runtimeBoot.loaded = true;
    runtimeBoot.bootId = bootId;
    runtimeBoot.startedAt = startedAt;
    if (prevBootId && bootId && prevBootId !== bootId) {
      runtimeBoot.taskIds.clear();
    }
    items.forEach(item => {
      const tid = String(item?.task_id || '').trim();
      if (tid) runtimeBoot.taskIds.add(tid);
    });
    if (bootId) {
      resetClearedStateForBoot(bootId);
    }

    const store = ensureStatusStore();
    if (store) {
      if (typeof store.prune === 'function') {
        store.prune(entry => entry.category !== 'busy' && isSuppressedByBootOrClear(entry.task, entry.category, entry.key));
      }
      [...items].reverse().forEach(item => {
        if (!item || typeof item !== 'object') return;
        const matchedNode = findCanvasNodeForTask(item.task_id);
        const nodeId = matchedNode?.id ? String(matchedNode.id) : '';
        const explicitNodeTitle = String(matchedNode?.title || matchedNode?.alias || '').trim();
        const seededTask = buildStatusTipTask({
          ...item,
          node_id: nodeId,
          node_title: explicitNodeTitle || item.node_title || ''
        });
        const status = String(seededTask.status || 'idle');
        const tone = DesktopState.isFailure(status) || status === 'interrupted'
          ? 'error'
          : (status === 'partial'
            ? 'warning'
            : (DesktopState.isSuccess(status) ? 'success' : 'info'));
        const category = window.DesktopTaskStatusStore?.classifyCategory?.(status, tone) || 'info';
        const identity = window.DesktopTaskStatusStore?.resolveIdentity?.(seededTask) || { key: '' };
        if (isSuppressedByBootOrClear(seededTask, category, identity.key)) {
          return;
        }
        const eventSec = extractTaskEventSeconds(seededTask);
        store.upsert(seededTask, {
          message: seededTask.display_error || seededTask.error || seededTask.progress_text || DesktopState.getStatusLabel(status),
          tone,
          seed: true,
          updatedAt: eventSec > 0 ? Math.round(eventSec * 1000) : Date.now(),
          isTipOpen: statusTipOpen
        });
      });
      syncSelectedStatusFromStore({ renderBottom: true });
      scheduleStatusTipPosition();
      if (statusTipOpen) renderStatusTip();
    }
    return payload;
  }

  async function restoreBatchEntry(entry) {
    const { resultNodeId, batchId, output } = entry;
    if (outputHasVisibleState(output)) {
      applyPersistedOutputSnapshot(resultNodeId, output);
    }
    try {
      const summary = await DesktopApi.getBatch(batchId);
      applyBatchSummary(summary, resultNodeId);
      if (summary.status !== 'completed' && summary.status !== 'missing') {
        scheduleBatchPoll(resultNodeId, batchId, 1600);
      } else {
        stopBatchPolling(resultNodeId);
        DesktopHistory.loadHistory().catch(() => {});
      }
      return summary;
    } catch (error) {
      showError(error, resultNodeId);
      const batchStatus = String(output?.batchStatus || output?.batch_status || '');
      if (batchStatus && !['completed', 'missing'].includes(batchStatus)) {
        scheduleBatchPoll(resultNodeId, batchId, 5000);
      }
      throw error;
    }
  }

  async function restoreActiveTasks() {
    const { taskEntries, batchEntries } = collectRestoreEntries();
    if (!taskEntries.length && !batchEntries.length) return [];
    const results = await Promise.allSettled([
      ...taskEntries.map(restoreTaskEntry),
      ...batchEntries.map(restoreBatchEntry)
    ]);
    return results;
  }

  const batchControlInflight = new Map();

  async function controlBatch(resultNodeId, action, options = {}) {
    const output = getOutputState(resultNodeId);
    if (!output.batchId) throw new Error('没有正在跟踪的批量任务');
    if (action === 'cancel') {
      const confirmFn = options.confirm || (message => window.confirm(message));
      if (!confirmCancelBatch(output, confirmFn)) return { skipped: 'dismissed' };
    }
    const key = `${resultNodeId}:${action}`;
    if (batchControlInflight.has(key)) return { skipped: 'busy' };
    batchControlInflight.set(key, true);
    try {
      const summary = await DesktopApi.controlBatch(output.batchId, action);
      applyBatchSummary(summary, resultNodeId);
      showTransientMessage(summary.message || '批量状态已更新。', action === 'cancel' ? 'error' : 'success');
      if (summary.status !== 'completed' && summary.status !== 'missing') {
        scheduleBatchPoll(resultNodeId, output.batchId, 1200);
      } else {
        stopBatchPolling(resultNodeId);
        DesktopHistory.loadHistory().catch(() => {});
      }
      return summary;
    } finally {
      batchControlInflight.delete(key);
    }
  }

  async function submitAndTrack() {
    stopPolling();
    return submitFromResultNode(DEFAULT_RESULT_NODE_ID);
  }

  async function submitFromResultNode(resultNodeId = DEFAULT_RESULT_NODE_ID) {
    const resolvedResultNodeId = DesktopCanvas.resolveResultNodeIdForRun?.(resultNodeId) || resultNodeId;
    stopResultPolling(resolvedResultNodeId);
    stopBatchPolling(resolvedResultNodeId);
    const config = DesktopCanvas.readConfigForResult(resolvedResultNodeId);
    if (!String(config.prompt || '').trim()) {
      throw new Error('请先连接文本节点作为提示词');
    }
    if (config.batchMode) {
      const promptCount = Array.isArray(config.batchPrompts) && config.batchPrompts.length
        ? config.batchPrompts.map(item => String(item || '').trim()).filter(Boolean).length
        : String(config.prompt || '').split(/\n\s*\n|\r?\n/).map(item => item.trim()).filter(Boolean).length;
      if (promptCount < 2) throw new Error('批量模式至少需要 2 条提示词');
    }
    DesktopCanvas.ensureImageOutputsForConfig?.(resolvedResultNodeId, config);
    return submitConfigToResult(config, resolvedResultNodeId);
  }

  async function submitConfigToResult(config, resultNodeId = DEFAULT_RESULT_NODE_ID) {
    stopResultPolling(resultNodeId);
    stopBatchPolling(resultNodeId);
    const pendingOutput = getOutputState(resultNodeId);
    if (config.expectedImageOutputCount) {
      pendingOutput.requestedImageCount = config.expectedImageOutputCount;
    }
    pendingOutput.taskId = '';
    pendingOutput.batchId = '';
    pendingOutput.error = '';
    pendingOutput.displayError = '';
    pendingOutput.rawError = '';
    pendingOutput.errorCode = '';
    pendingOutput.errorCategory = '';
    pendingOutput.fileManifest = null;
    resetOutputTiming(pendingOutput);
    applyTask({
      task_id: '',
      status: 'queued',
      progress_text: '正在提交后台任务...',
      progress: 0,
      prompt: config.prompt,
      type: config.provider,
      params: config.params || {},
      requested_image_count: config.expectedImageOutputCount || undefined
    }, resultNodeId);
    if (config.batchMode) {
      const data = await DesktopApi.submitBatchConfig(config);
      const batchId = data?.batch_id;
      if (!batchId) throw new Error('后端没有返回 batch_id');
      const output = getOutputState(resultNodeId);
      output.batchId = batchId;
      output.taskId = '';
      output.prompt = config.prompt;
      output.type = config.provider;
      resetOutputTiming(output);
      applyBatchSummary(data, resultNodeId);
      scheduleBatchPoll(resultNodeId, batchId, 1200);
      DesktopHistory.loadHistory().catch(() => {});
      return data;
    }
    const data = await DesktopApi.submitTaskConfig(config);
    const taskId = data?.task_id;
    if (!taskId) throw new Error('后端没有返回 task_id');
    const output = getOutputState(resultNodeId);
    output.taskId = taskId;
    output.prompt = config.prompt;
    output.type = config.provider;
    resetOutputTiming(output);
    if (resultNodeId === DEFAULT_RESULT_NODE_ID || resultNodeId === 'output') DesktopState.saveLastTask(taskId);
    applyTask({
      task_id: taskId,
      status: data.status || 'queued',
      progress_text: data.message || '任务已提交，等待生成...',
      progress: Number(data.progress || 0) || 0,
      prompt: config.prompt,
      type: config.provider,
      params: config.params || {}
    }, resultNodeId);
    scheduleResultPoll(resultNodeId, taskId, 900);
    DesktopHistory.loadHistory().catch(() => {});
    return data;
  }

  function trackRetriedTask(task, resultNodeId = DEFAULT_RESULT_NODE_ID) {
    const taskId = task?.task_id || task?.taskId;
    if (!taskId) throw new Error('后端没有返回 task_id');
    stopResultPolling(resultNodeId);
    stopBatchPolling(resultNodeId);
    const requestedCount = Number(task?.requested_image_count || task?.requestedImageCount || 0);
    if (requestedCount > 0) {
      DesktopCanvas.ensureImageOutputsForConfig?.(resultNodeId, {
        nodeId: resultNodeId,
        provider: task.type || task.provider || 'gpt',
        prompt: task.prompt || '',
        imageCount: requestedCount,
        expectedImageOutputCount: requestedCount,
        params: task.params || {}
      });
    }
    const output = getOutputState(resultNodeId);
    output.taskId = taskId;
    output.prompt = task.prompt || output.prompt || '';
    output.type = task.type || output.type || 'gpt';
    resetOutputTiming(output);
    if (resultNodeId === DEFAULT_RESULT_NODE_ID || resultNodeId === 'output') DesktopState.saveLastTask(taskId);
    applyTask({
      ...task,
      task_id: taskId,
      status: task.status || 'queued',
      progress_text: task.message || task.progress_text || '重跑任务已提交，等待生成...'
    }, resultNodeId);
    scheduleResultPoll(resultNodeId, taskId, 900);
    DesktopHistory.loadHistory().catch(() => {});
    return task;
  }

  function showError(error, resultNodeId = DEFAULT_RESULT_NODE_ID, options = {}) {
    const message = error?.message || String(error || '未知错误');
    showTransientMessage(message, 'error');
    const output = getOutputState(resultNodeId);
    const shouldApplyToOutput = options.applyToOutput === true || !output.taskId || DesktopState.isFailure(output.status);
    if (!shouldApplyToOutput) return;
    const task = {
      task_id: '',
      status: 'failed',
      stage: '',
      progress_text: message,
      error: message
    };
    applyTask(task, resultNodeId, { explicitFocus: true });
  }

  function showTransientMessage(message, tone = 'info') {
    if (!els.deskStatusMessage) return;
    // Feedback about copying/settings/etc. is not a generation task update.
    // Keep an open detail panel (including copy text) bound to its task.
    els.deskStatusMessage.textContent = message || DEFAULT_STATUS_MESSAGE;
    els.deskStatusMessage.dataset.tone = tone;
    scheduleStatusTipPosition();
    if (statusTipOpen) renderStatusTip();
    if (transientTimer) window.clearTimeout(transientTimer);
    transientTimer = window.setTimeout(() => {
      transientTimer = null;
      renderBottomStatus();
    }, 3600);
  }

  let cancelAllInflight = false;

  async function cancelActiveTasks(options = {}) {
    const registry = DesktopCanvas.getTaskRegistry();
    const entries = registry.listCancelable();
    const listed = entries.length;
    if (!listed) { showTransientMessage('没有正在生成的任务。'); return { skipped: 'empty', total: 0 }; }
    const confirmFn = options.confirm || (message => window.confirm(message));
    if (!confirmStopAllTasks(entries, confirmFn)) return { skipped: 'dismissed', total: listed };
    if (cancelAllInflight) return { skipped: 'busy' };
    cancelAllInflight = true;
    try {
      const {total, failed} = await DesktopCanvas.getTaskRegistry().cancelAll();
      if (!total) { showTransientMessage('没有正在生成的任务。'); return { skipped: 'empty', total: 0 }; }
      // Domain cancellation callbacks own pollers. A failed request must keep polling
      // and remain retryable; never stop every module's timers from the status UI.
      if (failed) showTransientMessage(`${total - failed}/${total} 个任务已发送停止请求，${failed} 个取消失败。`);
      else showTransientMessage(total > 1 ? `${total} 个任务已发送停止请求。` : '任务已发送停止请求。');
      DesktopHistory.loadHistory().catch(() => {});
      return { total, failed };
    } finally {
      cancelAllInflight = false;
    }
  }

  function bindActions() {
    els.deskStatusMessage?.addEventListener('click', event => {
      event.stopPropagation();
      toggleStatusTip();
    });
    els.deskStatusTipClose?.addEventListener('click', event => {
      event.stopPropagation();
      closeStatusTip();
      els.deskStatusMessage?.focus();
    });
    els.deskStatusTipFilters?.addEventListener('click', event => {
      event.stopPropagation();
      const button = event.target?.closest?.('[data-status-filter]');
      if (!button || !statusStore) return;
      switchStatusTipFilter(button.dataset.statusFilter);
    });
    els.deskStatusTipDetailEmpty?.addEventListener('click', event => {
      event.stopPropagation();
      const jumpButton = event.target?.closest?.('[data-status-jump]');
      if (!jumpButton || !statusStore) return;
      switchStatusTipFilter(jumpButton.dataset.statusJump);
    });
    els.deskStatusTipClearDone?.addEventListener('click', event => {
      event.stopPropagation();
      if (!statusStore) return;
      const activeFilter = statusStore.getFilter();
      if (activeFilter === 'failed' || activeFilter === 'history') {
        const nowSec = Date.now() / 1000;
        const bucket = activeFilter === 'failed' ? (clearedState.failed ||= {}) : (clearedState.history ||= {});
        statusStore.list(activeFilter).forEach(entry => {
          const evSec = extractTaskEventSeconds(entry.task || {});
          if (entry.taskId || evSec > 0) {
            bucket[entry.key] = Math.max(nowSec, evSec);
          }
        });
        if (!clearedState.bootId && runtimeBoot.bootId) {
          clearedState.bootId = runtimeBoot.bootId;
        }
        saveClearedState();
      }
      statusStore.clearByFilter(activeFilter);
      syncSelectedStatusFromStore({ renderBottom: true });
      renderStatusTip();
    });
    els.deskStatusTipTaskList?.addEventListener('click', event => {
      event.stopPropagation();
      const row = event.target?.closest?.('[data-task-key]');
      if (!row || !statusStore) return;
      statusStore.select(row.dataset.taskKey, { pin: true });
      syncSelectedStatusFromStore({ renderBottom: true });
      renderStatusTip();
    });
    els.deskStatusTipTaskList?.addEventListener('keydown', event => {
      if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return;
      if (!statusStore) return;
      event.preventDefault();
      event.stopPropagation();
      const items = statusStore.list(statusStore.getFilter());
      if (!items.length) return;
      const currentKey = statusStore.getSelected()?.key || '';
      const currentIndex = items.findIndex(item => item.key === currentKey);
      const delta = event.key === 'ArrowDown' ? 1 : -1;
      const nextIndex = currentIndex < 0
        ? 0
        : (currentIndex + delta + items.length) % items.length;
      const nextItem = items[nextIndex];
      if (!nextItem) return;
      statusStore.select(nextItem.key, { pin: true });
      syncSelectedStatusFromStore({ renderBottom: true });
      renderStatusTip();
      const selectorKey = typeof CSS !== 'undefined' && typeof CSS.escape === 'function'
        ? CSS.escape(nextItem.key)
        : nextItem.key;
      els.deskStatusTipTaskList?.querySelector?.(`[data-task-key="${selectorKey}"]`)?.focus?.();
    });
    els.deskStatusTipLocateBtn?.addEventListener('click', event => {
      event.stopPropagation();
      const targetNodeId = String(els.deskStatusTipLocateBtn?.dataset?.nodeId || '').trim();
      if (!targetNodeId) return;
      closeStatusTip();
      window.DesktopCanvas?.selectNode?.(targetNodeId);
    });
    els.deskStatusTipReauthBtn?.addEventListener('click', event => {
      event.stopPropagation();
      closeStatusTip();
      void window.DesktopSettings?.openTab?.('chatgpt-pool', 'web');
    });
    els.deskStatusTipMetaToggle?.addEventListener('click', event => {
      event.stopPropagation();
      statusTipMetaExpanded = !statusTipMetaExpanded;
      syncStatusTipMetaToggle(statusTipMetaRows(getStatusTipTask()));
      scheduleStatusTipPosition();
    });
    els.deskStatusTipCopy?.addEventListener('click', async event => {
      event.stopPropagation();
      try {
        await navigator.clipboard.writeText(statusTipRawText || els.deskStatusTipRaw?.textContent || '');
        showTransientMessage('状态详情已复制。', 'success');
        setStatusTipCopyState('copied');
      } catch (error) {
        showTransientMessage('复制失败。', 'warning');
        setStatusTipCopyState('error');
      }
    });
    document.addEventListener('keydown', event => {
      if (event.key === 'Escape' && statusTipOpen) {
        const returnFocus = Boolean(els.deskStatusTip?.contains?.(document.activeElement || null));
        closeStatusTip();
        if (returnFocus) els.deskStatusMessage?.focus?.();
      }
    });
    document.addEventListener('click', event => {
      if (!statusTipOpen) return;
      const panel = els.deskStatusTip;
      const trigger = els.deskStatusMessage;
      if (panel?.contains(event.target) || trigger?.contains(event.target)) return;
      closeStatusTip();
    });
    els.deskStopBtn?.addEventListener('click', async () => {
      try {
        els.deskStopBtn.disabled = true;
        await cancelActiveTasks();
      } catch (error) {
        showError(error);
      } finally {
        els.deskStopBtn.disabled = false;
      }
    });

    document.addEventListener('click', async event => {
      const batchButton = event.target.closest('[data-batch-pause], [data-batch-cancel]');
      if (batchButton) {
        const node = batchButton.closest('.desk-node[data-node-id]');
        const resultNodeId = node?.dataset.nodeId || DEFAULT_RESULT_NODE_ID;
        const batchAction = batchButton.dataset.batchAction || (batchButton.matches('[data-batch-cancel]') ? 'cancel' : 'pause');
        batchButton.disabled = true;
        controlBatch(resultNodeId, batchAction)
          .catch(error => showError(error, resultNodeId))
          .finally(() => renderActions(resultNodeId));
        return;
      }

      const sendButton = event.target.closest('[data-send-original], #deskSendOriginalBtn');
      if (sendButton) {
        const node = sendButton.closest('.desk-node[data-node-id]');
        const resultNodeId = node?.dataset.nodeId || DEFAULT_RESULT_NODE_ID;
        try {
          const files = getExportFiles(resultNodeId);
          if (!files.length) throw new Error('没有可发送的原图');
          const baseItem = getPrimaryItem(resultNodeId);
          sendButton.disabled = true;
          sendButton.dataset.busy = '1';
          for (let index = 0; index < files.length; index += 1) {
            const file = files[index];
            sendButton.textContent = files.length > 1 ? `发送中 ${index + 1}/${files.length}` : '发送中';
            await DesktopApi.exportTelegram({
              ...baseItem,
              primaryFile: file,
              result_file: file,
              output_file: file
            });
          }
          showTransientMessage(files.length > 1 ? `${files.length} 张原图已发送到 Telegram。` : '原图已发送到 Telegram。');
        } catch (error) {
          showError(error, resultNodeId);
        } finally {
          delete sendButton.dataset.busy;
          renderActions(resultNodeId);
        }
        return;
      }

      const copyButton = event.target.closest('[data-copy-prompt]');
      if (copyButton) {
        const node = copyButton.closest('.desk-node[data-node-id]');
        const resultNodeId = node?.dataset.nodeId || DEFAULT_RESULT_NODE_ID;
        try {
          await navigator.clipboard.writeText(getOutputState(resultNodeId).prompt || DesktopState.state.prompt || '');
          showTransientMessage('提示词已复制。');
        } catch (error) {
          showError(new Error('复制失败'), resultNodeId);
        }
        return;
      }

    });
  }

  async function restoreLastTask() {
    return restoreActiveTasks();
  }

  let taskUnregister = [];
  function init() {
    taskUnregister.forEach(dispose => dispose());
    statusStore = window.DesktopTaskStatusStore?.create?.({ maxHistory: 20 }) || null;
    runtimeBoot = { loaded: false, bootId: '', startedAt: 0, taskIds: new Set() };
    clearedState = loadClearedState('');
    generationEventsCache.clear();
    generationEventsInflight.clear();
    const registry = DesktopCanvas.getTaskRegistry();
    const outputs = window.DesktopTaskOutputAdapter.create({defaultResultNodeId: DEFAULT_RESULT_NODE_ID, getState: () => DesktopState.state,
      isInFlight: status => DesktopState.isInFlight(status), api: () => DesktopApi,
      applyTask, applyBatch: applyBatchSummary, stopTaskPolling: stopResultPolling, stopBatchPolling});
    taskUnregister = ['generation','batch'].map(domain => registry.register(domain, {
      client: () => DesktopApi.tasks[domain],
      ...(domain === 'generation' ? {listCancelable: outputs.listCancelable, showStatus: focusOutputNodeStatus} : {}),
    }));
    collectElements();
    bindActions();
    bindStatusDockLayout();
    const defaultOutput = DesktopState.state.outputs?.[DEFAULT_RESULT_NODE_ID];
    if (defaultOutput?.taskId && outputHasVisibleState(defaultOutput)) {
      applyPersistedOutputSnapshot(DEFAULT_RESULT_NODE_ID, defaultOutput, {
        skipStatusStore: !DesktopState.isInFlight(defaultOutput.status)
      });
    } else {
      resetOutput({ keepTaskId: true });
    }
    startSidecarStatusPolling();
  }


  const telegramResendInflight = new Set();

  async function resendArchivedTelegram(taskId, options = {}) {
    const id = String(taskId || '').trim();
    if (!id) throw new Error('缺少 task_id');
    const retryTask = options.retryTask || DesktopApi.retryTask?.bind(DesktopApi);
    const notify = options.notify || ((message, tone) => showTransientMessage(message, tone || 'info'));
    if (!retryTask) throw new Error('补发接口不可用');
    if (telegramResendInflight.has(id)) return { skipped: 'busy', task_id: id };
    telegramResendInflight.add(id);
    try {
      const task = await retryTask(id);
      if (task?.resent === true) {
        notify(task.message || '已补发到 Telegram，未重新生成。', 'success');
        DesktopHistory?.loadHistory?.().catch(() => {});
        return task;
      }
      throw new Error(task?.message || '补发未完成，未重新生成。');
    } catch (error) {
      notify(error?.message || '补发失败。', 'error');
      throw error;
    } finally {
      telegramResendInflight.delete(id);
    }
  }

  window.DesktopResults = {
    init,
    submitAndTrack,
    submitFromResultNode,
    submitConfigToResult,
    pollTask,
    restoreLastTask,
    restoreActiveTasks,
    loadRuntimeRecentTasks,
    stopPolling,
    showError,
    showTransientMessage,
    reportTaskStatus,
    refreshSidecarStatus,
    refreshOutputConfigStatus,
    resetOutput,
    renderIdleProviderHint,
    applyTask,
    trackRetriedTask,
    resendArchivedTelegram,
    renderActions,
    syncExportAndBatchActions,
    controlBatch,
    cancelActiveTasks
  };
})();
