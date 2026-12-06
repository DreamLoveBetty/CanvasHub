// Canvas controller for the independent `colab_upscale` node:
// - Auto-detects upstream image (`image`, `image_group`) or video (`video`, `video_compose`) edges
//   and switches between Kandinsky ImageSR 2.0, Kandinsky 6.0 VSR 2.0, and ReCaVSR Wan2.2-5B.
// - Shares EasyColab runtime catalog/weight readiness, upload/submit/poll, taskRegistry logs,
//   and publishes upscaled outputs into downstream `image` or `video` nodes.
(function () {
  'use strict';

  const M = window.DesktopColabUpscaleModel;
  const POLL_MS = 3000;
  const CATALOG_WATCH_MS = 2500;
  const CATALOG_EVENT = 'desktop:easycolab-h3-settings-updated';

  function create(host = {}) {
    const sessions = new Map();
    let catalogState = {
      configured: false,
      connected: false,
      connection_source: '',
      colab: null,
      gpu: null,
      auto_load_model: true,
      loaded_model_ids: [],
      model_states: {},
      upscale_models: {
        image: [...(M.FALLBACK_MODELS.image || [])],
        video: [...(M.FALLBACK_MODELS.video || [])],
      },
    };
    let catalogPromise = null;
    let catalogWatchTimer = 0;
    let boundRoot = null;
    let catalogListenerAttached = false;
    const modelBusy = new Map();

    const api = () => window.DesktopEasyColabH3API;
    const colabApi = () => window.DesktopColabAPI;
    const esc = value => (host.escapeHtml ? host.escapeHtml(value) : String(value ?? '')
      .replaceAll('&', '&amp;')
      .replaceAll('<', '&lt;')
      .replaceAll('>', '&gt;')
      .replaceAll('"', '&quot;')
      .replaceAll("'", '&#39;'));

    const stateObj = () => host.getState?.() || { canvas: { nodes: {}, edges: [] } };
    const nodesMap = () => stateObj().canvas?.nodes || {};
    const edgesList = () => (Array.isArray(stateObj().canvas?.edges) ? stateObj().canvas.edges : []);
    const getNode = id => host.getNodeState?.(id) || nodesMap()[id] || null;
    const getEl = id => host.getNodeElement?.(id)
      || boundRoot?.querySelector?.(`.desk-node[data-node-id="${id}"]`)
      || null;

    function getModelsCatalog() {
      const remote = catalogState?.upscale_models;
      return {
        image: Array.isArray(remote?.image) && remote.image.length ? remote.image : M.FALLBACK_MODELS.image,
        video: Array.isArray(remote?.video) && remote.video.length ? remote.video : M.FALLBACK_MODELS.video,
      };
    }

    function modelSpec(modelId) {
      return M.findModel(modelId, getModelsCatalog()) || M.FALLBACK_MODELS.image[0];
    }

    function modelIdsKeyForKind(kind) {
      return M.listForKind(kind, getModelsCatalog()).map(item => item.id).join(',');
    }

    function fieldsSignature(node) {
      return `${node.mediaKind}|${node.modelId}|${modelIdsKeyForKind(node.mediaKind)}`;
    }

    function ensureSession(node) {
      const existing = sessions.get(node.id);
      if (existing) {
        existing.node = node;
        return existing;
      }
      const created = {
        id: node.id,
        node,
        timer: 0,
        heightRaf: 0,
        polling: false,
        colabActionBusy: false,
        fieldsSig: '',
      };
      sessions.set(node.id, created);
      return created;
    }

    function save() {
      host.save?.();
      host.saveState?.();
    }

    function findUpstreamEdges(nodeId) {
      return edgesList().filter(edge => {
        if (!edge || edge.to !== nodeId) return false;
        const src = getNode(edge.from);
        return Boolean(M.sourceKindForNode(src));
      });
    }

    function findPrimaryUpstreamEdge(nodeId) {
      const list = findUpstreamEdges(nodeId);
      return list.length ? list[list.length - 1] : null;
    }

    function findDownstreamOutputEdges(nodeId) {
      return edgesList().filter(edge => {
        if (!edge || edge.from !== nodeId) return false;
        const dst = getNode(edge.to);
        return M.OUTPUT_TYPES.includes(dst?.type);
      });
    }

    function enforceSingleUpstreamEdge(nodeId, preferredFromId = '') {
      const edges = stateObj().canvas?.edges;
      if (!Array.isArray(edges)) return false;
      const incoming = edges.filter(edge => edge && edge.to === nodeId && M.sourceKindForNode(getNode(edge.from)));
      if (incoming.length <= 1) return false;
      let keepEdge = preferredFromId
        ? incoming.slice().reverse().find(edge => edge.from === preferredFromId)
        : null;
      if (!keepEdge) keepEdge = incoming[incoming.length - 1];
      const dropIds = new Set(incoming.filter(edge => edge !== keepEdge).map(edge => edge.id));
      stateObj().canvas.edges = edges.filter(edge => !dropIds.has(edge.id));
      return dropIds.size > 0;
    }

    function pruneMismatchedDownstreamEdges(nodeId, targetKind) {
      const edges = stateObj().canvas?.edges;
      if (!Array.isArray(edges) || !targetKind) return 0;
      const dropIds = new Set();
      edges.forEach(edge => {
        if (!edge || edge.from !== nodeId) return;
        const dst = getNode(edge.to);
        if (M.OUTPUT_TYPES.includes(dst?.type) && dst.type !== targetKind) {
          dropIds.add(edge.id);
        }
      });
      if (!dropIds.size) return 0;
      stateObj().canvas.edges = edges.filter(edge => !dropIds.has(edge.id));
      host.updateLinkPath?.();
      return dropIds.size;
    }

    function resolveImageSource(sourceNode, upscaleNodeId) {
      if (host.getConnectedImageReferences) {
        const refs = host.getConnectedImageReferences(upscaleNodeId) || [];
        const match = refs.find(ref => ref && (!sourceNode || !ref.sourceNodeId || ref.sourceNodeId === sourceNode.id)) || refs[0];
        if (match) {
          const url = match.url || match.imageUrl || match.imageData
            || (match.base64 ? `data:${match.type || 'image/png'};base64,${match.base64}` : '');
          if (url) {
            return {
              kind: 'image',
              sourceNodeId: match.sourceNodeId || sourceNode?.id || '',
              url,
              name: match.name || match.title || 'input.png',
              dimensions: '',
            };
          }
        }
      }
      if (!sourceNode) return null;
      if (sourceNode.type === 'image') {
        const url = sourceNode.imageData || sourceNode.imageUrl || '';
        if (!url) return null;
        return {
          kind: 'image',
          sourceNodeId: sourceNode.id,
          url,
          name: sourceNode.imageName || 'input.png',
          dimensions: '',
        };
      }
      if (sourceNode.type === 'image_group' && Array.isArray(sourceNode.items)) {
        for (const item of sourceNode.items) {
          if (!item) continue;
          const member = item.nodeId ? getNode(item.nodeId) : null;
          const url = item.imageData || item.imageUrl || item.url || member?.imageData || member?.imageUrl || '';
          if (url) {
            return {
              kind: 'image',
              sourceNodeId: sourceNode.id,
              url,
              name: item.name || item.imageName || member?.imageName || sourceNode.title || 'group_image.png',
              dimensions: '',
            };
          }
        }
      }
      return null;
    }

    function resolveVideoSource(sourceNode) {
      if (!sourceNode) return null;
      const url = sourceNode.mediaUrl || sourceNode.result?.url || sourceNode.videoUrl || '';
      if (!url) return null;
      const width = Number(sourceNode.mediaWidth || sourceNode.result?.width || 0);
      const height = Number(sourceNode.mediaHeight || sourceNode.result?.height || 0);
      return {
        kind: 'video',
        sourceNodeId: sourceNode.id,
        url,
        name: sourceNode.mediaName || sourceNode.result?.filename || sourceNode.title || 'input.mp4',
        dimensions: width > 0 && height > 0 ? `${width}×${height}` : '',
      };
    }

    function describeUpstream(node) {
      const edge = findPrimaryUpstreamEdge(node.id);
      const sourceNode = edge ? getNode(edge.from) : null;
      const lockedKind = M.sourceKindForNode(sourceNode);
      if (!sourceNode || !lockedKind) {
        return { connected: false, lockedKind: '', sourceNode: null, media: null };
      }
      const media = lockedKind === M.MODEL_KINDS.IMAGE
        ? resolveImageSource(sourceNode, node.id)
        : resolveVideoSource(sourceNode);
      return { connected: true, lockedKind, sourceNode, media };
    }

    function applyKindAndModel(node, nextKind, nextModelId = '') {
      const prevModelId = node.modelId;
      const cleanKind = M.normalizeKind(nextKind, M.MODEL_KINDS.IMAGE);
      node.mediaKind = cleanKind;
      const resolvedModel = M.resolveModelIdForKind(
        cleanKind,
        nextModelId || (cleanKind === M.MODEL_KINDS.VIDEO ? node.preferredVideoModelId : node.modelId),
        node.preferredVideoModelId,
        getModelsCatalog(),
      );
      node.modelId = resolvedModel;
      if (cleanKind === M.MODEL_KINDS.VIDEO) {
        node.preferredVideoModelId = resolvedModel;
      }
      const preserveShared = prevModelId && prevModelId !== resolvedModel ? {
        precision: node.parameters?.precision,
        kernels: node.parameters?.kernels,
        seed: node.parameters?.seed,
        encoder: node.parameters?.encoder,
        auto_sleep: node.parameters?.auto_sleep,
        scale: node.parameters?.scale,
      } : {};
      node.parameters = M.normalizeParameters(resolvedModel, {
        ...M.defaultsForModel(resolvedModel, getModelsCatalog()),
        ...(prevModelId === resolvedModel ? (node.parameters || {}) : preserveShared),
      }, getModelsCatalog());
    }

    function syncNodeConnections(nodeId) {
      const node = getNode(nodeId);
      if (!node || node.type !== M.TYPE) return null;
      M.normalize(node);
      const upstream = describeUpstream(node);
      const prevLocked = node.lockedKind || '';
      const prevKind = node.mediaKind;
      node.lockedKind = upstream.lockedKind || '';
      if (upstream.lockedKind && (node.mediaKind !== upstream.lockedKind || M.modelKind(node.modelId, getModelsCatalog()) !== upstream.lockedKind)) {
        applyKindAndModel(node, upstream.lockedKind);
      }
      if (upstream.lockedKind) {
        pruneMismatchedDownstreamEdges(node.id, upstream.lockedKind);
      }
      return {
        node,
        upstream,
        changed: prevLocked !== node.lockedKind || prevKind !== node.mediaKind,
      };
    }

    function reportStatus(nodeOrOpts, opts) {
      const payload = (nodeOrOpts && typeof nodeOrOpts === 'object' && !nodeOrOpts.id) ? nodeOrOpts : (opts || {});
      const { message = '', tone = 'idle', task = {}, explicitFocus = false } = payload;
      const candidateNode = (nodeOrOpts && nodeOrOpts.id) ? nodeOrOpts : null;
      const s = task.node_id ? sessions.get(task.node_id) : null;
      const node = candidateNode || s?.node || getNode(task.node_id);
      if (!node) return;
      const stage = String(task.status_label || task.progress_text || M.STATUS_LABELS[node.status] || '未运行');
      host.taskRegistry?.report?.('colab_upscale', {
        message: message || `${node.title || 'Colab 超分'} · ${stage}`,
        tone,
        explicitFocus: Boolean(explicitFocus),
        task: {
          ...task,
          task_id: task.task_id || node.jobId || '',
          task_domain: 'colab_upscale',
          node_id: node.id,
          node_title: node.title || 'Colab 超分',
          operation_label: 'Colab 云端超分',
          provider_route: 'easycolab_h3',
          status: task.status || node.status,
          status_label: stage,
          detail_title: 'Colab 超分状态',
          progress_text: stage,
          raw_detail: task.raw_detail || task.error || message || stage,
        },
      });
    }

    function scheduleHeightSync(node) {
      const el = getEl(node.id);
      if (!el) return;
      const s = ensureSession(node);
      const measure = () => {
        s.heightRaf = 0;
        if (!el.isConnected) return;
        el.style.height = 'auto';
        const header = el.querySelector('.desk-colab-upscale__header');
        const body = el.querySelector('.desk-colab-upscale__body');
        const boxH = Math.ceil(el.offsetHeight || el.scrollHeight || 0);
        const partsH = header && body
          ? Math.ceil((header.offsetHeight || header.scrollHeight || 0) + 10 + (body.scrollHeight || body.offsetHeight || 0) + 34)
          : 0;
        const nextH = (boxH > 0 || partsH > 0)
          ? Math.max(M.MIN_HEIGHT, boxH, partsH)
          : Math.max(M.MIN_HEIGHT, Number(node.height) || M.HEIGHT);
        el.style.height = `${nextH}px`;
        if (Math.abs((Number(node.height) || 0) - nextH) > 1) {
          node.height = nextH;
          host.applyNodeLayout?.(node.id);
          host.updateLinkPath?.();
        }
      };
      measure();
      if (typeof requestAnimationFrame === 'function') {
        if (s.heightRaf && typeof cancelAnimationFrame === 'function') cancelAnimationFrame(s.heightRaf);
        s.heightRaf = requestAnimationFrame(measure);
      }
    }

    function modelLoaded(modelId) {
      if (!catalogState?.connected) return false;
      const loadedIds = Array.isArray(catalogState?.loaded_model_ids) ? catalogState.loaded_model_ids : [];
      if (loadedIds.includes(modelId)) return true;
      return Boolean(catalogState?.model_states?.[modelId]?.model_loaded);
    }

    function modelNeedsDownload(modelId) {
      if (!catalogState?.connected) return false;
      const ms = catalogState?.model_states?.[modelId];
      if (!ms || typeof ms !== 'object') return false;
      if (ms.cloud_registered === false) return true;
      return Number(ms.total_count || 0) > 0 && !ms.all_downloaded;
    }

    function gpuVramText() {
      const gpu = catalogState?.gpu;
      if (!gpu) return 'Colab 在线';
      const gpuName = String(gpu.gpu_name || '').trim().replace(/^NVIDIA\s+/i, '');
      const freeGb = Number(gpu.vram_free_gb);
      const totalGb = Number(gpu.vram_total_gb);
      const vramPart = Number.isFinite(freeGb) && Number.isFinite(totalGb) && totalGb > 0
        ? `${freeGb.toFixed(1)}/${totalGb.toFixed(0)}G 可用`
        : '';
      if (gpuName && vramPart) return `${gpuName} · ${vramPart}`;
      return gpuName || vramPart || 'Colab 在线';
    }

    function runtimeViewState(node, spec) {
      const connected = Boolean(catalogState?.connected);
      const colab = catalogState?.colab || null;
      const colabWaking = Boolean(colab?.waking);
      const gpu = catalogState?.gpu || null;
      const loaded = modelLoaded(spec.id);
      const needsDownload = !loaded && modelNeedsDownload(spec.id);
      const localBusy = modelBusy.get(spec.id) || '';
      const activeId = String(gpu?.active_model_id || '');
      const isGpuDownloading = Boolean(gpu?.is_downloading) && (!activeId || activeId === spec.id);
      const isGpuLoading = Boolean(gpu?.is_loading_vram) && (!activeId || activeId === spec.id);
      const rawProg = Number(gpu?.task_progress);
      const taskPct = Number.isFinite(rawProg) && rawProg > 0 ? Math.min(99, Math.max(1, Math.round(rawProg * 100))) : 0;

      let dotClass = 'is-offline';
      let summaryText = 'Colab 未连接';
      let badgeText = M.STATUS_LABELS[node.status] || '未运行';

      const busy = M.active(node.status);
      if (busy) {
        dotClass = 'is-warn';
        badgeText = M.STATUS_LABELS[node.status] || '超分中';
      } else if (colabWaking) {
        dotClass = 'is-warn';
        badgeText = '唤醒中';
      } else if (!connected) {
        dotClass = 'is-offline';
        badgeText = colab?.state === 'running_detached'
          ? '运行中·未连'
          : (colab?.has_accounts ? '已休眠' : (!catalogState?.configured ? '待配置' : '未连接'));
      } else if (isGpuDownloading || localBusy === 'downloading') {
        dotClass = 'is-warn';
        badgeText = '下载权重';
      } else if (isGpuLoading || localBusy === 'loading') {
        dotClass = 'is-warn';
        badgeText = '加载显存';
      } else if (node.status === 'failed' || node.status === 'telegram_failed') {
        dotClass = loaded ? 'is-online' : 'is-warn';
        badgeText = M.STATUS_LABELS[node.status];
      } else if (node.status === 'succeeded' || node.status === 'succeeded_no_telegram') {
        dotClass = loaded ? 'is-online' : 'is-ready';
        badgeText = M.STATUS_LABELS[node.status];
      } else {
        dotClass = loaded ? 'is-online' : 'is-ready';
        badgeText = loaded ? '已就绪' : (needsDownload ? '待下载' : '待加载');
      }

      if (!connected) {
        if (colabWaking) {
          summaryText = String(colab?.wake_message || '正在启动 Colab 运行时…');
        } else if (colab?.state === 'running_detached') {
          summaryText = 'Colab 仍在运行但本地连接已断开';
        } else if (colab?.has_accounts) {
          summaryText = 'Colab 已休眠 · 点击唤醒 GPU';
        } else {
          summaryText = catalogState?.configured ? 'Colab 隧道未连接' : '请先在设置中配置 Colab';
        }
      } else {
        const vramText = gpuVramText();
        if (localBusy === 'downloading' || isGpuDownloading) {
          const msg = String(gpu?.task_message || '权重下载中…');
          summaryText = `${vramText} · ${taskPct ? `${taskPct}% ` : ''}${msg}`;
        } else if (localBusy === 'loading' || isGpuLoading) {
          const msg = String(gpu?.task_message || '正在加载到显存…');
          summaryText = `${vramText} · ${taskPct ? `${taskPct}% ` : ''}${msg}`;
        } else if (loaded) {
          summaryText = `${vramText} · 权重已驻留显存`;
        } else if (needsDownload) {
          summaryText = `${vramText} · 未下载超分权重`;
        } else {
          summaryText = `${vramText} · 已缓存待加载`;
        }
      }

      const actions = [];
      const session = ensureSession(node);
      const colabBusy = Boolean(session.colabActionBusy);
      const hasColab = Boolean(colabApi()?.wake);
      if (!busy && !connected && colab?.has_accounts && hasColab) {
        const wakeLabel = colabWaking
          ? '取消唤醒'
          : (colab?.state === 'running_detached' ? '恢复连接' : '唤醒 GPU');
        const wakeAct = colabWaking
          ? 'cancel_wake'
          : (colab?.state === 'running_detached' ? 'recover' : 'wake');
        actions.push(`<button type="button" class="desk-colab-upscale__mini-btn" data-colab-upscale-action="${wakeAct}"${colabBusy ? ' disabled' : ''}>${wakeLabel}</button>`);
      }
      if (!busy && !colabWaking && colabApi()?.stop && (catalogState?.connection_source === 'managed_colab' || colab?.state === 'running_detached')) {
        actions.push(`<button type="button" class="desk-colab-upscale__mini-btn is-danger" data-colab-upscale-action="release_colab"${colabBusy ? ' disabled' : ''}>释放</button>`);
      }
      if (!busy && connected && !loaded && needsDownload && !isGpuDownloading && localBusy !== 'downloading') {
        actions.push('<button type="button" class="desk-colab-upscale__mini-btn" data-colab-upscale-action="download">下载权重</button>');
      }
      if (!busy && connected && !loaded && !needsDownload && !isGpuLoading && localBusy !== 'loading') {
        actions.push('<button type="button" class="desk-colab-upscale__mini-btn" data-colab-upscale-action="load">预加载</button>');
      }

      return {
        dotClass,
        summaryText,
        badgeText,
        badgeTone: busy
          ? 'is-running'
          : (node.status === 'failed' || node.status === 'telegram_failed'
            ? 'is-error'
            : ((['idle', 'succeeded', 'succeeded_no_telegram'].includes(node.status) && connected && loaded) ? 'is-success' : '')),
        actionsHtml: actions.join(''),
      };
    }

    function runtimeStripInnerHtml(node, spec) {
      const rv = runtimeViewState(node, spec);
      return `
        <div class="desk-colab-upscale__runtime-info" title="${esc(rv.summaryText)}">
          <span class="desk-colab-upscale__dot ${rv.dotClass}" aria-hidden="true"></span>
          <span class="desk-colab-upscale__runtime-text">${esc(rv.summaryText)}</span>
        </div>
        <div class="desk-colab-upscale__runtime-actions">
          ${rv.actionsHtml}
          <button type="button" class="desk-colab-upscale__icon-btn" data-colab-upscale-action="refresh" title="刷新 Colab 状态" aria-label="刷新 Colab 状态">↻</button>
        </div>
      `;
    }

    function selectOptionsHtml(options, selectedValue, labelMap = null) {
      return options.map(opt => {
        const val = typeof opt === 'object' ? opt.value : opt;
        const label = typeof opt === 'object' ? opt.label : (labelMap?.[opt] || opt);
        const sel = String(val) === String(selectedValue) ? ' selected' : '';
        return `<option value="${esc(val)}"${sel}>${esc(label)}</option>`;
      }).join('');
    }

    function modelWrapInnerHtml(node, spec) {
      const modelsForKind = M.listForKind(node.mediaKind, getModelsCatalog());
      return `
        <label class="desk-colab-upscale__field desk-colab-upscale__model-field">
          <span>超分模型</span>
          <select class="desk-select" data-colab-upscale-field="modelId">
            ${modelsForKind.map(item => `<option value="${esc(item.id)}"${item.id === spec.id ? ' selected' : ''}>${esc(item.label || item.short_label || item.id)}</option>`).join('')}
          </select>
        </label>
        <p class="desk-colab-upscale__summary">${esc(spec.summary || '')}</p>
      `;
    }

    function paramsInnerHtml(node, spec) {
      const p = M.normalizeParameters(spec.id, node.parameters || {}, getModelsCatalog());
      const scaleOptions = (spec.scale_options || ['2x']).map(val => ({
        value: val,
        label: val.replace('x', '× 超分'),
      }));
      const precisionOptions = Array.isArray(spec.precision_options) && spec.precision_options.length
        ? spec.precision_options
        : [{ value: 'bf16', label: 'BF16' }, { value: 'int8', label: 'INT8 ConvRot' }];
      const kernelOptions = [
        { value: 'fast', label: 'Fast Triton' },
        { value: 'exact', label: 'Exact 精度' },
      ];
      const encoderOptions = [
        { value: 'auto', label: 'Auto (NVENC)' },
        { value: 'hevc nvenc', label: 'HEVC NVENC' },
        { value: 'h264 nvenc', label: 'H.264 NVENC' },
        { value: 'h264', label: 'H.264 CPU' },
      ];

      let extraFields = '';
      if (spec.id === 'kandinsky_image_sr') {
        extraFields = `
          <label class="desk-colab-upscale__field">
            <span>细节重绘 (0~8)</span>
            <input type="number" min="0" max="8" step="1" value="${esc(p.creativity)}" data-colab-upscale-param="creativity">
          </label>
          <label class="desk-colab-upscale__field">
            <span>分块批大小 (1~8)</span>
            <input type="number" min="1" max="8" step="1" value="${esc(p.tile_batch_size)}" data-colab-upscale-param="tile_batch_size">
          </label>
          <label class="desk-colab-upscale__field">
            <span>算子内核</span>
            <select class="desk-select" data-colab-upscale-param="kernels">${selectOptionsHtml(kernelOptions, p.kernels)}</select>
          </label>
          <label class="desk-colab-upscale__field">
            <span>种子 (-1 随机)</span>
            <input type="number" min="-1" max="2147483647" step="1" value="${esc(p.seed)}" data-colab-upscale-param="seed">
          </label>
        `;
      } else if (spec.id === 'kandinsky_video_sr') {
        extraFields = `
          <label class="desk-colab-upscale__field">
            <span>滑窗接缝</span>
            <select class="desk-select" data-colab-upscale-param="stitch">${selectOptionsHtml([
              { value: 'pixels', label: '像素拼接 Pixels' },
              { value: 'latent', label: '潜空间 Latent' },
            ], p.stitch)}</select>
          </label>
          <label class="desk-colab-upscale__field">
            <span>算子内核</span>
            <select class="desk-select" data-colab-upscale-param="kernels">${selectOptionsHtml(kernelOptions, p.kernels)}</select>
          </label>
          <label class="desk-colab-upscale__field">
            <span>滑窗帧数 (41~361)</span>
            <input type="number" min="41" max="361" step="4" value="${esc(p.window_frames)}" data-colab-upscale-param="window_frames">
          </label>
          <label class="desk-colab-upscale__field">
            <span>重叠比例</span>
            <input type="number" min="0.05" max="0.5" step="0.05" value="${esc(p.overlap)}" data-colab-upscale-param="overlap">
          </label>
          <label class="desk-colab-upscale__field">
            <span>输出帧率 (FPS)</span>
            <input type="number" min="12" max="60" step="1" value="${esc(p.fps)}" data-colab-upscale-param="fps">
          </label>
          <label class="desk-colab-upscale__field">
            <span>视频编码</span>
            <select class="desk-select" data-colab-upscale-param="encoder">${selectOptionsHtml(encoderOptions, p.encoder)}</select>
          </label>
          <label class="desk-colab-upscale__field desk-colab-upscale__wide">
            <span>随机种子 (-1 每次随机)</span>
            <input type="number" min="-1" max="2147483647" step="1" value="${esc(p.seed)}" data-colab-upscale-param="seed">
          </label>
        `;
      } else {
        extraFields = `
          <label class="desk-colab-upscale__field">
            <span>色彩校正</span>
            <select class="desk-select" data-colab-upscale-param="color_fix">${selectOptionsHtml([
              { value: 'none', label: '原色直出' },
              { value: 'adain', label: 'AdaIN 对齐' },
              { value: 'wavelet', label: 'Wavelet 小波' },
            ], p.color_fix)}</select>
          </label>
          <label class="desk-colab-upscale__field">
            <span>算子内核</span>
            <select class="desk-select" data-colab-upscale-param="kernels">${selectOptionsHtml(kernelOptions, p.kernels)}</select>
          </label>
          <label class="desk-colab-upscale__field">
            <span>视频编码</span>
            <select class="desk-select" data-colab-upscale-param="encoder">${selectOptionsHtml(encoderOptions, p.encoder)}</select>
          </label>
          <label class="desk-colab-upscale__field">
            <span>种子 (-1 随机)</span>
            <input type="number" min="-1" max="2147483647" step="1" value="${esc(p.seed)}" data-colab-upscale-param="seed">
          </label>
        `;
      }

      return `
        <label class="desk-colab-upscale__field">
          <span>放大倍率</span>
          <select class="desk-select" data-colab-upscale-param="scale">${selectOptionsHtml(scaleOptions, p.scale)}</select>
        </label>
        <label class="desk-colab-upscale__field">
          <span>推理精度</span>
          <select class="desk-select" data-colab-upscale-param="precision">${selectOptionsHtml(precisionOptions, p.precision)}</select>
        </label>
        ${extraFields}
      `;
    }

    function modeRowInnerHtml(node, isLocked) {
      const imgActive = node.mediaKind === M.MODEL_KINDS.IMAGE;
      const vidActive = node.mediaKind === M.MODEL_KINDS.VIDEO;
      return `
        <div class="desk-colab-upscale__segmented${isLocked ? ' is-locked' : ''}" role="group" aria-label="超分媒体类型">
          <button type="button" class="desk-colab-upscale__seg-btn${imgActive ? ' is-active' : ''}" data-colab-upscale-kind="image"${isLocked && !imgActive ? ' disabled aria-disabled="true"' : ''}>图像超分</button>
          <button type="button" class="desk-colab-upscale__seg-btn${vidActive ? ' is-active' : ''}" data-colab-upscale-kind="video"${isLocked && !vidActive ? ' disabled aria-disabled="true"' : ''}>视频超分</button>
        </div>
        ${isLocked ? `<span class="desk-colab-upscale__lock-chip" title="已根据上游连线自动锁定类型">自动 · ${imgActive ? '图像' : '视频'}</span>` : ''}
      `;
    }

    function sourceInnerHtml(upstream) {
      if (!upstream.connected) {
        return {
          stateClass: 'is-empty',
          title: '',
          html: `
            <span class="desk-colab-upscale__source-badge">未接输入</span>
            <span class="desk-colab-upscale__source-text">从左侧接入 图片 / 图片组 / 视频 / 视频合成</span>
          `,
        };
      }
      const kindLabel = upstream.lockedKind === M.MODEL_KINDS.IMAGE ? '图片输入' : '视频输入';
      if (!upstream.media) {
        return {
          stateClass: 'is-pending',
          title: '',
          html: `
            <span class="desk-colab-upscale__source-badge">${esc(kindLabel)}</span>
            <span class="desk-colab-upscale__source-text">等待上游「${esc(upstream.sourceNode?.title || '节点')}」产出文件…</span>
          `,
        };
      }
      const meta = upstream.media.dimensions ? ` · ${upstream.media.dimensions}` : '';
      return {
        stateClass: 'is-ready',
        title: upstream.media.name,
        html: `
          <span class="desk-colab-upscale__source-badge">${esc(kindLabel)}</span>
          <span class="desk-colab-upscale__source-text">${esc(upstream.media.name)}${esc(meta)}</span>
        `,
      };
    }

    function progressViewState(node) {
      const busy = M.active(node.status);
      const show = busy || node.status === 'failed';
      const pct = Math.max(0, Math.min(100, Number(node.progress) || 0));
      const label = node.status === 'failed'
        ? (node.error || 'Colab 超分失败')
        : (node.stage || M.STATUS_LABELS[node.status] || 'Colab 超分进行中');
      const percentText = node.status === 'failed' ? '失败' : `${Math.round(pct)}%`;
      return { show, pct, label, percentText, isError: node.status === 'failed' };
    }

    function nodeHtml(node) {
      if (!node || node.type !== M.TYPE) return '';
      M.normalize(node);
      const session = ensureSession(node);
      const spec = modelSpec(node.modelId);
      const upstream = describeUpstream(node);
      const srcView = sourceInnerHtml(upstream);
      const rv = runtimeViewState(node, spec);
      const pv = progressViewState(node);
      const isRunning = M.active(node.status);
      const isLocked = Boolean(upstream.lockedKind);
      const subtitle = `Google Colab · ${spec.short_label || spec.id}`;
      session.fieldsSig = fieldsSignature(node);

      return `<section class="desk-node desk-node--colab-upscale desk-glass" data-node-id="${esc(node.id)}" data-node-type="${M.TYPE}" aria-label="Colab 超分节点" style="left:${Math.round(node.x)}px;top:${Math.round(node.y)}px;width:${Math.round(node.width)}px;height:${Math.round(node.height)}px">
        <header class="desk-colab-upscale__header" data-node-drag-handle>
          <span class="desk-colab-upscale__icon" data-colab-upscale-icon>${M.ICON}</span>
          <div>
            <strong data-colab-upscale-title>${esc(node.title || 'Colab 超分')}</strong>
            <small data-colab-upscale-subtitle>${esc(subtitle)}</small>
          </div>
          <button type="button" class="desk-status-pill${rv.badgeTone ? ` ${rv.badgeTone}` : ''}" data-colab-upscale-status-btn title="查看超分任务详情">${esc(rv.badgeText)}</button>
          <button type="button" class="desk-node-delete" data-node-delete aria-label="删除 Colab 超分节点" title="删除 Colab 超分节点"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7h16"></path><path d="M9 7V4h6v3"></path><path d="m7 7 1 13h8l1-13"></path><path d="M10 11v5M14 11v5"></path></svg></button>
        </header>
        <button type="button" class="desk-port desk-port--in" data-port="in" data-node-id="${esc(node.id)}" aria-label="连接图片或视频输入"></button>
        <button type="button" class="desk-port desk-port--out" data-port="out" data-node-id="${esc(node.id)}" aria-label="连接超分输出"></button>
        <div class="desk-colab-upscale__body" data-node-drag-ignore>
          <div class="desk-colab-upscale__mode-row" data-colab-upscale-mode-row>${modeRowInnerHtml(node, isLocked)}</div>
          <div class="desk-colab-upscale__source ${srcView.stateClass}" data-colab-upscale-source${srcView.title ? ` title="${esc(srcView.title)}"` : ''}>${srcView.html}</div>
          <div class="desk-colab-upscale__model-wrap" data-colab-upscale-model-wrap>${modelWrapInnerHtml(node, spec)}</div>
          <div class="desk-colab-upscale__grid" data-colab-upscale-fields>${paramsInnerHtml(node, spec)}</div>
          <footer class="desk-colab-upscale__footer">
            <div class="desk-colab-upscale__meta">
              <div class="desk-colab-upscale__runtime" data-colab-upscale-runtime>${runtimeStripInnerHtml(node, spec)}</div>
              <div class="desk-colab-upscale__toggles">
                <label class="desk-colab-upscale__check">
                  <input type="checkbox" data-colab-upscale-toggle="telegramEnabled"${node.telegramEnabled ? ' checked' : ''}>
                  <span>同步发 TG</span>
                </label>
                <label class="desk-colab-upscale__check">
                  <input type="checkbox" data-colab-upscale-toggle="auto_sleep"${node.parameters?.auto_sleep ? ' checked' : ''}>
                  <span>完成后休眠 GPU</span>
                </label>
                <button type="button" class="desk-colab-upscale__resend-btn" data-colab-upscale-action="resend" data-colab-upscale-resend title="将上次超分结果原文件重发至 Telegram"${node.resultTaskId && !isRunning ? '' : ' hidden'}>重发 TG</button>
              </div>
            </div>
            <button type="button" class="desk-generation-action desk-colab-upscale__run${isRunning ? ' desk-button--danger is-stop' : ''}" data-colab-upscale-action="${isRunning ? 'stop' : 'run'}" aria-busy="${isRunning ? 'true' : 'false'}" title="${isRunning ? '停止超分' : '开始超分'}" aria-label="${isRunning ? '停止超分' : '开始超分'}"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="m13.5 2-9 12h6l-1 8 10-13h-7z"></path></svg><span class="desk-generation-action__label">${isRunning ? '停止超分' : '开始超分'}</span></button>
          </footer>
        </div>
        <div class="desk-progress-float desk-colab-upscale__progress${pv.isError ? ' is-error' : ''}" data-colab-upscale-progress${pv.show ? '' : ' hidden'} role="status">
          <div class="desk-progress-float__panel">
            <div class="desk-progress-float__bar"><span data-colab-upscale-bar style="width:${pv.pct}%"></span><strong class="desk-progress-float__percent" data-colab-upscale-percent>${esc(pv.percentText)}</strong></div>
            <span data-colab-upscale-stage class="desk-progress-float__stage">${esc(pv.label)}</span>
          </div>
        </div>
      </section>`;
    }

    function syncControlValuesInPlace(el, node, spec) {
      const normalized = M.normalizeParameters(spec.id, node.parameters || {}, getModelsCatalog());
      const activeEl = typeof document !== 'undefined' ? document.activeElement : null;

      const modelSelect = el.querySelector('[data-colab-upscale-field="modelId"]');
      if (modelSelect && modelSelect !== activeEl && modelSelect.value !== spec.id) {
        modelSelect.value = spec.id;
      }

      el.querySelectorAll('[data-colab-upscale-param]').forEach(ctrl => {
        if (ctrl === activeEl) return;
        const key = ctrl.dataset.colabUpscaleParam;
        if (!(key in normalized)) return;
        const nextVal = String(normalized[key]);
        if (ctrl.value !== nextVal) {
          ctrl.value = nextVal;
        }
      });

      const tgCheck = el.querySelector('[data-colab-upscale-toggle="telegramEnabled"]');
      if (tgCheck && tgCheck !== activeEl) {
        tgCheck.checked = Boolean(node.telegramEnabled);
      }
      const sleepCheck = el.querySelector('[data-colab-upscale-toggle="auto_sleep"]');
      if (sleepCheck && sleepCheck !== activeEl) {
        sleepCheck.checked = Boolean(normalized.auto_sleep);
      }
    }

    function paint(nodeId) {
      const node = getNode(nodeId);
      if (!node || node.type !== M.TYPE) return;
      const sync = syncNodeConnections(nodeId);
      const el = getEl(nodeId);
      if (!el) return;

      const session = ensureSession(node);
      const spec = modelSpec(node.modelId);
      const upstream = sync?.upstream || describeUpstream(node);
      const rv = runtimeViewState(node, spec);
      const pv = progressViewState(node);
      const isRunning = M.active(node.status);
      const isLocked = Boolean(upstream.lockedKind);

      el.classList.toggle('is-running', isRunning);
      el.classList.toggle('is-error', node.status === 'failed' || node.status === 'telegram_failed');

      const titleEl = el.querySelector('[data-colab-upscale-title]');
      if (titleEl) titleEl.textContent = node.title || 'Colab 超分';

      const subtitleEl = el.querySelector('[data-colab-upscale-subtitle]');
      if (subtitleEl) subtitleEl.textContent = `Google Colab · ${spec.short_label || spec.id}`;

      const badge = el.querySelector('[data-colab-upscale-status-btn]');
      if (badge) {
        badge.textContent = rv.badgeText;
        badge.classList.toggle('is-running', rv.badgeTone === 'is-running');
        badge.classList.toggle('is-error', rv.badgeTone === 'is-error');
        badge.classList.toggle('is-success', rv.badgeTone === 'is-success');
      }

      const modeRow = el.querySelector('[data-colab-upscale-mode-row]');
      if (modeRow) {
        modeRow.innerHTML = modeRowInnerHtml(node, isLocked);
      }

      const sourceEl = el.querySelector('[data-colab-upscale-source]');
      if (sourceEl) {
        const srcView = sourceInnerHtml(upstream);
        sourceEl.className = `desk-colab-upscale__source ${srcView.stateClass}`;
        if (srcView.title) sourceEl.setAttribute('title', srcView.title);
        else sourceEl.removeAttribute('title');
        sourceEl.innerHTML = srcView.html;
      }

      const nextSig = fieldsSignature(node);
      const modelWrap = el.querySelector('[data-colab-upscale-model-wrap]');
      const fieldsEl = el.querySelector('[data-colab-upscale-fields]');
      let structureRebuilt = false;
      if (session.fieldsSig !== nextSig || !modelWrap?.firstElementChild || !fieldsEl?.firstElementChild) {
        if (modelWrap) modelWrap.innerHTML = modelWrapInnerHtml(node, spec);
        if (fieldsEl) fieldsEl.innerHTML = paramsInnerHtml(node, spec);
        session.fieldsSig = nextSig;
        structureRebuilt = true;
      } else {
        const sumEl = modelWrap.querySelector('.desk-colab-upscale__summary');
        if (sumEl) sumEl.textContent = spec.summary || '';
      }
      syncControlValuesInPlace(el, node, spec);

      const runtimeEl = el.querySelector('[data-colab-upscale-runtime]');
      if (runtimeEl) {
        runtimeEl.innerHTML = runtimeStripInnerHtml(node, spec);
      }

      const resendBtn = el.querySelector('[data-colab-upscale-resend]');
      if (resendBtn) {
        resendBtn.hidden = !(node.resultTaskId && !isRunning);
      }

      const runBtn = el.querySelector('.desk-colab-upscale__run');
      if (runBtn) {
        runBtn.dataset.colabUpscaleAction = isRunning ? 'stop' : 'run';
        runBtn.classList.toggle('desk-button--danger', isRunning);
        runBtn.classList.toggle('is-stop', isRunning);
        runBtn.setAttribute('aria-busy', isRunning ? 'true' : 'false');
        runBtn.setAttribute('title', isRunning ? '停止超分' : '开始超分');
        runBtn.setAttribute('aria-label', isRunning ? '停止超分' : '开始超分');
        const labelSpan = runBtn.querySelector('.desk-generation-action__label');
        if (labelSpan) labelSpan.textContent = isRunning ? '停止超分' : '开始超分';
      }

      const progressEl = el.querySelector('[data-colab-upscale-progress]');
      if (progressEl) {
        progressEl.hidden = !pv.show;
        progressEl.classList.toggle('is-error', pv.isError);
        const barEl = progressEl.querySelector('[data-colab-upscale-bar]');
        if (barEl) barEl.style.width = `${pv.pct}%`;
        const pctEl = progressEl.querySelector('[data-colab-upscale-percent]');
        if (pctEl) pctEl.textContent = pv.percentText;
        const stageEl = progressEl.querySelector('[data-colab-upscale-stage]');
        if (stageEl) stageEl.textContent = pv.label;
      }

      const needsSelectEnhance = structureRebuilt
        || Boolean(el.querySelector?.('select.desk-select:not([data-desk-select-enhanced])'));
      if (needsSelectEnhance) {
        window.DesktopSelect?.enhanceIn?.(el);
      } else {
        el.querySelectorAll?.('select.desk-select').forEach(sel => window.DesktopSelect?.sync?.(sel));
      }
      scheduleHeightSync(node);
    }

    function scheduleCatalogWatch() {
      if (catalogWatchTimer) {
        clearTimeout(catalogWatchTimer);
        catalogWatchTimer = 0;
      }
      const hasUpscalers = Object.values(nodesMap()).some(node => node?.type === M.TYPE);
      if (!hasUpscalers) return;
      const busyCatalog = Boolean(
        catalogState?.gpu?.is_downloading
        || catalogState?.gpu?.is_loading_vram
        || catalogState?.colab?.waking
      );
      if (busyCatalog) {
        catalogWatchTimer = setTimeout(() => {
          catalogWatchTimer = 0;
          loadCatalog(true);
        }, CATALOG_WATCH_MS);
      }
    }

    async function loadCatalog(force = false) {
      const client = api();
      if (!client?.catalog) return catalogState;
      if (!force && catalogPromise) return catalogPromise;
      catalogPromise = client.catalog(Boolean(force))
        .then(res => {
          if (res && typeof res === 'object') {
            catalogState = { ...catalogState, ...res };
            Object.values(nodesMap()).forEach(node => {
              if (node?.type === M.TYPE) paint(node.id);
            });
            scheduleCatalogWatch();
          }
          return catalogState;
        })
        .catch(() => catalogState)
        .finally(() => { catalogPromise = null; });
      return catalogPromise;
    }

    function ensureOutputTarget(node, kind) {
      const targetType = kind === M.MODEL_KINDS.VIDEO ? 'video' : 'image';
      const existing = findDownstreamOutputEdges(node.id)
        .map(edge => getNode(edge.to))
        .find(dst => dst && dst.type === targetType);
      if (existing) return existing;

      if (!host.addNode || !host.connectNodes) return null;
      const targetLeft = (Number(node.x) || 0) + (Number(node.width) || M.WIDTH) + 72;
      const targetTop = Number(node.y) || 0;
      const newId = host.addNode(targetType, { x: targetLeft + 150, y: targetTop + 120 });
      const created = getNode(newId);
      if (created) {
        created.x = targetLeft;
        created.y = targetTop;
        host.applyNodeLayout?.(newId);
        host.connectNodes(node.id, newId);
      }
      return created;
    }

    async function publishResultToTarget(node, target, task) {
      if (!node || !target || !task) return;
      const isVideo = task.type === 'easycolab-h3-video'
        || (Array.isArray(task.video_paths) && task.video_paths.length > 0)
        || M.modelKind(node.modelId, getModelsCatalog()) === M.MODEL_KINDS.VIDEO;
      const resultFiles = Array.isArray(task.result_files) ? task.result_files.filter(Boolean) : [];
      const primaryFile = task.result_file || resultFiles[0] || '';

      if (isVideo && target.type === 'video') {
        const mediaPath = task.video_paths?.[0] || primaryFile;
        if (!mediaPath) return;
        const filename = String(mediaPath).split('/').pop()?.split('?')[0] || `${node.modelId}_upscaled.mp4`;
        Object.assign(target, {
          mediaUrl: mediaPath,
          mediaName: filename,
          mimeType: 'video/mp4',
          status: 'succeeded',
          sourceTaskId: task.task_id || node.jobId || '',
          posterUrl: task.image_paths?.[0] || target.posterUrl || '',
        });
        host.refreshVideoNode?.(target.id);
        return;
      }

      if (!isVideo && target.type === 'image') {
        const imagePaths = Array.isArray(task.image_paths) && task.image_paths.length
          ? task.image_paths
          : (resultFiles.length ? resultFiles : (primaryFile ? [primaryFile] : []));
        if (!imagePaths.length) return;
        await host.setImageNodeFromResult?.(target.id, node.id, {
          imagePaths,
          files: resultFiles.length ? resultFiles : imagePaths,
          primaryFile: primaryFile || imagePaths[0],
          taskId: task.task_id || node.jobId || '',
          prompt: task.prompt || '',
          type: 'easycolab_h3',
        }, 0);
      }
    }

    async function publishOutput(node, task) {
      const isVideo = task.type === 'easycolab-h3-video'
        || (Array.isArray(task.video_paths) && task.video_paths.length > 0)
        || M.modelKind(node.modelId, getModelsCatalog()) === M.MODEL_KINDS.VIDEO;
      const targetKind = isVideo ? M.MODEL_KINDS.VIDEO : M.MODEL_KINDS.IMAGE;
      const matchingTargets = findDownstreamOutputEdges(node.id)
        .map(edge => getNode(edge.to))
        .filter(dst => dst && dst.type === targetKind);
      if (matchingTargets.length) {
        await Promise.all(matchingTargets.map(target => publishResultToTarget(node, target, task)));
      } else {
        const target = ensureOutputTarget(node, targetKind);
        if (target) await publishResultToTarget(node, target, task);
      }
    }

    function clearPoll(s) {
      if (s?.timer) {
        clearTimeout(s.timer);
        s.timer = 0;
      }
      if (s) s.polling = false;
    }

    async function pollJob(nodeId, immediate = false) {
      const node = getNode(nodeId);
      if (!node || !node.jobId) return;
      const s = ensureSession(node);
      clearPoll(s);
      if (!immediate) {
        s.timer = setTimeout(() => pollJob(nodeId, true), POLL_MS);
        return;
      }
      if (s.polling) return;
      s.polling = true;
      try {
        const task = await api()?.job?.(node.jobId);
        if (!task || !getNode(nodeId)) return;
        node.status = String(task.status || node.status || 'running');
        node.stage = String(task.progress_text || M.STATUS_LABELS[node.status] || '');
        node.progress = Number.isFinite(Number(task.progress)) ? Number(task.progress) : node.progress;
        node.error = String(task.error || '');

        if (node.status === 'succeeded' || node.status === 'succeeded_no_telegram' || node.status === 'telegram_failed') {
          node.resultTaskId = String(task.task_id || node.jobId);
          node.resultKind = M.modelKind(node.modelId, getModelsCatalog());
          node.resultPayload = task;
          await publishOutput(node, task);
          loadCatalog(true);
          save();
          paint(nodeId);
          reportStatus(node, {
            message: node.error || `${node.title || 'Colab 超分'}已完成`,
            tone: node.status === 'telegram_failed' ? 'error' : 'done',
            task,
          });
          clearPoll(s);
          return;
        }

        if (node.status === 'failed' || node.status === 'canceled' || node.status === 'cancelled') {
          const isCanceled = node.status === 'canceled' || node.status === 'cancelled';
          save();
          paint(nodeId);
          reportStatus(node, {
            message: node.error || (isCanceled ? '超分任务已停止' : 'Colab 超分失败'),
            tone: node.status === 'failed' ? 'error' : 'idle',
            task,
          });
          clearPoll(s);
          return;
        }

        save();
        paint(nodeId);
        reportStatus(node, { message: node.stage || 'Colab 超分处理中…', tone: 'running', task });
        s.polling = false;
        s.timer = setTimeout(() => pollJob(nodeId, true), POLL_MS);
      } catch (_err) {
        if (!getNode(nodeId)) return;
        s.polling = false;
        if (M.active(node.status)) {
          s.timer = setTimeout(() => pollJob(nodeId, true), POLL_MS);
        }
      }
    }

    async function handleModelAction(nodeId, action) {
      const node = getNode(nodeId);
      const client = api();
      const colab = colabApi();
      if (!node) return;
      const s = ensureSession(node);
      const id = node.modelId;

      if (action === 'refresh') {
        await loadCatalog(true);
        paint(nodeId);
        return;
      }

      if (['wake', 'cancel_wake', 'recover', 'release_colab'].includes(action)) {
        if (s.colabActionBusy) return;
        s.colabActionBusy = true;
        paint(nodeId);
        try {
          if (action === 'wake') await colab?.wake?.();
          else if (action === 'cancel_wake') await colab?.cancelWake?.();
          else if (action === 'recover') await colab?.recover?.();
          else if (action === 'release_colab') await colab?.stop?.({ scope: 'current' });
          await loadCatalog(true);
        } catch (err) {
          host.showError?.(err?.message || 'Colab 操作失败');
        } finally {
          s.colabActionBusy = false;
          paint(nodeId);
        }
        return;
      }

      if (action === 'download' || action === 'load') {
        if (!client || modelBusy.get(id)) return;
        modelBusy.set(id, action === 'download' ? 'downloading' : 'loading');
        paint(nodeId);
        try {
          const res = action === 'download'
            ? await client.downloadModel(id)
            : await client.loadModel(id);
          if (res && typeof res === 'object') {
            catalogState = { ...catalogState, ...res };
          }
          await loadCatalog(true);
        } catch (err) {
          host.showError?.(err?.message || (action === 'download' ? '下载超分权重失败' : '加载超分权重失败'));
        } finally {
          modelBusy.delete(id);
          paint(nodeId);
        }
        return;
      }

      if (action === 'resend') {
        if (!node.resultTaskId) return;
        try {
          await window.DesktopResults?.resendArchivedTelegram?.(node.resultTaskId);
        } catch (err) {
          host.showError?.(err?.message || '重发 Telegram 失败');
        }
      }
    }

    async function stop(nodeId) {
      const node = getNode(nodeId);
      if (!node || !node.jobId) return;
      node.status = 'cancelling';
      node.stage = '正在停止…';
      paint(nodeId);
      try {
        const res = await api()?.tasks?.cancel?.(node.jobId);
        const rawStatus = String(res?.status || 'canceled');
        node.status = rawStatus === 'cancelled' ? 'canceled' : rawStatus;
        node.stage = M.STATUS_LABELS[node.status] || '已停止';
        clearPoll(ensureSession(node));
        save();
        paint(nodeId);
        reportStatus(node, { message: 'Colab 超分已停止', tone: 'idle', task: res || { status: node.status } });
      } catch (err) {
        host.showError?.(err?.message || '停止超分任务失败');
        paint(nodeId);
      }
    }

    async function run(nodeId) {
      const node = getNode(nodeId);
      const client = api();
      if (!node || !client) return;
      if (M.active(node.status)) return;

      syncNodeConnections(nodeId);
      const upstream = describeUpstream(node);
      if (!upstream.connected) {
        host.showError?.('请先从左侧接入需要超分的图片或视频节点');
        return;
      }
      if (!upstream.media?.url) {
        host.showError?.('上游节点尚无可用图片或视频，请先运行上游生成');
        return;
      }

      const spec = modelSpec(node.modelId);
      const kind = spec.kind;
      const modeId = spec.default_mode || (kind === M.MODEL_KINDS.IMAGE ? 'i2i_edit' : 'video_upscale');

      node.jobId = '';
      node.status = 'submitting';
      node.stage = kind === M.MODEL_KINDS.IMAGE ? '正在上传图片…' : '正在上传视频…';
      node.progress = 8;
      node.error = '';
      paint(nodeId);
      reportStatus(node, { message: node.stage, tone: 'running' });

      try {
        const blob = await client.sourceBlob(upstream.media.url, kind);
        if (!blob) throw new Error('无法读取上游媒体内容');
        const uploaded = await client.upload(blob, upstream.media.name || (kind === M.MODEL_KINDS.IMAGE ? 'input.png' : 'input.mp4'));
        const uploadToken = typeof uploaded === 'string'
          ? uploaded.trim()
          : String(uploaded?.upload_token || '').trim();
        if (!uploadToken) throw new Error('上传媒体未返回有效令牌');

        node.stage = '正在提交至 Colab GPU…';
        node.progress = 16;
        paint(nodeId);

        const res = await client.submit({
          kind,
          model_id: spec.id,
          task_mode: modeId,
          prompt: '',
          parameters: M.normalizeParameters(spec.id, node.parameters || {}, getModelsCatalog()),
          image_upload_tokens: kind === M.MODEL_KINDS.IMAGE ? [uploadToken] : [],
          video_upload_tokens: kind === M.MODEL_KINDS.VIDEO ? [uploadToken] : [],
          telegram_enabled: Boolean(node.telegramEnabled),
          auto_sleep: Boolean(node.parameters?.auto_sleep),
        });

        node.jobId = String(res?.task_id || '');
        node.status = String(res?.status || 'queued');
        node.stage = String(res?.progress_text || '排队中');
        node.progress = Number.isFinite(Number(res?.progress)) ? Number(res.progress) : 20;
        save();
        paint(nodeId);
        reportStatus(node, { message: node.stage, tone: 'running', task: res || {} });
        if (node.jobId) {
          pollJob(nodeId, false);
        }
      } catch (err) {
        node.status = 'failed';
        node.stage = '失败';
        node.error = String(err?.message || err || 'Colab 超分提交失败');
        save();
        paint(nodeId);
        reportStatus(node, { message: node.error, tone: 'error', task: { error: node.error, status: 'failed' } });
        host.showError?.(node.error);
      }
    }

    function bindEvents(root) {
      const targetRoot = (root && typeof root.addEventListener === 'function')
        ? root
        : (typeof document !== 'undefined' ? (document.getElementById?.('deskCanvasWorld') || document) : null);
      if (!targetRoot || typeof targetRoot.addEventListener !== 'function' || boundRoot === targetRoot) return;
      boundRoot = targetRoot;

      targetRoot.addEventListener('click', event => {
        const nodeEl = event.target?.closest?.(`.desk-node[data-node-type="${M.TYPE}"]`);
        if (!nodeEl) return;
        const nodeId = nodeEl.dataset.nodeId;
        const node = getNode(nodeId);
        if (!node) return;

        const kindBtn = event.target.closest?.('[data-colab-upscale-kind]');
        if (kindBtn && !kindBtn.disabled) {
          if (node.lockedKind) return;
          const nextKind = M.normalizeKind(kindBtn.dataset.colabUpscaleKind);
          if (node.mediaKind !== nextKind) {
            applyKindAndModel(node, nextKind);
            pruneMismatchedDownstreamEdges(node.id, nextKind);
            save();
            paint(nodeId);
          }
          return;
        }

        const statusBtn = event.target.closest?.('[data-colab-upscale-status-btn]');
        if (statusBtn) {
          showStatus(nodeId);
          return;
        }

        const actionBtn = event.target.closest?.('[data-colab-upscale-action]');
        if (actionBtn) {
          const action = actionBtn.dataset.colabUpscaleAction;
          if (action === 'run') run(nodeId);
          else if (action === 'stop') stop(nodeId);
          else handleModelAction(nodeId, action);
        }
      });

      const handleValueChange = event => {
        const nodeEl = event.target?.closest?.(`.desk-node[data-node-type="${M.TYPE}"]`);
        if (!nodeEl) return;
        const nodeId = nodeEl.dataset.nodeId;
        const node = getNode(nodeId);
        if (!node) return;

        const fieldEl = event.target?.closest?.('[data-colab-upscale-field]');
        if (fieldEl && fieldEl.dataset.colabUpscaleField === 'modelId') {
          applyKindAndModel(node, node.mediaKind, fieldEl.value);
          save();
          paint(nodeId);
          return;
        }

        const paramEl = event.target?.closest?.('[data-colab-upscale-param]');
        if (paramEl) {
          const key = paramEl.dataset.colabUpscaleParam;
          const rawVal = paramEl.value;
          node.parameters = { ...(node.parameters || {}), [key]: rawVal };
          if (event.type === 'change') {
            node.parameters = M.normalizeParameters(node.modelId, node.parameters, getModelsCatalog());
            save();
            paint(nodeId);
          } else {
            save();
          }
          return;
        }

        const toggleEl = event.target?.closest?.('[data-colab-upscale-toggle]');
        if (toggleEl) {
          const key = toggleEl.dataset.colabUpscaleToggle;
          if (key === 'telegramEnabled') {
            node.telegramEnabled = Boolean(toggleEl.checked);
          } else if (key === 'auto_sleep') {
            node.parameters = M.normalizeParameters(
              node.modelId,
              { ...(node.parameters || {}), auto_sleep: Boolean(toggleEl.checked) },
              getModelsCatalog(),
            );
          }
          save();
        }
      };

      targetRoot.addEventListener('change', handleValueChange);
      targetRoot.addEventListener('input', handleValueChange);

      if (!catalogListenerAttached && typeof window !== 'undefined' && window.addEventListener) {
        catalogListenerAttached = true;
        window.addEventListener(CATALOG_EVENT, () => loadCatalog(true));
      }
    }

    function reconcile() {
      bindEvents();
      let hasUpscaleNodes = false;
      Object.values(nodesMap()).forEach(node => {
        if (!node || node.type !== M.TYPE) return;
        hasUpscaleNodes = true;
        ensureSession(node);
        paint(node.id);
        if (M.active(node.status) && node.jobId) {
          const s = ensureSession(node);
          if (!s.timer && !s.polling) pollJob(node.id, true);
        }
      });
      if (hasUpscaleNodes) loadCatalog(false);
    }

    function graphChanged() {
      Object.values(nodesMap()).forEach(node => {
        if (!node || node.type !== M.TYPE) return;
        paint(node.id);
      });
    }

    function dispose(nodeId) {
      const s = sessions.get(nodeId);
      if (!s) return;
      clearPoll(s);
      if (s.heightRaf && typeof cancelAnimationFrame === 'function') cancelAnimationFrame(s.heightRaf);
      sessions.delete(nodeId);
    }

    function disposeAll() {
      if (catalogWatchTimer) {
        clearTimeout(catalogWatchTimer);
        catalogWatchTimer = 0;
      }
      Array.from(sessions.keys()).forEach(dispose);
    }

    function getCancelableTasks() {
      const list = [];
      Object.values(nodesMap()).forEach(node => {
        if (!node || node.type !== M.TYPE || !node.jobId || !M.active(node.status)) return;
        const label = node.title || 'Colab 超分';
        list.push({
          kind: 'colab_upscale',
          key: `${node.id}:${node.jobId}`,
          label,
          task_id: node.jobId,
          task_domain: 'colab_upscale',
          node_id: node.id,
          node_title: label,
          status: node.status,
          status_label: node.stage || M.STATUS_LABELS[node.status] || '超分中',
          cancel: () => stop(node.id),
        });
      });
      return list;
    }

    function showStatus(nodeId) {
      const node = getNode(nodeId);
      if (!node || node.type !== M.TYPE) return;
      reportStatus(node, {
        message: node.error || node.stage || M.STATUS_LABELS[node.status] || '未运行',
        tone: M.active(node.status) ? 'running' : (node.status === 'failed' || node.status === 'telegram_failed' ? 'error' : 'idle'),
        task: node.resultPayload || { status: node.status, error: node.error },
        explicitFocus: true,
      });
    }

    const connections = Object.freeze({
      targets: M.targets,
      policy: M.policy,
      beforeConnectCreated(fromId, toId) {
        const from = getNode(fromId);
        const to = getNode(toId);
        if (!from || !to) return;
        if (to.type === M.TYPE) {
          const srcKind = M.sourceKindForNode(from);
          if (!srcKind) return;
          enforceSingleUpstreamEdge(to.id, from.id);
          to.lockedKind = srcKind;
          applyKindAndModel(to, srcKind);
          pruneMismatchedDownstreamEdges(to.id, srcKind);
        } else if (from.type === M.TYPE && !from.lockedKind && M.OUTPUT_TYPES.includes(to.type)) {
          applyKindAndModel(from, to.type);
        }
      },
      changed(fromId, toId) {
        const from = getNode(fromId);
        const to = getNode(toId);
        if (to?.type === M.TYPE) {
          enforceSingleUpstreamEdge(to.id, fromId);
          syncNodeConnections(to.id);
          paint(to.id);
          save();
        }
        if (from?.type === M.TYPE) {
          syncNodeConnections(from.id);
          paint(from.id);
          if (to && M.OUTPUT_TYPES.includes(to.type) && from.resultPayload && from.resultKind === to.type) {
            Promise.resolve(publishResultToTarget(from, to, from.resultPayload)).catch(() => {});
          }
          save();
        }
      },
      removed(removedEdges = []) {
        const list = Array.isArray(removedEdges) ? removedEdges : (removedEdges ? [removedEdges] : []);
        const touched = new Set();
        list.forEach(edge => {
          if (!edge) return;
          if (getNode(edge.to)?.type === M.TYPE) touched.add(edge.to);
          if (getNode(edge.from)?.type === M.TYPE) touched.add(edge.from);
        });
        touched.forEach(id => {
          syncNodeConnections(id);
          paint(id);
        });
        if (touched.size) save();
      },
    });

    return {
      id: M.TYPE,
      types: [M.TYPE],
      connections,
      nodeHtml,
      paint,
      reconcile,
      dispose,
      disposeAll,
      graphChanged,
      refreshTaskNode: paint,
      getCancelableTasks,
      showStatus,
      run,
      stop,
      loadCatalog,
      syncNodeConnections,
      describeUpstream,
    };
  }

  window.DesktopCanvasColabUpscale = Object.freeze({ create });
})();
