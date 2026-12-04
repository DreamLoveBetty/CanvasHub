// Concurrent task status store for the desktop footer and status popover.
// Pure state only: no DOM access, timers, polling or network calls.
(function () {
  const BUSY_STATUSES = new Set([
    'queued',
    'submitting',
    'preparing',
    'processing',
    'running',
    'cancelling',
    'fallback_running'
  ]);
  const FAILURE_STATUSES = new Set(['failed', 'telegram_failed', 'interrupted']);
  const SUCCESS_STATUSES = new Set(['succeeded', 'success', 'succeeded_no_telegram']);
  const WARNING_STATUSES = new Set(['partial']);
  const CANCELED_STATUSES = new Set(['canceled', 'cancelled']);

  function classifyCategory(status, tone) {
    const normalizedStatus = String(status || 'idle').trim().toLowerCase();
    const normalizedTone = String(tone || '').trim().toLowerCase();
    if (normalizedTone === 'error' || FAILURE_STATUSES.has(normalizedStatus)) return 'error';
    if (BUSY_STATUSES.has(normalizedStatus)) return 'busy';
    if (normalizedTone === 'warning' || WARNING_STATUSES.has(normalizedStatus)) return 'warning';
    if (SUCCESS_STATUSES.has(normalizedStatus)) return 'success';
    if (CANCELED_STATUSES.has(normalizedStatus)) return 'canceled';
    if (normalizedTone === 'busy') return 'busy';
    if (normalizedTone === 'success') return 'success';
    return 'info';
  }

  function filterForCategory(category) {
    if (category === 'busy') return 'active';
    if (category === 'error') return 'failed';
    return 'history';
  }

  function resolveIdentity(task = {}) {
    const taskId = String(task.task_id || task.taskId || task.id || task.batch_id || '').trim();
    const domain = String(task.task_domain || task.domain || task.type || 'generation').trim() || 'generation';
    const nodeId = String(task.node_id || task.nodeId || '').trim();
    if (taskId) {
      return { key: `task:${taskId}`, taskId, domain, nodeId };
    }
    if (nodeId) {
      return { key: `node:${domain}:${nodeId}`, taskId: '', domain, nodeId };
    }
    return { key: `node:${domain}:global`, taskId: '', domain, nodeId: '' };
  }

  function isIdlePlaceholder(task = {}, category) {
    const status = String(task.status || 'idle').trim().toLowerCase();
    const hasIdentity = Boolean(String(task.task_id || task.taskId || task.id || task.batch_id || '').trim());
    const hasError = Boolean(task.error || task.display_error || task.raw_error || task.raw_detail);
    return status === 'idle' && category === 'info' && !hasIdentity && !hasError;
  }

  function mergeTaskMetadata(previousTask, nextTask) {
    if (!previousTask) return { ...nextTask };
    const merged = { ...nextTask };
    for (const field of ['node_id', 'node_title', 'operation_label', 'provider_route', 'detail_title']) {
      if (!merged[field] && previousTask[field]) {
        merged[field] = previousTask[field];
      }
    }
    return merged;
  }

  function defaultToneForCategory(category, fallbackTone) {
    if (category === 'error') return 'error';
    if (category === 'warning') return 'warning';
    if (category === 'success') return 'success';
    if (category === 'busy') return fallbackTone || 'info';
    return fallbackTone || 'info';
  }

  function create(options = {}) {
    const maxHistory = Math.max(1, Number(options.maxHistory || 20));
    const entries = new Map();
    let seq = 0;
    let selectedKey = '';
    let pinnedByUser = false;
    let filter = 'active';

    function sortComparator(a, b) {
      const rank = entry => (entry.category === 'busy' ? 0 : (entry.category === 'error' ? 1 : 2));
      const diff = rank(a) - rank(b);
      if (diff !== 0) return diff;
      if (b.updatedAt !== a.updatedAt) return b.updatedAt - a.updatedAt;
      return b.seq - a.seq;
    }

    function normalizeFilter(targetFilter) {
      const value = String(targetFilter || '').trim().toLowerCase();
      if (value === 'failed' || value === 'error') return 'failed';
      if (value === 'history' || value === 'done' || value === 'completed') return 'history';
      if (value === 'active' || value === 'busy' || value === 'running') return 'active';
      return 'active';
    }

    function list(targetFilter = filter) {
      const activeFilter = normalizeFilter(targetFilter);
      const items = [...entries.values()].sort(sortComparator);
      if (activeFilter === 'failed') return items.filter(item => item.category === 'error');
      if (activeFilter === 'history') return items.filter(item => item.category !== 'busy' && item.category !== 'error');
      return items.filter(item => item.category === 'busy');
    }

    function counts() {
      let active = 0;
      let failed = 0;
      let history = 0;
      let unreadFailed = 0;
      entries.forEach(entry => {
        if (entry.category === 'busy') {
          active += 1;
        } else if (entry.category === 'error') {
          failed += 1;
          if (entry.unreadError) unreadFailed += 1;
        } else {
          history += 1;
        }
      });
      return { total: entries.size, active, failed, history, terminal: failed + history, unreadFailed };
    }

    function resolveOpenFilter() {
      const summary = counts();
      if (summary.unreadFailed > 0) return 'failed';
      return 'active';
    }

    function pruneHistory() {
      const terminal = [...entries.values()]
        .filter(entry => entry.category !== 'busy' && entry.key !== selectedKey)
        .sort((a, b) => (a.updatedAt - b.updatedAt) || (a.seq - b.seq));
      const totalTerminal = [...entries.values()].filter(entry => entry.category !== 'busy').length;
      let removeCount = totalTerminal - maxHistory;
      for (let i = 0; i < terminal.length && removeCount > 0; i += 1) {
        entries.delete(terminal[i].key);
        removeCount -= 1;
      }
    }

    function promotePlaceholder({ key, taskId, domain, nodeId }) {
      if (!taskId || !nodeId) return;
      for (const [existingKey, existingEntry] of [...entries.entries()]) {
        if (
          !existingEntry.taskId
          && existingEntry.nodeId === nodeId
          && (existingEntry.domain === domain || domain === 'generation' || existingEntry.domain === 'generation')
        ) {
          entries.delete(existingKey);
          if (selectedKey === existingKey) selectedKey = key;
        }
      }
    }

    function upsert(task = {}, meta = {}) {
      const source = task && typeof task === 'object' ? task : {};
      const explicitFocus = Boolean(meta.explicitFocus || source.explicit_focus);
      const pinFocus = Boolean(meta.pin);
      const isTipOpen = Boolean(meta.isTipOpen);
      const isSeed = Boolean(meta.seed);
      const category = classifyCategory(source.status, meta.tone);

      if (isIdlePlaceholder(source, category)) {
        return getSelected();
      }

      const identity = resolveIdentity(source);
      promotePlaceholder(identity);

      const prev = entries.get(identity.key) || null;
      const prevCategory = prev ? prev.category : '';
      const mergedTask = mergeTaskMetadata(prev?.task, source);
      const message = String(
        meta.message
        || mergedTask.display_error
        || mergedTask.progress_text
        || mergedTask.message
        || mergedTask.error
        || ''
      ).trim();
      const tone = meta.tone || defaultToneForCategory(category, 'info');
      const now = Number(meta.updatedAt || meta.now || Date.now());
      seq += 1;

      const entry = {
        key: identity.key,
        taskId: identity.taskId,
        domain: identity.domain,
        nodeId: identity.nodeId,
        category,
        tone,
        message,
        updatedAt: now,
        seq,
        unreadError: category === 'error'
          ? (isSeed
            ? (prev ? prev.unreadError : false)
            : (isTipOpen && (selectedKey === identity.key || explicitFocus) ? false : (prev?.category === 'error' ? prev.unreadError : true)))
          : false,
        task: mergedTask
      };
      entries.set(identity.key, entry);

      const sameOpenFilter = !isTipOpen || filter === filterForCategory(category);
      const currentSelected = entries.get(selectedKey) || null;
      if (explicitFocus) {
        selectedKey = entry.key;
        if (pinFocus) pinnedByUser = true;
        else pinnedByUser = false;
        if (isTipOpen && entry.category === 'error') entry.unreadError = false;
      } else if (!currentSelected) {
        selectedKey = entry.key;
      } else if (selectedKey === entry.key) {
        if (isTipOpen && entry.category === 'error') entry.unreadError = false;
      } else if (!(pinnedByUser && isTipOpen) && sameOpenFilter) {
        const newlyFailed = prevCategory !== 'error' && entry.category === 'error';
        if (newlyFailed && !isSeed) {
          selectedKey = entry.key;
          if (isTipOpen) entry.unreadError = false;
        } else if (currentSelected.category !== 'error') {
          const isNewTask = !prev;
          if (isNewTask && entry.category === 'busy' && !currentSelected.unreadError) {
            selectedKey = entry.key;
          } else if (currentSelected.category !== 'busy' && entry.category === 'busy') {
            selectedKey = entry.key;
          }
        }
      }

      pruneHistory();
      return getSelected();
    }

    function getSelected() {
      if (selectedKey && entries.has(selectedKey)) {
        return entries.get(selectedKey);
      }
      const ordered = [...entries.values()].sort(sortComparator);
      selectedKey = ordered[0]?.key || '';
      return ordered[0] || null;
    }

    function select(key, optionsArg = {}) {
      const targetKey = String(key || '').trim();
      if (!targetKey || !entries.has(targetKey)) return getSelected();
      selectedKey = targetKey;
      pinnedByUser = optionsArg.pin !== false;
      const entry = entries.get(targetKey);
      if (entry.category === 'error') entry.unreadError = false;
      return entry;
    }

    function selectByNode(nodeId) {
      const targetNodeId = String(nodeId || '').trim();
      if (!targetNodeId) return null;
      const matched = [...entries.values()]
        .filter(entry => entry.nodeId === targetNodeId)
        .sort(sortComparator)[0];
      if (!matched) return null;
      selectedKey = matched.key;
      pinnedByUser = false;
      return matched;
    }

    function setFilter(nextFilter) {
      filter = normalizeFilter(nextFilter);
      return filter;
    }

    function getFilter() {
      return filter;
    }

    function clearPin() {
      pinnedByUser = false;
    }

    function markSelectedRead() {
      const selected = getSelected();
      if (selected && selected.unreadError) {
        selected.unreadError = false;
      }
    }

    function clearByFilter(targetFilter) {
      const normalized = normalizeFilter(targetFilter);
      if (normalized === 'active') return getSelected();
      for (const [key, entry] of [...entries.entries()]) {
        if (normalized === 'failed' && entry.category === 'error') {
          entries.delete(key);
        } else if (normalized === 'history' && entry.category !== 'busy' && entry.category !== 'error') {
          entries.delete(key);
        }
      }
      if (!entries.has(selectedKey)) {
        const next = [...entries.values()].sort(sortComparator)[0];
        selectedKey = next?.key || '';
        pinnedByUser = false;
      }
      return getSelected();
    }

    function clearFailed() {
      return clearByFilter('failed');
    }

    function clearHistory() {
      return clearByFilter('history');
    }

    function clearTerminal() {
      for (const [key, entry] of [...entries.entries()]) {
        if (entry.category !== 'busy') entries.delete(key);
      }
      if (!entries.has(selectedKey)) {
        const next = [...entries.values()].sort(sortComparator)[0];
        selectedKey = next?.key || '';
        pinnedByUser = false;
      }
      return getSelected();
    }

    function prune(predicate) {
      if (typeof predicate !== 'function') return getSelected();
      for (const [key, entry] of [...entries.entries()]) {
        if (predicate(entry, key)) {
          entries.delete(key);
        }
      }
      if (!entries.has(selectedKey)) {
        const next = [...entries.values()].sort(sortComparator)[0];
        selectedKey = next?.key || '';
        pinnedByUser = false;
      }
      return getSelected();
    }

    function resetIdle() {
      entries.clear();
      selectedKey = '';
      pinnedByUser = false;
    }

    function formatBottomBar(defaultMessage = '就绪') {
      const summary = counts();
      const selected = getSelected();
      if (!selected) {
        return { message: defaultMessage, tone: 'info', counts: summary, multi: false };
      }
      const baseMessage = selected.message || selected.task?.progress_text || defaultMessage;
      const multiActive = summary.active >= 2 || (summary.active >= 1 && summary.failed >= 1);
      let message = baseMessage;
      if (multiActive) {
        const prefixParts = [];
        if (summary.active > 0) prefixParts.push(`运行 ${summary.active}`);
        if (summary.failed > 0) prefixParts.push(`失败 ${summary.failed}`);
        message = `${prefixParts.join(' · ')}｜${baseMessage}`;
      }
      let tone = selected.tone || 'info';
      if (summary.unreadFailed > 0 || selected.category === 'error') {
        tone = 'error';
      } else if (summary.failed > 0 && summary.active > 0) {
        tone = 'warning';
      }
      return { message, tone, counts: summary, multi: summary.total > 1 };
    }

    return Object.freeze({
      upsert,
      list,
      counts,
      getSelected,
      select,
      selectByNode,
      setFilter,
      getFilter,
      filterForCategory,
      resolveOpenFilter,
      clearPin,
      isPinned: () => pinnedByUser,
      markSelectedRead,
      clearByFilter,
      clearFailed,
      clearHistory,
      clearTerminal,
      prune,
      resetIdle,
      formatBottomBar
    });
  }

  window.DesktopTaskStatusStore = Object.freeze({ create, resolveIdentity, classifyCategory, filterForCategory });
})();
