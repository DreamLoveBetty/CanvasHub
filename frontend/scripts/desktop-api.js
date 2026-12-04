(function () {
  function requireApi() {
    if (typeof api === 'undefined' || !api.json) {
      throw new Error('API helper 未加载');
    }
    return api;
  }

  function blobToDataUrl(blob) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result || ''));
      reader.onerror = () => reject(new Error('图片读取失败'));
      reader.readAsDataURL(blob);
    });
  }

  function fileToDataUrl(file) {
    return blobToDataUrl(file);
  }

  async function imageUrlToDataUri(url) {
    if (!url) return '';
    if (String(url).startsWith('data:')) return String(url);
    const blob = await requireApi().blob(url);
    return blobToDataUrl(blob);
  }

  async function importImageUrl(url) {
    const sourceUrl = String(url || '').trim();
    if (!/^https?:\/\//i.test(sourceUrl)) throw new Error('仅支持 HTTP 或 HTTPS 图片地址');
    const response = await requireApi().request('/api/images/import-url', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ url: sourceUrl })
    });
    if (!response.ok) {
      let message = `HTTP ${response.status}`;
      try {
        const payload = await response.json();
        message = payload?.error || message;
      } catch (error) {}
      throw new Error(message);
    }
    const blob = await response.blob();
    const rawFilename = String(response.headers.get('X-CanvasHub-Filename') || '').trim();
    let filename = '';
    if (rawFilename) {
      try {
        filename = decodeURIComponent(rawFilename);
      } catch (error) {
        filename = rawFilename;
      }
    }
    return {
      blob,
      filename,
      mimeType: blob.type || response.headers.get('Content-Type') || '',
      sourceUrl
    };
  }

  async function normalizeImages(images) {
    const converted = await Promise.all((images || []).map(async item => {
      const raw = item?.base64 || item?.url || '';
      return imageUrlToDataUri(raw);
    }));
    return converted.filter(Boolean);
  }

  function stableReferenceUrl(item) {
    const url = String(item?.imageUrl || item?.url || '').trim();
    if (!url || url.startsWith('blob:') || url.startsWith('data:')) return '';
    return url;
  }

  function normalizeLineageReferences(images) {
    const refs = [];
    const seen = new Set();
    (Array.isArray(images) ? images : []).forEach((item, index) => {
      const taskId = String(item?.taskId || item?.task_id || '').trim();
      const rawAssetId = String(item?.assetId || item?.asset_id || '').trim();
      // Old saved canvas nodes may carry a history task ID as sourceAssetId.
      // Preserve the task + image locator, not a fabricated gallery identity.
      const assetId = rawAssetId === taskId ? '' : rawAssetId;
      const imageUrl = stableReferenceUrl(item);
      const file = String(item?.file || '').slice(0, 160);
      const sourceNodeId = String(item?.sourceNodeId || '').trim();
      if (!assetId && !taskId && !imageUrl && !sourceNodeId) return;
      const key = assetId || ((taskId || imageUrl || file) ? `${taskId}:${imageUrl}:${file}` : '') || sourceNodeId;
      if (seen.has(key)) return;
      seen.add(key);
      refs.push({
        asset_id: assetId,
        task_id: taskId,
        image_url: imageUrl,
        title: String(item?.title || item?.name || item?.file || `参考图 ${index + 1}`).slice(0, 160),
        prompt: String(item?.prompt || '').slice(0, 500),
        file,
        source: String(item?.source || '').slice(0, 48),
        source_node_id: sourceNodeId,
        index
      });
    });
    return refs.slice(0, 16);
  }

  function buildLineage(referenceImages) {
    const refs = normalizeLineageReferences(referenceImages);
    if (!refs.length) return null;
    return {
      reference_assets: refs,
      reference_asset_ids: [...new Set(refs.map(item => item.asset_id).filter(Boolean))],
      source_task_ids: [...new Set(refs.map(item => item.task_id).filter(Boolean))]
    };
  }

  async function submitTaskConfig(config = {}) {
    const provider = config.provider || 'gpt';
    const prompt = String(config.prompt || (provider === 'upscale' ? '高清放大' : '')).trim();
    if (!prompt) {
      throw new Error('请输入提示词');
    }

    const client = requireApi();
    const params = config.params || {};
    const outputControls = DesktopState.state.output || {};
    const archiveEnabled = params.archiveEnabled ?? params.archive_enabled ?? (outputControls.archiveEnabled !== false);
    const telegramEnabled = params.telegramEnabled ?? params.telegram_enabled ?? (outputControls.telegramEnabled !== false);
    const lineage = buildLineage(config.referenceImages || []);
    const images = await normalizeImages(config.referenceImages || []);

    if (provider === 'gpt') {
      const taskType = DesktopState.normalizeGptTaskType(params.gptTaskType, 'image');
      const requestedRoute = DesktopState.normalizeGptProviderRoute(
        params.gptProviderRoute,
        DesktopState.state.params.gptProviderRoute || 'codex'
      );
      const body = {
        prompt,
        ratio: DesktopState.normalizeRatio(params.ratio, '9:16'),
        resolution: DesktopState.normalizeResolution(params.resolution, '2k'),
        quality: DesktopState.normalizeGptQuality(params.quality, 'auto'),
        image_count: DesktopState.clamp(params.imageCount, 1, 8, 1),
        moderation: DesktopState.normalizeModeration(params.moderation, 'auto'),
        task_type: taskType,
        prompt_mode: DesktopState.normalizePromptMode(params.promptMode, 'smart'),
        gpt_provider_route: taskType === 'ppt' ? 'chatgpt_pool' : requestedRoute,
        use_third_party_api: taskType !== 'ppt' && requestedRoute === 'third_party_image_api',
        main_model: DesktopState.normalizeGptMainModel(params.gptMainModel, DesktopState.state.params.gptMainModel || 'gpt-5.5'),
        reasoning_effort: DesktopState.normalizeReasoningEffort(params.reasoningEffort, DesktopState.state.params.reasoningEffort || 'medium'),
        archive_enabled: archiveEnabled,
        telegram_enabled: telegramEnabled
      };
      const endpoint = taskType === 'image' && images.length ? '/api/gpt/edit' : '/api/gpt/generate';
      if (images.length) {
        body.images = images;
        if (config.mask) body.mask = config.mask;
      }
      if (lineage) body.lineage = lineage;
      return client.json(endpoint, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body)
      });
    }

    if (provider === 'google') {
      const googleRoute = DesktopState.normalizeGoogleProviderRoute(params.googleProviderRoute);
      const googleModel = googleRoute === 'google_web' ? 'gemini-3-pro-image' : typeof DesktopState.normalizeGoogleModel === 'function'
        ? DesktopState.normalizeGoogleModel(params.model)
        : (params.model || 'gemini-3.1-flash-image');
      const body = {
        prompt,
        ratio: DesktopState.normalizeRatio(params.ratio, '1:1'),
        quality: googleRoute === 'google_web' ? '2k' : DesktopState.normalizeResolution(params.resolution, '2k'),
        model: googleModel,
        params: {
          google_provider_route: googleRoute,
          archive_enabled: archiveEnabled,
          telegram_enabled: telegramEnabled
        }
      };
      if (images.length) {
        body.images = images;
        body.feature = 'edit';
      }
      if (lineage) body.lineage = lineage;
      return client.json(images.length ? '/edit' : '/generate', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body)
      });
    }

    const extSubmit = window.DesktopLocalExtensions?.getSubmitProvider?.(provider);
    if (extSubmit) {
      return extSubmit(client, { config, images, lineage, telegramEnabled });
    }

    if (provider === 'kandinsky_sr') {
      return window.DesktopKandinskySrAPI.submit(client, { config, images, lineage, telegramEnabled });
    }

    if (provider === 'upscale') {
      if (!images.length) {
        throw new Error('请先连接或上传一张图片');
      }
      const body = {
        prompt,
        images: [images[0]],
        model: params.model || '4x-UltraSharp',
        tile_size: DesktopState.clamp(params.tileSize ?? params.tile_size, 64, 2048, 256),
        tile_overlap: DesktopState.clamp(params.tileOverlap ?? params.tile_overlap, 0, 256, 32),
        device: params.device || 'auto',
        archive_enabled: true,
        telegram_enabled: telegramEnabled
      };
      if (lineage) body.lineage = lineage;
      return client.json('/api/upscale/run', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body)
      });
    }

    if (provider === 'comfy') {
      const uploaded = [];
      for (const reference of config.referenceVideos || []) uploaded.push(await uploadComfyVideo(client, reference));
      const uploadedAudios = [];
      for (const reference of config.referenceAudios || []) uploadedAudios.push(await uploadComfyAudio(client, reference));
      // Tagged workflows send one entry per slot; '' leaves that slot to the workflow's own value.
      const bySlot = (order, values) => order.map(index => (index >= 0 ? values[index] || '' : ''));
      const slotImages = Array.isArray(config.imageSlotOrder)
        ? bySlot(config.imageSlotOrder, await Promise.all((config.referenceImages || []).map(item => imageUrlToDataUri(item?.base64 || item?.url || ''))))
        : null;
      const videos = Array.isArray(config.videoSlotOrder) ? bySlot(config.videoSlotOrder, uploaded) : uploaded;
      const audios = Array.isArray(config.audioSlotOrder) ? bySlot(config.audioSlotOrder, uploadedAudios) : [];
      return client.json('/api/comfy/run', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          prompt,
          width: DesktopState.clamp(Math.round(Number(params.width || 1024) / 8) * 8, 64, 8192, 1024),
          height: DesktopState.clamp(Math.round(Number(params.height || 1024) / 8) * 8, 64, 8192, 1024),
          workflow: params.workflow || '',
          workflow_parameters: params.workflowParameters || params.workflow_parameters || {},
          image: slotImages ? undefined : (images[0] || undefined),
          images: slotImages || images.slice(0, 8),
          videos,
          audios,
          negative_prompt: config.negativePrompt || '',
          archive_enabled: true,
          telegram_enabled: telegramEnabled
        })
      });
    }

    throw new Error(`暂不支持的模型：${provider}`);
  }

  // Video nodes hold same-origin archive/API URLs or local blob:/data: URLs. Never send the
  // auth header to another origin; the server forwards the bytes to ComfyUI's input folder.
  async function uploadComfyVideo(client, reference) {
    const raw = String(reference?.url || '').trim();
    let blob;
    if (/^(blob|data):/i.test(raw)) {
      blob = await (await fetch(raw)).blob();
    } else {
      const url = new URL(raw, window.location.href);
      if (!raw || url.origin !== window.location.origin) throw new Error('请连接本地视频节点');
      blob = await client.blob(url.pathname + url.search);
    }
    if (!blob.size || blob.size > 200 * 1024 * 1024) throw new Error('视频须小于 200 MB');
    const response = await client.request(`/api/comfy/upload_video?name=${encodeURIComponent(reference?.name || 'source.mp4')}`, {
      method: 'POST',
      body: blob
    });
    let result = {};
    try { result = await response.json(); } catch (_error) { /* Non-JSON error body. */ }
    if (!response.ok || !result.name) throw new Error(result.error || `视频上传失败：HTTP ${response.status}`);
    return result.name;
  }

  // Audio nodes hold a local asset-store blob (imports) or a same-origin URL (results / archive).
  async function uploadComfyAudio(client, reference) {
    let blob = reference?.assetId && window.DesktopAudioAssets ? await window.DesktopAudioAssets.get(reference.assetId) : null;
    if (!blob) {
      const raw = String(reference?.url || '').trim();
      if (/^(blob|data):/i.test(raw)) {
        blob = await (await fetch(raw)).blob();
      } else {
        const url = new URL(raw, window.location.href);
        if (!raw || url.origin !== window.location.origin) throw new Error('请连接本地音频节点');
        blob = await client.blob(url.pathname + url.search);
      }
    }
    if (!blob?.size || blob.size > 50 * 1024 * 1024) throw new Error('音频须小于 50 MB');
    const response = await client.request(`/api/comfy/upload_audio?name=${encodeURIComponent(reference?.name || 'source.mp3')}`, {
      method: 'POST',
      body: blob
    });
    let result = {};
    try { result = await response.json(); } catch (_error) { /* Non-JSON error body. */ }
    if (!response.ok || !result.name) throw new Error(result.error || `音频上传失败：HTTP ${response.status}`);
    return result.name;
  }

  async function submitCurrentTask() {
    const { state } = DesktopState;
    return submitTaskConfig({
      prompt: state.prompt,
      provider: state.provider,
      params: state.params,
      referenceImages: state.referenceImages
    });
  }

  function splitBatchPrompts(prompt) {
    return String(prompt || '')
      .split(/\n\s*\n|\r?\n/)
      .map(item => item.trim())
      .filter(Boolean);
  }

  function getBatchPrompts(config = {}) {
    const explicit = Array.isArray(config.batchPrompts)
      ? config.batchPrompts.map(item => String(item || '').trim()).filter(Boolean)
      : [];
    return explicit.length ? explicit : splitBatchPrompts(config.prompt);
  }

  async function submitBatchConfig(config = {}) {
    const prompts = getBatchPrompts(config);
    if (prompts.length < 2) throw new Error('批量模式至少需要 2 条提示词');
    if ((config.referenceImages || []).length) {
      throw new Error('批量第一版暂不支持带参考图的编辑任务');
    }
    const provider = config.provider || 'gpt';
    if (!['gpt', 'google'].includes(provider)) {
      throw new Error('批量第一版只支持 GPT 和 Google 纯生成任务');
    }
    const outputControls = DesktopState.state.output || {};
    const batchParams = { ...(config.params || {}) };
    if (provider === 'google') {
      batchParams.google_provider_route = DesktopState.normalizeGoogleProviderRoute(batchParams.googleProviderRoute);
      if (batchParams.google_provider_route === 'google_web') {
        batchParams.model = 'gemini-3-pro-image';
        batchParams.resolution = '2k';
      }
    }
    delete batchParams.googleProviderRoute;
    if (batchParams.archiveEnabled == null && batchParams.archive_enabled == null) {
      batchParams.archive_enabled = outputControls.archiveEnabled !== false;
    }
    if (batchParams.telegramEnabled == null && batchParams.telegram_enabled == null) {
      batchParams.telegram_enabled = outputControls.telegramEnabled !== false;
    }
    return requireApi().json('/api/tasks/batch', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        provider,
        prompts,
        params: batchParams
      })
    });
  }

  function getStatus(taskId) {
    if (!taskId) return Promise.reject(new Error('缺少 task_id'));
    return requireApi().json(`/api/status/${encodeURIComponent(taskId)}`);
  }

  function getRuntimeRecentTasks(limit = 20) {
    const safeLimit = Math.max(1, Math.min(100, Number(limit || 20) || 20));
    return requireApi().json(`/api/tasks/runtime_recent?limit=${encodeURIComponent(safeLimit)}`);
  }

  function getGenerationEvents(runId, options = {}) {
    const id = String(runId || '').trim();
    if (!id) return Promise.reject(new Error('缺少 generation run_id'));
    const query = new URLSearchParams();
    query.set('limit', Math.max(1, Math.min(1000, Number(options.limit || 50))));
    query.set('offset', Math.max(0, Number(options.offset || 0)));
    return requireApi().json(`/api/generation-events/${encodeURIComponent(id)}?${query.toString()}`);
  }

  function listAgentRuns(options = {}) {
    const query = new URLSearchParams();
    query.set('limit', Math.max(1, Math.min(100, Number(options.limit || 20))));
    query.set('offset', Math.max(0, Number(options.offset || 0)));
    if (options.status) query.set('status', String(options.status));
    return requireApi().json(`/api/agent/runs?${query.toString()}`);
  }

  function createAgentRun(payload = {}) {
    return requireApi().json('/api/agent/runs', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
  }

  function getAgentRun(runId, options = {}) {
    const id = String(runId || '').trim();
    if (!id) return Promise.reject(new Error('缺少 agent run_id'));
    const query = new URLSearchParams();
    query.set('events_since', Math.max(0, Number(options.eventsSince ?? options.events_since ?? 0)));
    query.set('event_limit', Math.max(1, Math.min(1000, Number(options.eventLimit ?? options.event_limit ?? 240))));
    return requireApi().json(`/api/agent/runs/${encodeURIComponent(id)}?${query.toString()}`);
  }

  function deleteAgentRun(runId) {
    const id = String(runId || '').trim();
    if (!id) return Promise.reject(new Error('缺少 agent run_id'));
    return requireApi().json(`/api/agent/runs/${encodeURIComponent(id)}`, {
      method: 'DELETE'
    });
  }

  function controlAgentRun(runId, action, payload = {}) {
    const id = String(runId || '').trim();
    const allowed = new Set(['approve', 'revise', 'pause', 'resume', 'cancel', 'rollback']);
    if (!id) return Promise.reject(new Error('缺少 agent run_id'));
    if (!allowed.has(String(action || ''))) return Promise.reject(new Error('无效的 Agent 操作'));
    return requireApi().json(`/api/agent/runs/${encodeURIComponent(id)}/${action}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload || {})
    });
  }

  function submitAgentAction(runId, actionId, payload = {}) {
    const id = String(runId || '').trim();
    const action = String(actionId || '').trim();
    if (!id || !action) return Promise.reject(new Error('缺少 Agent 动作标识'));
    return requireApi().json(`/api/agent/runs/${encodeURIComponent(id)}/actions/${encodeURIComponent(action)}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload || {})
    });
  }

  function getUpscaleModels() {
    return requireApi().json('/api/upscale/models');
  }

  function getUpscaleComponentStatus() {
    return requireApi().json('/api/upscale/component/status');
  }

  function installUpscaleComponent(options = {}) {
    return requireApi().json('/api/upscale/component/install', {
      method: 'POST',
      body: JSON.stringify({ force: options.force === true }),
    });
  }

  function removeUpscaleComponent() {
    return requireApi().json('/api/upscale/component/remove', {
      method: 'POST',
      body: JSON.stringify({}),
    });
  }

  function getBatch(batchId) {
    if (!batchId) return Promise.reject(new Error('缺少 batch_id'));
    return requireApi().json(`/api/batches/${encodeURIComponent(batchId)}`);
  }

  function controlBatch(batchId, action) {
    if (!batchId) return Promise.reject(new Error('缺少 batch_id'));
    if (!['pause', 'resume', 'cancel'].includes(action)) return Promise.reject(new Error('无效的批量操作'));
    return requireApi().json(`/api/batches/${encodeURIComponent(batchId)}/${action}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({})
    });
  }

  function cancelTask(taskId) {
    if (!taskId) return Promise.reject(new Error('缺少 task_id'));
    return requireApi().json(`/api/tasks/${encodeURIComponent(taskId)}/cancel`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({})
    });
  }

  function retryTask(taskId) {
    if (!taskId) return Promise.reject(new Error('缺少 task_id'));
    return requireApi().json(`/api/tasks/${encodeURIComponent(taskId)}/retry`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({})
    });
  }

  function getHistory(limit = 24, offset = 0) {
    return requireApi().json(`/api/history?limit=${limit}&offset=${offset}`);
  }

  function getAssets(options = {}) {
    const params = new URLSearchParams();
    params.set('limit', options.limit || 200);
    params.set('offset', options.offset || 0);
    if (options.query) params.set('query', options.query);
    if (options.filter) params.set('filter', options.filter);
    if (options.tag) params.set('tag', options.tag);
    if (options.ratio) params.set('ratio', options.ratio);
    if (options.orientation) params.set('orientation', options.orientation);
    if (options.format) params.set('format', options.format);
    if (options.resolution) params.set('resolution', options.resolution);
    if (options.source) params.set('source', options.source);
    if (options.includeHidden) params.set('include_hidden', '1');
    if (options.fields) params.set('fields', options.fields);
    if (options.refresh) params.set('refresh', '1');
    return requireApi().json(`/api/assets?${params.toString()}`);
  }

  function getAssetDetail(assetId) {
    if (!assetId) return Promise.reject(new Error('缺少资产 ID'));
    return requireApi().json(`/api/assets/detail?id=${encodeURIComponent(assetId)}`);
  }

  function updateAssetMeta(assetId, patch = {}) {
    if (!assetId) return Promise.reject(new Error('缺少资产 ID'));
    return requireApi().json('/api/assets/meta', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        asset_id: assetId,
        ...patch
      })
    });
  }

  function listAssetSets(options = {}) {
    const params = new URLSearchParams();
    params.set('limit', options.limit || 80);
    params.set('offset', options.offset || 0);
    if (options.query) params.set('query', options.query);
    if (options.tag) params.set('tag', options.tag);
    return requireApi().json(`/api/assets/sets?${params.toString()}`);
  }

  function saveAssetSet(payload = {}) {
    return requireApi().json('/api/assets/sets', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
  }

  function deleteAssetSet(setId) {
    if (!setId) return Promise.reject(new Error('缺少候选集 ID'));
    return requireApi().json(`/api/assets/sets/${encodeURIComponent(setId)}`, {
      method: 'DELETE'
    });
  }

  function deleteAsset(assetId) {
    if (!assetId) return Promise.reject(new Error('缺少资产 ID'));
    return requireApi().json(`/api/assets/${encodeURIComponent(assetId)}`, {
      method: 'DELETE'
    });
  }

  function deleteAssets(assetIds) {
    const ids = (Array.isArray(assetIds) ? assetIds : [assetIds])
      .map(value => String(value || '').trim())
      .filter(Boolean);
    if (!ids.length) return Promise.reject(new Error('缺少资产 ID'));
    return requireApi().json('/api/assets/delete-batch', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ asset_ids: ids })
    });
  }

  function getAssetHealth() {
    return requireApi().json('/api/assets/health');
  }

  // Local video for a canvas video node: raw bytes in, an archive /video/ URL and ffprobe metadata out.
  async function uploadVideo(file, name) {
    if (!(file instanceof Blob) || !file.size) throw new Error('视频文件为空');
    if (file.size > 200 * 1024 * 1024) throw new Error('视频须小于 200 MB');
    const response = await requireApi().request(`/api/video/upload?name=${encodeURIComponent(name || file.name || 'video.mp4')}`, {
      method: 'POST',
      body: file
    });
    let payload = {};
    try { payload = await response.json(); } catch (error) {}
    if (!response.ok) throw new Error(payload?.error || `HTTP ${response.status}`);
    return {
      mediaUrl: String(payload.url || ''),
      mediaName: String(payload.name || ''),
      mimeType: String(payload.mime_type || 'video/mp4'),
      mediaWidth: Number(payload.width || 0),
      mediaHeight: Number(payload.height || 0),
      fps: Number(payload.fps || 0),
      durationSeconds: Number(payload.duration_seconds || 0),
      fileSize: Number(payload.file_size || 0)
    };
  }

  function listVideoAssets(options = {}) {
    const params = new URLSearchParams();
    params.set('limit', options.limit || 500);
    params.set('offset', options.offset || 0);
    if (options.query) params.set('query', options.query);
    if (options.source) params.set('source', options.source);
    if (options.filter) params.set('filter', options.filter);
    if (options.refresh) params.set('refresh', '1');
    return requireApi().json(`/api/assets/videos?${params.toString()}`);
  }

  function deleteVideoAssets(paths) {
    const cleanPaths = (Array.isArray(paths) ? paths : [paths]).map(value => String(value || '').trim()).filter(Boolean);
    if (!cleanPaths.length) return Promise.reject(new Error('缺少视频路径'));
    return requireApi().json('/api/assets/videos/delete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ paths: cleanPaths })
    });
  }

  function revealVideoAsset(path) {
    const cleanPath = String(path || '').trim();
    if (!cleanPath) return Promise.reject(new Error('缺少视频路径'));
    return requireApi().json('/api/assets/videos/reveal', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path: cleanPath })
    });
  }

  // Generated audio archived under <archive>/audio/; undo goes through undoAssetDelete.
  function listAudioAssets(options = {}) {
    const params = new URLSearchParams();
    params.set('limit', options.limit || 500);
    params.set('offset', options.offset || 0);
    if (options.query) params.set('query', options.query);
    return requireApi().json(`/api/assets/audio?${params.toString()}`);
  }

  function deleteAudioAssets(paths) {
    const cleanPaths = (Array.isArray(paths) ? paths : [paths]).map(value => String(value || '').trim()).filter(Boolean);
    if (!cleanPaths.length) return Promise.reject(new Error('缺少音频路径'));
    return requireApi().json('/api/assets/audio/delete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ paths: cleanPaths })
    });
  }

  function getAudioAssetBlob(url) {
    const parsed = new URL(String(url || ''), window.location.href);
    if (parsed.origin !== window.location.origin || parsed.pathname !== '/api/assets/audio/file') {
      return Promise.reject(new Error('只能读取资产库中的音频'));
    }
    return requireApi().blob(parsed.pathname + parsed.search);
  }

  function getAudioPeaks(path) {
    return requireApi().json(`/api/assets/audio/peaks?path=${encodeURIComponent(String(path || ''))}`);
  }

  function getUnarchivedAudio() {
    return requireApi().json('/api/audio/unarchived');
  }

  function archiveExistingAudio() {
    return requireApi().json('/api/audio/archive', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({})
    });
  }

  function listEditableFiles(options = {}) {
    const params = new URLSearchParams();
    params.set('limit', options.limit || 200);
    if (options.query) params.set('query', options.query);
    if (options.kind) params.set('kind', options.kind);
    if (options.includeLocal === false) params.set('include_local', '0');
    return requireApi().json(`/api/editable-files?${params.toString()}`);
  }

  function sendEditableFile(payload = {}) {
    return requireApi().json('/api/editable-files/send', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
  }

  function deleteEditableFile(payload = {}) {
    return requireApi().json('/api/editable-files/delete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
  }

  function getSystemDiagnostics() {
    return requireApi().json('/api/system/diagnostics');
  }

  function getAppUpdateStatus() {
    return requireApi().json('/api/app/update-status');
  }

  function getSystemSettings() {
    return requireApi().json('/api/system/settings');
  }

  function getComfyWorkflows(includeDisabled = false) {
    return requireApi().json(`/api/comfy/workflows${includeDisabled ? '?include_disabled=1' : ''}`);
  }

  function testComfyConnection(config = {}) {
    const query = new URLSearchParams();
    if (String(config.base_url || '').trim()) query.set('base_url', String(config.base_url).trim());
    if (String(config.timeout_seconds || '').trim()) query.set('timeout_seconds', String(config.timeout_seconds).trim());
    const suffix = query.toString();
    return requireApi().json(`/api/comfy/health${suffix ? `?${suffix}` : ''}`);
  }

  function saveComfyWorkflowConfig(config = {}) {
    return requireApi().json('/api/comfy/workflow/config', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(config)
    });
  }

  function saveSystemSettings(config = {}) {
    return requireApi().json('/api/system/settings', {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(config)
    });
  }

  function verifyPinterestAuth() {
    return requireApi().json('/api/pinterest/auth/verify', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({})
    });
  }

  function startPinterestAuth() {
    return requireApi().json('/api/pinterest/auth/start', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({})
    });
  }

  function completePinterestAuth(sessionId = '') {
    return requireApi().json('/api/pinterest/auth/complete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ session_id: sessionId })
    });
  }

  function cancelPinterestAuth(sessionId = '') {
    return requireApi().json('/api/pinterest/auth/cancel', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ session_id: sessionId })
    });
  }

  function logoutPinterestAuth() {
    return requireApi().json('/api/pinterest/auth/logout', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({})
    });
  }

  function getPinterestLibrary(options = {}) {
    const params = new URLSearchParams();
    params.set('limit', options.limit || 200);
    if (options.boardId || options.board_id) params.set('board_id', options.boardId || options.board_id);
    if (options.refresh) params.set('refresh', '1');
    if (options.localOnly || options.local_only) params.set('local_only', '1');
    return requireApi().json(`/api/pinterest/library?${params.toString()}`);
  }

  function downloadPinterestPin(payload = {}) {
    return requireApi().json('/api/pinterest/download-pin', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        board_id: payload.boardId || payload.board_id || '',
        pin_id: payload.pinId || payload.pin_id || '',
        force: Boolean(payload.force)
      })
    });
  }

  function savePinterestPrompt(payload = {}) {
    return requireApi().json('/api/pinterest/prompt', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        board_id: payload.boardId || payload.board_id || '',
        pin_id: payload.pinId || payload.pin_id || '',
        prompt: payload.prompt || ''
      })
    });
  }

  function downloadPinterestBoard(boardId = '', options = {}) {
    return requireApi().json('/api/pinterest/download-board', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        board_id: boardId,
        refresh: options.refresh !== false
      })
    });
  }

  function getPinterestDownloadStatus(runId = '') {
    const params = new URLSearchParams({ run_id: runId });
    return requireApi().json(`/api/pinterest/download-status?${params.toString()}`);
  }

  function getPinterestSyncStatus(options = {}) {
    const requestedLimit = Number(options.limit || 5000);
    const limit = Number.isFinite(requestedLimit)
      ? Math.max(20, Math.min(5000, Math.trunc(requestedLimit)))
      : 5000;
    const params = new URLSearchParams({ limit: String(limit) });
    if (options.refresh) params.set('refresh', '1');
    return requireApi().json(`/api/pinterest/sync-status?${params.toString()}`);
  }

  function getGptConfig() {
    return requireApi().json('/api/gpt/config');
  }

  function getGptModels(refresh = false) {
    return requireApi().json(`/api/gpt/models${refresh ? '?refresh=1' : ''}`);
  }

  function saveGptConfig(config = {}) {
    return requireApi().json('/api/gpt/config', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(config)
    });
  }

  function getChatgptPoolStatus() {
    return requireApi().json('/api/gpt-pool/status');
  }

  function getChatgptPoolAccounts() {
    return requireApi().json('/api/gpt-pool/accounts');
  }

  function startChatgptPoolOAuth(payload = {}) {
    return requireApi().json('/api/gpt-pool/oauth/start', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
  }

  function finishChatgptPoolOAuth(payload = {}) {
    return requireApi().json('/api/gpt-pool/oauth/finish', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
  }

  function openChatgptPoolOAuthClean(payload = {}) {
    return requireApi().json('/api/gpt-pool/oauth/open-clean', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
  }

  function importChatgptPoolAccounts(payload = {}) {
    return requireApi().json('/api/gpt-pool/accounts/import', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
  }

  function importLocalChatgptPoolAuth(payload = {}) {
    return requireApi().json('/api/gpt-pool/accounts/import-local-auth', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
  }

  function refreshChatgptPoolAccounts(payload = {}) {
    return requireApi().json('/api/gpt-pool/accounts/refresh', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
  }

  function updateChatgptPoolAccount(payload = {}) {
    return requireApi().json('/api/gpt-pool/accounts/update', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
  }

  function startChatgptPoolAccountVerification(payload = {}) {
    return requireApi().json('/api/gpt-pool/accounts/verify/start', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
  }

  function completeChatgptPoolAccountVerification(payload = {}) {
    return requireApi().json('/api/gpt-pool/accounts/verify/complete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
  }

  function deleteChatgptPoolAccounts(payload = {}) {
    return requireApi().json('/api/gpt-pool/accounts/delete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
  }

  function getManagedCodexOAuthStatus() {
    return requireApi().json('/api/managed-codex-oauth/status');
  }

  function startManagedCodexOAuth(payload = {}) {
    return requireApi().json('/api/managed-codex-oauth/start', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
  }

  function finishManagedCodexOAuth(payload = {}) {
    return requireApi().json('/api/managed-codex-oauth/finish', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
  }

  function refreshManagedCodexOAuth(payload = {}) {
    return requireApi().json('/api/managed-codex-oauth/refresh', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
  }

  function importManagedCodexOAuth(payload = {}) {
    return requireApi().json('/api/managed-codex-oauth/import', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
  }

  function updateManagedCodexOAuthAccount(payload = {}) {
    return requireApi().json('/api/managed-codex-oauth/update', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
  }

  function selectManagedCodexOAuthAccount(payload = {}) {
    return requireApi().json('/api/managed-codex-oauth/select', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
  }

  function deleteManagedCodexOAuthAccount(payload = {}) {
    return requireApi().json('/api/managed-codex-oauth/delete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
  }

  function logoutManagedCodexOAuth(payload = {}) {
    return requireApi().json('/api/managed-codex-oauth/logout', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
  }

  function getPromptConfig(provider = '', options = {}) {
    const query = new URLSearchParams();
    if (provider) query.set('provider', provider);
    if (options.refresh) query.set('refresh', '1');
    const suffix = query.toString() ? `?${query.toString()}` : '';
    return requireApi().json(`/api/prompt/config${suffix}`);
  }

  function getPromptModels(provider = '') {
    const suffix = provider ? `?provider=${encodeURIComponent(provider)}` : '';
    return requireApi().json(`/api/prompt/models${suffix}`);
  }

  function savePromptConfig(config = {}) {
    return requireApi().json('/api/prompt/config', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(config)
    });
  }

  function polishPromptText(payload = {}) {
    return requireApi().json('/api/prompt/polish', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
  }

  // Model-specific rules are independent of the generic polish skill.
  function rewritePromptPE({ text, profile } = {}, { signal } = {}) {
    return requireApi().json('/api/prompt/pe', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text, profile }),
      signal
    });
  }

  function promptChat(payload = {}) {
    return requireApi().json('/api/prompt/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
  }

  function promptAssistantChat(payload = {}) {
    return requireApi().json('/api/prompt/assistant-chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
  }

  async function promptAssistantChatStream(payload = {}, handlers = {}) {
    const resp = await requireApi().request('/api/prompt/assistant-chat/stream', {
      method: 'POST',
      headers: {
        'Accept': 'application/x-ndjson',
        'Content-Type': 'application/json'
      },
      body: JSON.stringify(payload)
    });
    if (!resp.ok) {
      let detail = '';
      try {
        const data = await resp.json();
        detail = data?.error || data?.message || '';
      } catch (e) {
        try { detail = await resp.text(); } catch (_) {}
      }
      throw new Error(detail || `HTTP ${resp.status}`);
    }
    if (!resp.body || !resp.body.getReader) {
      throw new Error('当前浏览器不支持流式响应');
    }

    const reader = resp.body.getReader();
    const decoder = new TextDecoder('utf-8');
    let buffer = '';
    let finalEvent = null;

    const handleLine = line => {
      const raw = String(line || '').trim();
      if (!raw) return null;
      let event = null;
      try {
        event = JSON.parse(raw);
      } catch (error) {
        throw new Error(`流式响应解析失败：${error.message}`);
      }
      const type = String(event?.type || '');
      if (type === 'meta') {
        handlers.onMeta?.(event);
      } else if (type === 'delta') {
        handlers.onDelta?.(String(event.text || ''), event);
      } else if (type === 'done') {
        finalEvent = event;
        handlers.onDone?.(event);
      } else if (type === 'error') {
        throw new Error(event.error || '流式响应失败');
      }
      return event;
    };

    while (true) {
      const { value, done } = await reader.read();
      buffer += decoder.decode(value || new Uint8Array(), { stream: !done });
      const lines = buffer.split(/\r?\n/);
      buffer = lines.pop() || '';
      for (const line of lines) {
        const event = handleLine(line);
        if (event?.type === 'done') {
          try { await reader.cancel(); } catch (e) {}
          return finalEvent || event;
        }
      }
      if (done) break;
    }
    if (buffer.trim()) {
      const event = handleLine(buffer);
      if (event?.type === 'done') return finalEvent || event;
    }
    if (finalEvent) return finalEvent;
    throw new Error('流式响应提前结束');
  }

  function safeRewritePrompt(payload = {}) {
    return requireApi().json('/api/prompt/safe-rewrite', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
  }

  function analyzePromptImage(payload = {}) {
    return requireApi().json('/api/prompt/image-analysis', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
  }

  function analyzePromptVideo(payload = {}) {
    return requireApi().json('/api/prompt/video-analysis', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
  }

  function generatePromptVersions(payload = {}) {
    return requireApi().json('/api/prompt/versions/generate', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
  }

  function compileVideoPrompt(payload = {}) {
    return requireApi().json('/api/video/prompt-compile', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
  }

  function getStylePresets() {
    return requireApi().json('/api/prompt/style-presets');
  }

  function saveStylePreset(payload = {}) {
    return requireApi().json('/api/prompt/style-presets', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
  }

  function extractStylePreset(payload = {}) {
    return requireApi().json('/api/prompt/style-presets/extract', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
  }

  function savePromptVersion(payload = {}) {
    return requireApi().json('/api/prompt/versions', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
  }

  function getPromptBlocks(options = {}) {
    const params = new URLSearchParams();
    params.set('limit', options.limit || 500);
    params.set('offset', options.offset || 0);
    if (options.query) params.set('query', options.query);
    if (options.moduleType) params.set('module_type', options.moduleType);
    if (options.primaryType) params.set('primary_type', options.primaryType);
    if (options.favorite) params.set('favorite', 'true');
    return requireApi().json(`/api/prompt-library/blocks/list?${params.toString()}`);
  }

  function savePromptBlock(payload = {}) {
    return requireApi().json('/api/prompt-library/blocks/save', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
  }

  function deletePromptBlock(id) {
    return requireApi().json('/api/prompt-library/blocks/delete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id })
    });
  }

  function markPromptBlockUsed(id) {
    return requireApi().json('/api/prompt-library/blocks/use', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id })
    });
  }

  function extractPromptBlocks(payload = {}) {
    return requireApi().json('/api/prompt-library/blocks/extract', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
  }

  function getPromptTemplates() {
    return requireApi().json('/api/prompt-library/templates/list');
  }

  function savePromptTemplate(payload = {}) {
    return requireApi().json('/api/prompt-library/templates/save', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
  }

  function deletePromptTemplate(id) {
    return requireApi().json('/api/prompt-library/templates/delete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id })
    });
  }

  function getPromptColorSchemes() {
    return requireApi().json('/api/prompt/color-schemes');
  }

  function savePromptColorScheme(payload = {}) {
    return requireApi().json('/api/prompt/color-schemes/save', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
  }

  function deletePromptColorScheme(id) {
    return requireApi().json('/api/prompt/color-schemes/delete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id })
    });
  }

  function setPromptColorSchemeFavorite(id, favorite) {
    return requireApi().json('/api/prompt/color-schemes/favorite', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id, favorite: !!favorite })
    });
  }

  function migrateLegacyPromptColorSchemes(payload = {}) {
    return requireApi().json('/api/prompt/color-schemes/migrate-legacy', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
  }

  function getPromptSources() {
    return requireApi().json('/api/prompt-sources');
  }

  function getPromptSourceItems(options = {}) {
    const params = new URLSearchParams();
    params.set('limit', options.limit || 300);
    params.set('offset', options.offset || 0);
    if (options.source) params.set('source', options.source);
    if (options.query) params.set('query', options.query);
    if (options.tag) params.set('tag', options.tag);
    if (options.style) params.set('style', options.style);
    if (options.subject) params.set('subject', options.subject);
    if (options.type) params.set('type', options.type);
    return requireApi().json(`/api/prompt-source-items?${params.toString()}`);
  }

  function syncPromptSource(source = 'all') {
    return requireApi().json('/api/prompt-sources/sync', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ source })
    });
  }

  function stopPromptSourceSync(runId) {
    return requireApi().json('/api/prompt-sources/stop', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ run_id: runId })
    });
  }

  function getPromptSourceRun(runId) {
    if (!runId) return Promise.reject(new Error('缺少同步任务 ID'));
    return requireApi().json(`/api/prompt-sources/runs/${encodeURIComponent(runId)}`);
  }

  function getMioArchiveLibrary() {
    return requireApi().json('/api/mio-archive/library');
  }

  function checkMioArchiveUpdates() {
    return requireApi().json('/api/mio-archive/check-updates');
  }

  function startMioArchiveSync(options = {}) {
    return requireApi().json('/api/mio-archive/sync', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ force: Boolean(options.force) })
    });
  }

  function stopMioArchiveSync(runId = '') {
    return requireApi().json('/api/mio-archive/stop', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ run_id: runId })
    });
  }

  function getMioArchiveSyncRun(runId) {
    if (!runId) return Promise.reject(new Error('缺少同步任务 ID'));
    return requireApi().json(`/api/mio-archive/runs/${encodeURIComponent(runId)}`);
  }

  function cleanupAssetHealth() {
    return requireApi().json('/api/assets/health/cleanup', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({})
    });
  }

  function undoAssetDelete(batchIds) {
    const ids = Array.isArray(batchIds) ? batchIds : [batchIds];
    const cleanIds = ids.map(value => String(value || '').trim()).filter(Boolean);
    if (!cleanIds.length) return Promise.reject(new Error('没有可撤销的删除'));
    return requireApi().json('/api/assets/undo-delete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ batch_ids: cleanIds })
    });
  }

  function exportTelegram(item) {
    const filename = item?.primaryFile || item?.result_file || item?.output_file || item?.filename || '';
    if (!filename) return Promise.reject(new Error('没有可发送的原图'));
    return requireApi().json('/api/history/export_tg', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        task_id: item.task_id || item.taskId || '',
        output_file: filename,
        type: item.type || 'gpt',
        prompt: item.prompt || DesktopState.state.prompt || ''
      })
    });
  }

  function exportTelegramImageData(item) {
    const imageData = String(item?.imageData || item?.image_data || item?.base64 || '').trim();
    if (!imageData) return Promise.reject(new Error('没有可发送的原图'));
    return requireApi().json('/api/history/export_tg', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        image_data: imageData,
        filename: item.filename || item.name || 'source.png',
        type: item.type || 'source',
        prompt: item.prompt || ''
      })
    });
  }

  function getImagePath(item) {
    const paths = item?.image_paths || item?.imagePaths || [];
    if (Array.isArray(paths) && paths.length) return paths[0];
    const filename = item?.result_file || item?.output_file || item?.primaryFile || '';
    if (!filename) return '';
    if ((item?.type || '').startsWith('gpt')) return `/gpt_outputs/${filename}`;
    return `/image/${filename}`;
  }

  function addCacheBuster(url, value) {
    if (!url) return '';
    const separator = String(url).includes('?') ? '&' : '?';
    return `${url}${separator}v=${encodeURIComponent(value || Date.now())}`;
  }

  async function saveLayoutDraft(payload = {}) {
    const draftId = String(payload.draftId || payload.draft_id || '').trim();
    const endpoint = draftId ? `/api/layout/drafts/${encodeURIComponent(draftId)}` : '/api/layout/drafts';
    const body = {
      title: payload.title || '排版工作区',
      node_id: payload.nodeId || payload.node_id || '',
      project: payload.project || {},
      preview_data_url: payload.previewDataUrl || payload.preview_data_url || '',
      export_data_url: payload.exportDataUrl || payload.export_data_url || ''
    };
    return requireApi().json(endpoint, {
      method: draftId ? 'PUT' : 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    });
  }

  function loadLayoutDraft(draftId) {
    if (!draftId) return Promise.reject(new Error('缺少排版草稿 ID'));
    return requireApi().json(`/api/layout/drafts/${encodeURIComponent(draftId)}`);
  }

  function listLayoutDrafts(limit = 50, offset = 0) {
    return requireApi().json(`/api/layout/drafts?limit=${limit}&offset=${offset}`);
  }

  function listLayoutFonts() {
    return requireApi().json('/api/layout/fonts');
  }

  async function uploadLayoutAsset(draftId, file) {
    if (!draftId) throw new Error('缺少排版草稿 ID');
    if (!file) throw new Error('缺少图片文件');
    const dataUrl = await fileToDataUrl(file);
    return requireApi().json(`/api/layout/drafts/${encodeURIComponent(draftId)}/asset`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        filename: file.name || 'image.png',
        data_url: dataUrl
      })
    });
  }

  function publishLayoutDraft(payload = {}) {
    const draftId = String(payload.draftId || payload.draft_id || '').trim();
    if (!draftId) return Promise.reject(new Error('缺少排版草稿 ID'));
    return requireApi().json(`/api/layout/drafts/${encodeURIComponent(draftId)}/publish`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        title: payload.title || '排版导出',
        prompt: payload.prompt || payload.title || '排版导出',
        node_id: payload.nodeId || payload.node_id || '',
        data_url: payload.dataUrl || payload.data_url || ''
      })
    });
  }

  function getPoseAssetsStatus() {
    return requireApi().json('/api/pose/assets/status');
  }

  function saveWorkflowFileToPath(payload = {}) {
    return requireApi().json('/api/desktop/workflow/save', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
  }

  function googlePool(action = 'status', body) {
    if (!['status', 'config', 'oauth-start', 'oauth-finish', 'accounts-import', 'account-refresh', 'account-update', 'account-delete'].includes(action)) {
      throw new Error('未知 Google 账号池操作');
    }
    return requireApi().json('/api/google-pool/' + action, action === 'status' ? {} : {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {})
    });
  }

  function googleWeb(action = 'status', body) {
    if (!['status', 'config', 'accounts-import', 'account-check', 'account-update', 'account-delete', 'account-expand', 'browser-profiles', 'browser-import', 'browser-open'].includes(action)) {
      throw new Error('未知 Web 账号池操作');
    }
    return requireApi().json('/api/google-web/' + action, action === 'status' ? {} : {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body || {})
    });
  }

  function taskArtifacts(raw) {
    if (Array.isArray(raw.artifacts)) return raw.artifacts;
    if (Array.isArray(raw.tasks)) return raw.tasks.flatMap(taskArtifacts);
    const video = raw.video_paths || (raw.video_path ? [raw.video_path] : []);
    const images = raw.image_paths || (raw.image_path ? [raw.image_path] : []);
    const files = raw.result_files || raw.output_files || (raw.result_file ? [raw.result_file] : []);
    return [...video.map(url => ({kind: 'video', url})), ...images.map(url => ({kind: 'image', url})),
      ...files.map(name => ({kind: 'file', name}))];
  }
  const taskClients = {};
  const taskClient = domain => taskClients[domain] ||= window.DesktopTasks.createClient({
    domain, submit: domain === 'batch' ? submitBatchConfig : submitTaskConfig,
    progress: domain === 'batch' ? getBatch : getStatus,
    cancel: domain === 'batch' ? id => controlBatch(id, 'cancel') : cancelTask, artifacts: taskArtifacts,
  });
  const tasks = Object.freeze(Object.fromEntries(['generation', 'batch'].map(domain => [domain, Object.freeze({
    submit: (...args) => taskClient(domain).submit(...args), progress: (...args) => taskClient(domain).progress(...args),
    cancel: (...args) => taskClient(domain).cancel(...args), result: (...args) => taskClient(domain).result(...args),
  })])));
  const originalReceipt = command => (...args) => command(...args).then(receipt => receipt.raw);

  let loraLibrary;
  window.DesktopApi = {
    get lora() { return loraLibrary ||= window.DesktopLoRAData.create({ getClient: requireApi }); },
    tasks,
    googlePool,
    googleWeb,
    submitTaskConfig: originalReceipt(tasks.generation.submit),
    submitBatchConfig: originalReceipt(tasks.batch.submit),
    submitCurrentTask,
    getStatus: originalReceipt(tasks.generation.progress),
    getRuntimeRecentTasks,
    getGenerationEvents,
    listAgentRuns,
    createAgentRun,
    getAgentRun,
    deleteAgentRun,
    controlAgentRun,
    submitAgentAction,
    getUpscaleModels,
    getUpscaleComponentStatus,
    installUpscaleComponent,
    removeUpscaleComponent,
    getBatch,
    controlBatch,
    cancelTask: originalReceipt(tasks.generation.cancel),
    retryTask,
    getHistory,
    getAssets,
    getAssetDetail,
    updateAssetMeta,
    deleteAsset,
    deleteAssets,
    getAssetHealth,
    listVideoAssets,
    deleteVideoAssets,
    revealVideoAsset,
    listAudioAssets,
    deleteAudioAssets,
    getAudioAssetBlob,
    getAudioPeaks,
    getUnarchivedAudio,
    archiveExistingAudio,
    uploadVideo,
    listEditableFiles,
    sendEditableFile,
    deleteEditableFile,
    getSystemDiagnostics,
    getAppUpdateStatus,
    getSystemSettings,
    saveSystemSettings,
    startPinterestAuth,
    completePinterestAuth,
    cancelPinterestAuth,
    verifyPinterestAuth,
    logoutPinterestAuth,
    getPinterestLibrary,
    downloadPinterestPin,
    savePinterestPrompt,
    downloadPinterestBoard,
    getPinterestDownloadStatus,
    getPinterestSyncStatus,
    getComfyWorkflows,
    testComfyConnection,
    saveComfyWorkflowConfig,
    getGptConfig,
    getGptModels,
    saveGptConfig,
    getChatgptPoolStatus,
    getChatgptPoolAccounts,
    startChatgptPoolOAuth,
    finishChatgptPoolOAuth,
    openChatgptPoolOAuthClean,
    importChatgptPoolAccounts,
    importLocalChatgptPoolAuth,
    refreshChatgptPoolAccounts,
    updateChatgptPoolAccount,
    startChatgptPoolAccountVerification,
    completeChatgptPoolAccountVerification,
    deleteChatgptPoolAccounts,
    getManagedCodexOAuthStatus,
    startManagedCodexOAuth,
    finishManagedCodexOAuth,
    refreshManagedCodexOAuth,
    importManagedCodexOAuth,
    updateManagedCodexOAuthAccount,
    selectManagedCodexOAuthAccount,
    deleteManagedCodexOAuthAccount,
    logoutManagedCodexOAuth,
    getPromptConfig,
    getPromptModels,
    savePromptConfig,
    polishPromptText,
    rewritePromptPE,
    promptChat,
    promptAssistantChat,
    promptAssistantChatStream,
    safeRewritePrompt,
    analyzePromptImage,
    analyzePromptVideo,
    generatePromptVersions,
    compileVideoPrompt,
    getStylePresets,
    saveStylePreset,
    extractStylePreset,
    savePromptVersion,
    getPromptBlocks,
    savePromptBlock,
    deletePromptBlock,
    markPromptBlockUsed,
    extractPromptBlocks,
    getPromptTemplates,
    savePromptTemplate,
    deletePromptTemplate,
    getPromptColorSchemes,
    savePromptColorScheme,
    deletePromptColorScheme,
    setPromptColorSchemeFavorite,
    migrateLegacyPromptColorSchemes,
    getPromptSources,
    getPromptSourceItems,
    syncPromptSource,
    stopPromptSourceSync,
    getPromptSourceRun,
    getMioArchiveLibrary,
    checkMioArchiveUpdates,
    startMioArchiveSync,
    stopMioArchiveSync,
    getMioArchiveSyncRun,
    cleanupAssetHealth,
    undoAssetDelete,
    listAssetSets,
    saveAssetSet,
    deleteAssetSet,
    exportTelegram,
    exportTelegramImageData,
    getImagePath,
    addCacheBuster,
    saveLayoutDraft,
    loadLayoutDraft,
    listLayoutDrafts,
    listLayoutFonts,
    uploadLayoutAsset,
    publishLayoutDraft,
    getPoseAssetsStatus,
    saveWorkflowFileToPath,
    imageUrlToDataUri,
    importImageUrl
  };
})();
