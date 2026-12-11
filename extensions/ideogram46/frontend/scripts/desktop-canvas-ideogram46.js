// Ideogram 4.6 MLX BF16 canvas node controller.
(function () {
  function create({
    model: M,
    api,
    getCanvas,
    getNodeState,
    getNodeElement,
    getImageReferences,
    getTextNodes,
    getPrompt,
    materializeText,
    addNode,
    connectNodes,
    setImageFromResult,
    applyNodeLayout,
    updateLinkPath,
    saveState,
    reportStatus,
    progressView,
    openModelTools,
  } = {}) {
    const sessions = new Map();
    let status = null;
    let loading = null;

    const esc = value => String(value ?? '').replace(/[&<>"']/g, char => (
      { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[char]
    ));
    const terminal = value => ['succeeded', 'succeeded_no_telegram', 'telegram_failed', 'failed', 'canceled', 'cancelled'].includes(value);
    const live = s => sessions.get(s.id) === s && getNodeState(s.id) === s.node && getNodeElement(s.id) === s.el;
    const ready = () => Boolean(status?.ready);
    const busy = s => Boolean(s.pending || s.starting) || M.active(s.node.status);
    const modeLabel = node => (node.mode === 'edit' ? '图像编辑 · 多参考' : '标准生成 · 文生图');

    function syncMode(node) {
      node.mode = M.resolveMode(node, getCanvas?.());
      M.normalize(node);
    }

    const keyOf = (ref, index) => String(ref.id || ref.sourceNodeId || `reference-${index}`);

    function refsFor(s) {
      const refs = getImageReferences(s.id) || [];
      const keyed = refs.map((ref, index) => ({ ref, key: keyOf(ref, index) }));
      const order = s.node.referenceOrder || [];
      return [...keyed].sort((a, b) => {
        const ai = order.indexOf(a.key);
        const bi = order.indexOf(b.key);
        return (ai < 0 ? order.length + keyed.indexOf(a) : ai) - (bi < 0 ? order.length + keyed.indexOf(b) : bi);
      });
    }

    const optionsHtml = (items, selected) => items.map(([id, label]) => (
      `<option value="${esc(id)}"${String(selected) === String(id) ? ' selected' : ''}>${esc(label)}</option>`
    )).join('');

    const sizeOptions = selected => optionsHtml(
      [...new Set([512, 640, 768, 832, 896, 912, 960, 1024, 1136, 1280, 1360, 1536, 2048, selected])]
        .sort((a, b) => a - b)
        .map(v => [v, v]),
      selected
    );

    function llmSummaryText() {
      const llm = status?.llm_config || {};
      const parts = [llm.provider, llm.model].filter(Boolean);
      return parts.length ? `画布 LLM (${parts.join(' · ')})` : '画布 LLM API';
    }

    function nodeHtml(node) {
      syncMode(node);
      const showBanner = Boolean(status && !status.ready);
      const bannerText = showBanner ? (status.reasons?.[0] || 'Ideogram 4.6 权重未配置') : '';
      return `<section class="desk-node desk-node--ideogram46 desk-glass" data-node-id="${esc(node.id)}" aria-label="Ideogram 4.6 节点">
        <header class="desk-node__header desk-ideogram46__header" data-node-drag-handle>
          <div>
            <p class="desk-node__eyebrow">本地图像生成 / 局部编辑</p>
            <h2>Ideogram 4.6 · MLX</h2>
          </div>
          <div class="desk-node-tools">
            <span class="desk-status-pill" data-ideogram46-status>检查环境</span>
            <button type="button" class="desk-node-delete" data-node-delete aria-label="删除 Ideogram 4.6 节点" title="删除 Ideogram 4.6 节点">
              <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7h16"></path><path d="M9 7V4h6v3"></path><path d="m7 7 1 13h8l1-13"></path><path d="M10 11v5M14 11v5"></path></svg>
            </button>
          </div>
        </header>
        <button class="desk-port desk-port--in" data-port="in" data-node-id="${esc(node.id)}" aria-label="连接提示词或参考图"></button>
        <button class="desk-port desk-port--out" data-port="out" data-node-id="${esc(node.id)}" aria-label="连接生成图片"></button>
        <div class="desk-ideogram46__body" data-node-drag-ignore>
          <div class="desk-ideogram46__banner" data-ideogram46-banner ${showBanner ? '' : 'hidden'}>
            <span data-ideogram46-banner-text>${esc(bannerText)}</span>
            <button type="button" class="desk-key" data-ideogram46-open-settings>前往模型工具</button>
          </div>
          <div class="desk-param-grid desk-ideogram46__grid desk-ideogram46__grid--model">
            <label>
              <span>工作模式 · 自动识别</span>
              <input class="desk-select desk-ideogram46__mode" type="text" data-ideogram46-mode readonly value="${modeLabel(node)}" title="仅连接文本为文生图，接入参考图自动切换为图像编辑。">
            </label>
            <label>
              <span>Magic Prompt</span>
              <select class="desk-select" data-ideogram46-field="magicPromptMode">${optionsHtml(M.MAGIC_PROMPT_MODES, node.magicPromptMode)}</select>
            </label>
          </div>
          <div class="desk-param-grid desk-ideogram46__grid desk-ideogram46__grid--params">
            <label><span>画幅比例</span><select class="desk-select" data-ideogram46-field="ratio">${optionsHtml([...M.PRESET_RATIOS.map(x => [x, x]), ['custom', '自定义']], node.ratio)}</select></label>
            <label><span>宽度</span><select class="desk-select" data-ideogram46-field="imageWidth">${sizeOptions(node.imageWidth)}</select></label>
            <label><span>高度</span><select class="desk-select" data-ideogram46-field="imageHeight">${sizeOptions(node.imageHeight)}</select></label>
            <label><span>步数</span><input class="desk-number" type="number" min="${M.MIN_STEPS}" max="${M.MAX_STEPS}" value="${node.steps}" data-ideogram46-field="steps" title="官方默认 12 步（BF16，无步间缓存）。"></label>
            <label><span>张数</span><input class="desk-number" type="number" min="1" max="4" value="${node.imageCount}" data-ideogram46-field="imageCount"></label>
            <label class="desk-ideogram46__seed"><span>Seed</span><input class="desk-number" type="text" inputmode="numeric" placeholder="随机" value="${esc(node.seed)}" data-ideogram46-field="seed"></label>
          </div>
          <section class="desk-ideogram46__references" data-ideogram46-references${node.mode === 'edit' ? '' : ' hidden'} aria-label="参考图顺序"></section>
          <footer class="desk-input-footer desk-ideogram46__footer">
            <div class="desk-pill-row desk-ideogram46__meta">
              <span data-ideogram46-inputs>画布连线 · 文本 0 · 参考图 0</span>
              <span data-ideogram46-runtime>正在检查共享环境…</span>
            </div>
            <div class="desk-output-controls desk-output-controls--input">
              <label class="desk-switch" data-ideogram46-snapback-control title="编辑模式下锁定未改区域像素并进行 LAB 色彩过渡匹配，有效防止背景与人脸漂移。"${node.mode === 'edit' ? '' : ' hidden'}>
                <input type="checkbox" data-ideogram46-snapback ${node.snapback ? 'checked' : ''}><span></span><em>Snapback 局部保真</em>
              </label>
              <label class="desk-switch">
                <input type="checkbox" data-ideogram46-telegram ${node.telegramEnabled ? 'checked' : ''}><span></span><em>发送到 Telegram</em>
              </label>
            </div>
            <div class="desk-action-row">
              <button type="button" class="desk-generation-action" data-ideogram46-run>
                <svg viewBox="0 0 24 24" aria-hidden="true"><path d="m13.5 2-9 12h6l-1 8 10-13h-7z"></path></svg>
                <span class="desk-generation-action__label">开始生成</span>
              </button>
              <button type="button" class="desk-button" data-ideogram46-resend hidden>补发</button>
            </div>
          </footer>
        </div>
        <div class="desk-progress-float desk-ideogram46__progress" data-ideogram46-progress hidden role="status">
          <div class="desk-progress-float__panel">
            <div class="desk-progress-float__bar">
              <span data-progress-bar data-ideogram46-bar></span>
              <strong class="desk-progress-float__percent" data-ideogram46-percent>处理中</strong>
            </div>
            <span class="desk-progress-float__stage" data-ideogram46-stage>Ideogram 4.6 任务进行中</span>
          </div>
        </div>
      </section>`;
    }

    function referenceHtml(s) {
      const refs = refsFor(s);
      if (!refs.length) return '<span>请连接参考图，编辑模式以第 1 张为主体参考图。</span>';
      return refs.map(({ ref, key }, index) => (
        `<div class="desk-ideogram46__reference"><span title="${esc(ref.name || ref.title || key)}">Image ${index + 1} · ${esc(ref.name || ref.title || '参考图')}</span><button class="desk-button" data-ideogram46-ref-up="${index}" ${index === 0 ? 'disabled' : ''} aria-label="将参考图 ${index + 1} 前移">←</button><button class="desk-button" data-ideogram46-ref-down="${index}" ${index === refs.length - 1 ? 'disabled' : ''} aria-label="将参考图 ${index + 1} 后移">→</button></div>`
      )).join('');
    }

    function feedback(s, message = '', tone = 'info') {
      if (!live(s)) return;
      const task = s.job || {};
      const stage = message || task.progress_text || task.error || 'Ideogram 4.6 任务';
      reportStatus?.({
        message: `Ideogram 4.6 · ${stage}`,
        tone,
        task: {
          ...task,
          task_id: s.node.jobId || '',
          node_id: s.id,
          node_title: `Ideogram 4.6 · ${s.id.slice(-6)}`,
          operation_label: 'Ideogram 4.6 本地生成',
          provider_route: 'ideogram46-mlx-bf16',
          status: s.node.status,
          status_label: stage,
          detail_title: 'Ideogram 4.6 任务状态',
          progress_text: stage,
          raw_detail: task.error || message || stage,
        },
      });
    }

    function paint(s) {
      if (!live(s)) return;
      syncMode(s.node);
      const node = s.node;
      const isBusy = busy(s);
      const isReady = ready();

      const modeEl = s.el.querySelector('[data-ideogram46-mode]');
      if (modeEl) modeEl.value = modeLabel(node);

      const banner = s.el.querySelector('[data-ideogram46-banner]');
      const bannerText = s.el.querySelector('[data-ideogram46-banner-text]');
      const showBanner = Boolean(status && !isReady);
      if (banner) banner.hidden = !showBanner;
      if (bannerText) bannerText.textContent = showBanner ? (status.reasons?.[0] || 'Ideogram 4.6 权重或环境未就绪') : '';

      const badge = s.el.querySelector('[data-ideogram46-status]');
      const labels = {
        queued: '排队中',
        processing: '生成中',
        submitting: '提交中',
        succeeded: '已完成',
        succeeded_no_telegram: '已归档',
        telegram_failed: '已生成，未发送',
        failed: '失败',
        canceled: '已停止',
        idle: '就绪',
      };
      if (badge) {
        badge.textContent = s.starting && !s.pending
          ? '准备中'
          : isBusy
            ? (labels[node.status] || '处理中')
            : !status
              ? '检查环境'
              : isReady
                ? (labels[node.status] || '就绪')
                : '未配置';
        badge.classList.toggle('is-success', isReady && !isBusy && !['failed', 'canceled', 'telegram_failed'].includes(node.status));
        badge.classList.toggle('is-busy', isBusy);
        badge.classList.toggle('is-error', node.status === 'failed' || (Boolean(status) && !isReady));
        badge.classList.toggle('is-canceled', node.status === 'canceled');
      }

      const runBtn = s.el.querySelector('[data-ideogram46-run]');
      if (runBtn) {
        runBtn.disabled = Boolean(s.pending || s.starting);
        const label = runBtn.querySelector('span');
        if (label) {
          label.textContent = s.starting && !s.pending
            ? '准备中'
            : isBusy
              ? '停止生成'
              : node.status === 'telegram_failed'
                ? '再次生成'
                : node.status === 'failed'
                  ? '重试生成'
                  : '开始生成';
        }
      }

      const resendBtn = s.el.querySelector('[data-ideogram46-resend]');
      if (resendBtn) {
        resendBtn.hidden = node.status !== 'telegram_failed';
        resendBtn.disabled = Boolean(s.pending || s.starting);
      }

      const refs = refsFor(s);
      const inputs = getTextNodes?.(s.id) || [];
      const inputEl = s.el.querySelector('[data-ideogram46-inputs]');
      if (inputEl) inputEl.textContent = `画布连线 · 文本 ${inputs.length} · 参考图 ${refs.length}`;

      const runtimeEl = s.el.querySelector('[data-ideogram46-runtime]');
      if (runtimeEl) {
        if (!status) {
          runtimeEl.textContent = '正在检查共享环境…';
        } else if (isReady) {
          const mp = node.magicPromptMode === 'api' ? llmSummaryText() : '直通提示词';
          runtimeEl.textContent = `BF16 · ${node.steps} 步 · ${mp}${status.warm ? ' · 已热载入' : ''}`;
        } else {
          runtimeEl.textContent = status.reasons?.[0] || '请先在设置中心绑定本地权重';
        }
        runtimeEl.classList.toggle('is-success', isReady && !isBusy);
        runtimeEl.classList.toggle('is-busy', isBusy);
        runtimeEl.classList.toggle('is-error', node.status === 'failed' || (Boolean(status) && !isReady));
      }

      const snapControl = s.el.querySelector('[data-ideogram46-snapback-control]');
      if (snapControl) snapControl.hidden = node.mode !== 'edit';
      const refEl = s.el.querySelector('[data-ideogram46-references]');
      if (refEl) {
        refEl.hidden = node.mode !== 'edit';
        refEl.innerHTML = referenceHtml(s);
      }

      const progressEl = s.el.querySelector('[data-ideogram46-progress]');
      if (progressEl) {
        progressEl.hidden = !isBusy;
        progressEl.classList.toggle('is-visible', isBusy);
        if (isBusy) {
          const amount = Math.min(98, Math.max(2, Number(s.job?.progress || 4)));
          progressEl.style.setProperty('--progress-percent', amount + '%');
          const bar = s.el.querySelector('[data-ideogram46-bar]');
          const pct = s.el.querySelector('[data-ideogram46-percent]');
          const stg = s.el.querySelector('[data-ideogram46-stage]');
          if (bar) bar.style.width = amount + '%';
          if (pct) pct.textContent = `${amount}%`;
          if (stg) stg.textContent = s.job?.progress_text || 'Ideogram 4.6 推理中';
        }
        const task = s.starting ? null : s.job;
        progressView?.update(progressEl, {
          visible: isBusy,
          running: isBusy,
          taskId: node.jobId,
          percent: task?.progress ?? null,
          title: task?.progress_text || 'Ideogram 4.6 推理中',
          detail: 'Ideogram 4.6 · MLX BF16',
          startedAt: task?.started_at || task?.created_at || s.progressStartedAt,
          finishedAt: task?.finished_at,
        }, s.el);
      }

      s.el.querySelectorAll('.desk-ideogram46__body :is(input, select)').forEach(el => {
        el.disabled = isBusy;
      });
      s.el.querySelectorAll('[data-ideogram46-ref-up], [data-ideogram46-ref-down]').forEach(btn => {
        if (isBusy) btn.disabled = true;
      });
    }

    function syncControls(s) {
      for (const key of ['magicPromptMode', 'ratio', 'imageWidth', 'imageHeight', 'steps', 'imageCount', 'seed']) {
        const input = s.el.querySelector(`[data-ideogram46-field="${key}"]`);
        if (!input) continue;
        if (['imageWidth', 'imageHeight'].includes(key)) input.innerHTML = sizeOptions(s.node[key]);
        input.value = String(s.node[key] ?? '');
      }
      const sb = s.el.querySelector('[data-ideogram46-snapback]');
      if (sb) sb.checked = s.node.snapback !== false;
      const tg = s.el.querySelector('[data-ideogram46-telegram]');
      if (tg) tg.checked = s.node.telegramEnabled === true;
      window.DesktopSelect?.refreshAll?.();
      paint(s);
    }

    async function loadResources(force = false) {
      if (loading && !force) return loading;
      loading = api.status(force)
        .then(st => {
          status = st;
          sessions.forEach(paint);
          return st;
        })
        .catch(error => {
          sessions.forEach(s => feedback(s, error.message, 'error'));
          throw error;
        })
        .finally(() => { loading = null; });
      return loading;
    }

    async function publish(s, task, onlyTarget = '') {
      if (!live(s) || !task.image_paths?.length || s.publishing) return;
      s.publishing = true;
      try {
        const edges = (getCanvas().edges || []).filter(edge => edge.from === s.id && getNodeState(edge.to)?.type === 'image');
        if (onlyTarget && !edges.some(edge => edge.to === onlyTarget)) return;
        const created = new Set();
        let previous = edges.length ? getNodeState(edges.at(-1).to) : null;
        if (!onlyTarget) {
          for (let index = edges.length; index < task.image_paths.length; index++) {
            const id = addNode('image');
            const image = getNodeState(id);
            if (!image) continue;
            Object.assign(image, M.outputPosition(s.node, previous));
            applyNodeLayout?.(id);
            connectNodes(s.id, id, { quiet: true, outputSlot: index });
            created.add(id);
            edges.push((getCanvas().edges || []).find(edge => edge.from === s.id && edge.to === id));
          }
        }
        for (const edge of onlyTarget ? edges.filter(e => e.to === onlyTarget) : edges) {
          if (!live(s)) return;
          const image = getNodeState(edge?.to);
          if (!image) continue;
          const slot = Number.isInteger(Number(edge.outputSlot)) ? Number(edge.outputSlot) : edges.indexOf(edge);
          await setImageFromResult(edge.to, s.id, {
            imagePaths: task.image_paths,
            files: task.result_files,
            primaryFile: task.result_file,
            taskId: task.task_id,
            prompt: task.prompt,
            type: 'ideogram46',
          }, slot);
          if (!live(s)) return;
          if (created.has(edge.to) && getNodeState(edge.to) === image) {
            Object.assign(image, M.outputPosition(s.node, previous));
            applyNodeLayout?.(edge.to);
            previous = image;
          }
        }
        if (created.size && live(s)) updateLinkPath?.();
        if (live(s)) {
          s.node.resultJobId = task.task_id;
          saveState?.();
        }
      } finally {
        s.publishing = false;
      }
    }

    async function poll(s) {
      clearTimeout(s.timer);
      const id = s.node.jobId;
      const epoch = s.epoch || 0;
      if (!id || !live(s)) return;
      try {
        const task = await api.job(id);
        if (!live(s) || s.node.jobId !== id || (s.epoch || 0) !== epoch) return;
        s.job = task;
        s.node.status = task.status;
        if (task.result_files?.length && ['succeeded', 'succeeded_no_telegram', 'telegram_failed'].includes(task.status)) {
          await publish(s, task);
        }
        paint(s);
        feedback(s, '', task.error ? 'error' : 'info');
        saveState?.();
        if (!terminal(task.status)) s.timer = setTimeout(() => poll(s), 1500);
      } catch (error) {
        if (live(s) && s.node.jobId === id) {
          feedback(s, error.message, 'error');
          if (!terminal(s.node.status)) s.timer = setTimeout(() => poll(s), 3000);
        }
      }
    }

    async function run(s) {
      if (s.pending || s.starting) return;
      if (M.active(s.node.status)) {
        if (s.node.jobId) {
          s.pending = true;
          try {
            await api.cancel(s.node.jobId);
          } catch (error) {
            feedback(s, error.message, 'error');
          } finally {
            s.pending = false;
            poll(s);
          }
        }
        return;
      }

      s.progressStartedAt = Date.now();
      s.starting = true;
      paint(s);
      try {
        const latestStatus = await loadResources(true);
        if (!live(s)) return;
        if (!latestStatus?.ready) {
          throw new Error(latestStatus?.reasons?.[0] || 'Ideogram 4.6 权重或环境未就绪，请先前往模型工具检查');
        }
        const sourcesForPrompt = getTextNodes?.(s.id) || [];
        if (!sourcesForPrompt.some(node => String(materializeText?.(node) || '').trim())) {
          throw new Error('请连接含有提示词的文本节点');
        }
        const prompt = String(getPrompt?.(s.id) || '').trim();
        const refs = refsFor(s);
        if (M.missingInputIds(s.node, getCanvas?.(), refs.map(({ ref }) => ref)).length) {
          throw new Error('连接的参考图节点尚无可读取内容，请先加载图片或完成导出');
        }
        if (refs.length > M.MAX_REFERENCES) {
          throw new Error(`最多连接 ${M.MAX_REFERENCES} 张参考图`);
        }

        const mode = refs.length ? 'edit' : 'text';
        const sources = refs.map(({ ref }) => ({
          source: ref.base64 || ref.imageData || ref.imageUrl || ref.url,
          name: ref.name || 'reference.png',
        }));

        const request = {
          prompt,
          mode,
          aspect_ratio: s.node.ratio,
          width: s.node.imageWidth,
          height: s.node.imageHeight,
          steps: s.node.steps,
          image_count: s.node.imageCount,
          seed: s.node.seed || 'random',
          magic_prompt_mode: s.node.magicPromptMode,
          snapback: mode === 'edit' ? s.node.snapback !== false : false,
          telegram_enabled: s.node.telegramEnabled === true,
        };

        s.pending = true;
        s.epoch = (s.epoch || 0) + 1;
        clearTimeout(s.timer);
        s.node.jobId = '';
        s.node.status = 'submitting';
        s.job = null;
        paint(s);

        const tokens = [];
        for (const { source, name } of sources) {
          if (!source) throw new Error('连接的参考图尚无可读取内容');
          const blob = await api.sourceBlob(source);
          if (!live(s)) return;
          const reply = await api.uploadImage(blob, name);
          if (!live(s)) return;
          tokens.push(reply.upload_token);
        }

        const reply = await api.submit({ ...request, reference_upload_tokens: tokens });
        if (!live(s)) return;
        s.node.jobId = reply.task_id;
        s.node.resultJobId = '';
        s.node.status = reply.status || 'queued';
        saveState?.();
      } catch (error) {
        if (live(s)) {
          s.node.status = 'failed';
          s.notice = error.message;
          feedback(s, error.message, 'error');
        }
      } finally {
        s.starting = false;
        if (live(s)) {
          s.pending = false;
          paint(s);
          saveState?.();
          if (s.node.jobId && M.active(s.node.status)) poll(s);
        }
      }
    }

    function change(s, input) {
      if (busy(s)) return;
      const node = s.node;
      if (input.matches('[data-ideogram46-telegram]')) {
        node.telegramEnabled = input.checked;
      } else if (input.matches('[data-ideogram46-snapback]')) {
        node.snapback = input.checked;
      } else if (input.dataset.ideogram46Field) {
        const key = input.dataset.ideogram46Field;
        if (key === 'ratio') {
          node.ratio = input.value;
          const dims = M.dimensionsForRatio(input.value);
          if (dims) {
            node.imageWidth = dims.width;
            node.imageHeight = dims.height;
          }
        } else if (key === 'mode') {
          return;
        } else if (['imageWidth', 'imageHeight', 'steps', 'imageCount'].includes(key)) {
          node[key] = Number(input.value);
          if (key === 'imageWidth' || key === 'imageHeight') {
            node.ratio = M.ratioFromDimensions(
              M.snap16(node.imageWidth, 1024),
              M.snap16(node.imageHeight, 1024)
            );
          }
        } else {
          node[key] = input.value;
        }
        M.normalize(node);
        if (['ratio', 'imageWidth', 'imageHeight', 'steps', 'imageCount', 'magicPromptMode', 'seed'].includes(key)) {
          syncControls(s);
        }
      } else {
        return;
      }
      M.normalize(node);
      saveState?.();
      paint(s);
    }

    function mount(node) {
      const el = getNodeElement(node.id);
      if (!el || sessions.has(node.id)) return;
      M.normalize(node);
      const s = { id: node.id, node, el, abort: new AbortController() };
      sessions.set(node.id, s);
      el.addEventListener('click', event => {
        if (event.target.closest('[data-ideogram46-open-settings]')) {
          openModelTools?.();
          return;
        }
        const move = event.target.closest('[data-ideogram46-ref-up],[data-ideogram46-ref-down]');
        if (move) {
          if (busy(s)) return;
          const order = refsFor(s).map(x => x.key);
          const index = Number(move.dataset.ideogram46RefUp ?? move.dataset.ideogram46RefDown);
          const to = index + (move.dataset.ideogram46RefUp !== undefined ? -1 : 1);
          if (to >= 0 && to < order.length) {
            [order[index], order[to]] = [order[to], order[index]];
            node.referenceOrder = order;
            saveState?.();
            paint(s);
          }
          return;
        }
        if (event.target.closest('[data-ideogram46-resend]')) {
          const taskId = s.node.jobId || s.node.resultJobId || s.job?.task_id || s.job?.id;
          if (!taskId) {
            feedback(s, '没有可补发的任务。', 'error');
            return;
          }
          const resendBtn = s.el.querySelector('[data-ideogram46-resend]');
          if (resendBtn) resendBtn.disabled = true;
          const done = window.DesktopResults?.resendArchivedTelegram?.(taskId);
          if (!done) {
            feedback(s, '补发接口不可用', 'error');
            paint(s);
            return;
          }
          Promise.resolve(done)
            .then(task => {
              if (task?.skipped === 'busy') return;
              if (task?.resent) {
                s.node.status = task.status || 'succeeded';
                if (s.job) s.job = { ...s.job, ...task, status: s.node.status };
              }
            })
            .catch(error => feedback(s, error.message, 'error'))
            .finally(() => { if (live(s)) paint(s); });
          return;
        }
        if (event.target.closest('[data-ideogram46-run]')) run(s);
      }, { signal: s.abort.signal });
      el.addEventListener('change', event => change(s, event.target), { signal: s.abort.signal });
      el.addEventListener('pointerdown', event => {
        if (event.target.closest('.desk-select-trigger')) loadResources().catch(() => {});
      }, { signal: s.abort.signal });

      if (node.status === 'submitting' && !node.jobId) node.status = 'failed';
      paint(s);
      if (node.jobId) poll(s);
      if (!status) loadResources().catch(() => {});
    }

    function dispose(id) {
      const s = sessions.get(id);
      if (!s) return;
      progressView?.releaseWithin(s.el);
      sessions.delete(id);
      s.abort.abort();
      clearTimeout(s.timer);
    }

    function disposeAll() {
      [...sessions.keys()].forEach(dispose);
    }

    function reconcile() {
      [...sessions.values()].forEach(s => { if (!live(s)) dispose(s.id); });
      Object.values(getCanvas()?.nodes || {}).filter(node => node.type === M.TYPE).forEach(mount);
      sessions.forEach(paint);
    }

    function graphChanged() {
      sessions.forEach(paint);
    }

    function connected(from, to) {
      const s = sessions.get(from);
      if (s?.job?.result_files?.length && !s.publishing) {
        publish(s, s.job, to).catch(error => feedback(s, error.message, 'error'));
      }
      graphChanged();
    }

    if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
      window.addEventListener('ideogram46-status-changed', () => {
        if (sessions.size) loadResources(true).catch(() => {});
      });
    }

    return Object.freeze({
      nodeHtml,
      reconcile,
      dispose,
      disposeAll,
      run,
      graphChanged,
      paint: id => { const s = sessions.get(id); if (s) paint(s); },
      getCancelableTasks: () => [...sessions.values()]
        .filter(s => s.node.jobId && M.active(s.node.status))
        .map(s => ({ key: s.node.jobId, cancel: () => api.cancel(s.node.jobId) })),
      showStatus: id => { const s = sessions.get(id); if (s && (s.job || s.notice)) feedback(s, s.notice || ''); },
      connections: { targets: M.targets, policy: M.policy, changed: connected, removed: graphChanged },
    });
  }

  window.DesktopCanvasIdeogram46 = Object.freeze({ create });
})();
