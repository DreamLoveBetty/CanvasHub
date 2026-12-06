// Independent EasyColab MiniMax-H3 canvas nodes. Prompt and media come from canvas connections only.
(function () {
  const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  }[c]));
  const terminal = s => ['succeeded', 'succeeded_no_telegram', 'failed', 'telegram_failed', 'canceled'].includes(s);

  const FALLBACK_FRAME_PRESETS = [
    { value: 56, label: '56 帧 · ~2.3 秒' },
    { value: 73, label: '73 帧 · ~3.0 秒' },
    { value: 90, label: '90 帧 · ~3.8 秒 (4s)' },
    { value: 124, label: '124 帧 · ~5.2 秒 (5s)' },
    { value: 192, label: '192 帧 · ~8.0 秒 (8s)' },
    { value: 243, label: '243 帧 · ~10.1 秒 (10s)' },
    { value: 294, label: '294 帧 · ~12.3 秒 (12s)' },
    { value: 362, label: '362 帧 · ~15.1 秒 (15s)' }
  ];

  const FALLBACK_VIDEO_SIZES = [
    { value: '1056x608', label: '1056×608 · 16:9 H3 黄金画幅', width: 1056, height: 608 },
    { value: '832x480', label: '832×480 · 16:9 横屏标准', width: 832, height: 480 },
    { value: '1280x720', label: '1280×720 · 16:9 720P 高清', width: 1280, height: 720 },
    { value: '1344x768', label: '1344×768 · 16:9 电影宽屏', width: 1344, height: 768 },
    { value: '480x832', label: '480×832 · 9:16 竖屏标准', width: 480, height: 832 },
    { value: '608x1056', label: '608×1056 · 9:16 H3 竖屏', width: 608, height: 1056 },
    { value: '720x1280', label: '720×1280 · 9:16 720P 竖屏', width: 720, height: 1280 },
    { value: '640x640', label: '640×640 · 1:1 方形', width: 640, height: 640 }
  ];

  const FALLBACK_IMAGE_SIZES = [
    { value: '2048x2048', label: '2048×2048 · 1:1 4MP 超清推荐', width: 2048, height: 2048 },
    { value: '2176x3840', label: '2176×3840 · 9:16 8MP 竖版超清 (推荐高速)', width: 2176, height: 3840 },
    { value: '3840x2176', label: '3840×2176 · 16:9 8MP 横版超清 (推荐高速)', width: 3840, height: 2176 },
    { value: '2496x3328', label: '2496×3328 · 3:4 8MP 人像超清 (推荐高速)', width: 2496, height: 3328 },
    { value: '3328x2496', label: '3328×2496 · 4:3 8MP 商业超清 (推荐高速)', width: 3328, height: 2496 },
    { value: '2880x2880', label: '2880×2880 · 1:1 8MP 方形超清 (推荐高速)', width: 2880, height: 2880 },
    { value: '1536x2720', label: '1536×2720 · 9:16 4MP 竖版快速', width: 1536, height: 2720 },
    { value: '2720x1536', label: '2720×1536 · 16:9 4MP 横版快速', width: 2720, height: 1536 },
    { value: '4096x4096', label: '4096×4096 · 1:1 16MP 原生 4K (耗时较长)', width: 4096, height: 4096 },
    { value: '5472x3072', label: '5472×3072 · 16:9 16MP 电影 4K (耗时较长)', width: 5472, height: 3072 },
    { value: '3072x5472', label: '3072×5472 · 9:16 16MP 竖版 4K (耗时较长)', width: 3072, height: 5472 },
    { value: '4736x3552', label: '4736×3552 · 4:3 16MP 商业 4K (耗时较长)', width: 4736, height: 3552 },
    { value: '3552x4736', label: '3552×4736 · 3:4 16MP 人像 4K (耗时较长)', width: 3552, height: 4736 },
    { value: '1344x768', label: '1344×768 · 16:9 快速预览', width: 1344, height: 768 },
    { value: '1024x1024', label: '1024×1024 · 1:1 快速预览', width: 1024, height: 1024 }
  ];

  const FALLBACK_MODELS = {
    video: [
      {
        id: 'minimax_h3_10eros_max',
        kind: 'video',
        label: '10Eros-Max (H3 无限制 · 8 步)',
        short_label: '10Eros-Max',
        summary: '8 步极速无限制音视频，支持 1~9 张参考图 (<Picture 1..9>)、参考视频 (<Video 1>) 与声纹克隆 (<Audio 1>)',
        default_mode: 'multiref',
        modes: [
          { id: 'multiref', label: '多图 / 视频 / 声纹参考', max_images: 9, max_audios: 1, max_videos: 1, requires_media: true },
          { id: 'fl2va', label: '首尾帧生视频', max_images: 2, max_audios: 0, max_videos: 0, requires_media: true },
          { id: 't2va', label: '文生音视频', max_images: 0, max_audios: 0, max_videos: 0, requires_media: false }
        ],
        defaults: { width: 1056, height: 608, num_frames: 124, num_inference_steps: 8, fps: 24, ref_image_size: 'match', keep_ref_video_audio: false, seed: -1, batch_count: 1 },
        steps_range: { min: 4, max: 20, step: 1, fixed: false },
        supports_audio_ref: true,
        supports_video_ref: true,
        supports_ref_image_size: true,
        supports_corrector: false,
        supports_tara: false,
        supports_negative: true,
        supports_soundscape: true,
        size_presets: FALLBACK_VIDEO_SIZES,
        frame_presets: FALLBACK_FRAME_PRESETS
      },
      {
        id: 'minimax_h3_ref2va_tara',
        kind: 'video',
        label: 'Ref2VA · TARA (动作迁移 · 8 步)',
        short_label: 'Ref2VA · TARA',
        summary: 'Ref2VA 主干 + TARA 时序对齐 (BFSNodes) + Motion LoRA · 连接参考动作视频 (<Video 1>) 与目标角色图 (<Picture 1>) 实现换人不丢动作',
        default_mode: 'motion_transfer',
        modes: [
          { id: 'motion_transfer', label: '视频动作复刻 (TARA)', max_images: 9, max_audios: 1, max_videos: 1, requires_media: true },
          { id: 'multiref', label: '多图 / 视频 / 声纹参考', max_images: 9, max_audios: 1, max_videos: 1, requires_media: true }
        ],
        defaults: {
          width: 1056, height: 608, num_frames: 124, num_inference_steps: 8, fps: 24, ref_image_size: 'match',
          tara_enabled: true, tara_lora_strength: 1.0, tara_strength: 2.0,
          tara_window_seconds: 0.20, tara_falloff_seconds: 0.25, tara_max_penalty: 6.0,
          keep_ref_video_audio: true, seed: -1, batch_count: 1
        },
        steps_range: { min: 4, max: 20, step: 1, fixed: false },
        supports_audio_ref: true,
        supports_video_ref: true,
        supports_ref_image_size: true,
        supports_corrector: false,
        supports_tara: true,
        supports_negative: true,
        supports_soundscape: true,
        size_presets: FALLBACK_VIDEO_SIZES,
        frame_presets: FALLBACK_FRAME_PRESETS
      },
      {
        id: 'minimax_h3_sulphur3',
        kind: 'video',
        label: 'Sulphur-3 (H3 无限制 · 修正器)',
        short_label: 'Sulphur-3',
        default_mode: 't2va',
        modes: [
          { id: 't2va', label: '文生有声视频', max_images: 0, max_audios: 0, max_videos: 0, requires_media: false },
          { id: 'fl2va', label: '首尾帧生视频', max_images: 2, max_audios: 0, max_videos: 0, requires_media: true }
        ],
        defaults: {
          width: 1056, height: 608, num_frames: 124, num_inference_steps: 20, fps: 24,
          corrector_enabled: true, corrector_strength: 1.0, corrector_budget_fraction: 0.5,
          corrector_start_step: 0, corrector_end_step: -1, seed: -1, batch_count: 1
        },
        steps_range: { min: 8, max: 40, step: 1, fixed: false },
        supports_audio_ref: false,
        supports_video_ref: false,
        supports_ref_image_size: false,
        supports_corrector: true,
        supports_tara: false,
        supports_negative: true,
        supports_soundscape: true,
        size_presets: FALLBACK_VIDEO_SIZES,
        frame_presets: FALLBACK_FRAME_PRESETS
      },
      {
        id: 'minimax_h3_sulphur3_pih3',
        kind: 'video',
        label: 'Sulphur-3 · pi-H3 1.5 (无限制 · 4 步极速)',
        short_label: 'Sulphur-3 · pi-H3',
        summary: 'Sulphur-3 满血 BF16 无限制主干 + pi-H3 1.5 纯蒸馏 4 步 LoRA (503MB) + 原生视频 VAE + Spark-H3 稀疏加速 · 极速高清出片，支持文生与首尾帧',
        default_mode: 't2va',
        modes: [
          { id: 't2va', label: '文生有声视频', max_images: 0, max_audios: 0, max_videos: 0, requires_media: false },
          { id: 'fl2va', label: '首尾帧生视频', max_images: 2, max_audios: 0, max_videos: 0, requires_media: true }
        ],
        defaults: {
          width: 1344, height: 768, num_frames: 124, num_inference_steps: 4, fps: 24,
          seed: -1, batch_count: 1
        },
        steps_range: { min: 4, max: 4, step: 1, fixed: true },
        supports_audio_ref: false,
        supports_video_ref: false,
        supports_ref_image_size: false,
        supports_corrector: false,
        supports_tara: false,
        supports_negative: false,
        supports_soundscape: true,
        size_presets: FALLBACK_VIDEO_SIZES,
        frame_presets: FALLBACK_FRAME_PRESETS
      },
      {
        id: 'minimax_h3_triprism',
        kind: 'video',
        label: 'TriPRISM (H3 三融合 · BF16 · 8 步)',
        short_label: 'TriPRISM',
        summary: 'Sulphur-3 + 10Eros-Max + SingularityV2 三融合 BF16 (37.5GB) + DMAD/PDMD/Realism · 8 步无限制音视频，支持多图参考 (<Picture 1..9>)、参考视频 (<Video 1>) 与声纹克隆 (<Audio 1>)',
        default_mode: 't2va',
        modes: [
          { id: 't2va', label: '文生音视频', max_images: 0, max_audios: 0, max_videos: 0, requires_media: false },
          { id: 'multiref', label: '多图 / 视频 / 声纹参考', max_images: 9, max_audios: 1, max_videos: 1, requires_media: true },
          { id: 'fl2va', label: '首尾帧生视频', max_images: 2, max_audios: 0, max_videos: 0, requires_media: true }
        ],
        defaults: { width: 1056, height: 608, num_frames: 124, num_inference_steps: 8, fps: 24, ref_image_size: 'match', keep_ref_video_audio: false, seed: -1, batch_count: 1 },
        steps_range: { min: 4, max: 20, step: 1, fixed: false },
        supports_audio_ref: true,
        supports_video_ref: true,
        supports_ref_image_size: true,
        supports_corrector: false,
        supports_tara: false,
        supports_negative: true,
        supports_soundscape: true,
        size_presets: FALLBACK_VIDEO_SIZES,
        frame_presets: FALLBACK_FRAME_PRESETS
      },
      {
        id: 'minimax_h3',
        kind: 'video',
        label: 'MiniMax-H3 (33B BF16 原生)',
        short_label: 'MiniMax-H3',
        default_mode: 't2va',
        modes: [
          { id: 't2va', label: '文生音视频', max_images: 0, max_audios: 0, max_videos: 0, requires_media: false },
          { id: 'fl2va', label: '首尾帧生视频', max_images: 2, max_audios: 0, max_videos: 0, requires_media: true }
        ],
        defaults: { width: 832, height: 480, num_frames: 124, num_inference_steps: 35, fps: 24, seed: -1, batch_count: 1 },
        steps_range: { min: 10, max: 60, step: 1, fixed: false },
        supports_audio_ref: false,
        supports_video_ref: false,
        supports_ref_image_size: false,
        supports_corrector: false,
        supports_tara: false,
        supports_negative: true,
        supports_soundscape: true,
        size_presets: FALLBACK_VIDEO_SIZES,
        frame_presets: FALLBACK_FRAME_PRESETS
      }
    ],
    image: [
      {
        id: 'minimax_h3_image',
        kind: 'image',
        label: 'MiniMax-H3-Image (Pruned BF16 · 无限制 4K)',
        short_label: 'H3-Image 4K',
        default_mode: 't2i',
        modes: [
          { id: 't2i', label: '6 步原生 4K 文生图', max_images: 0, max_audios: 0, max_videos: 0, requires_media: false },
          { id: 'i2i_edit', label: '多参考图指令修图', max_images: 9, max_audios: 0, max_videos: 0, requires_media: true }
        ],
        defaults: { width: 2048, height: 2048, num_inference_steps: 6, seed: -1, batch_count: 1, lora_enabled: true, lora_strength: 0.8 },
        steps_range: { min: 6, max: 6, step: 1, fixed: true },
        supports_audio_ref: false,
        supports_video_ref: false,
        supports_ref_image_size: false,
        supports_corrector: false,
        supports_tara: false,
        supports_lora: true,
        supports_negative: false,
        supports_soundscape: false,
        size_presets: FALLBACK_IMAGE_SIZES,
        frame_presets: []
      }
    ]
  };

  function create({
    model: M,
    api,
    progressView,
    getCanvas,
    getNodeState,
    getNodeElement,
    getImageReferences,
    getTextNodes,
    getNegativeTextNodes,
    materializeText,
    audioAssets,
    addNode,
    connectNodes,
    setImageFromResult,
    refreshVideoNode,
    applyNodeLayout,
    updateLinkPath,
    saveState,
    reportStatus
  }) {
    const sessions = new Map();
    let catalog = null;
    let catalogPromise = null;
    let catalogReqId = 0;
    let catalogError = '';
    let wakePollTimer = null;
    let prevWaking = false;
    let prevModelWorking = false;
    let activeModelOp = null;
    let modelPollUntil = 0;
    let settingsListenerBound = false;

    function looksLikeError(text) {
      return /(失败|出错|错误|异常|超时|不足|error|failed|exception|denied|rejected)/i.test(String(text || ''));
    }

    function modelDisplayLabel(id) {
      if (!id) return '';
      const found = allChoices().find(item => item.id === id);
      return String(found?.short_label || found?.label || id);
    }

    function resolveModelOutcome(op, data) {
      const gpu = data?.gpu || {};
      const loadedIds = Array.isArray(data?.loaded_model_ids) ? data.loaded_model_ids : [];
      const modelId = String(op?.modelId || gpu.active_model_id || '');
      const label = op?.label || modelDisplayLabel(modelId) || '云端模型';
      const ms = (modelId && data?.model_states?.[modelId]) || null;
      const rawMsg = String(gpu.task_message || '').trim();

      if (op?.type === 'load' || (!op?.type && modelId && loadedIds.includes(modelId))) {
        if (modelId && loadedIds.includes(modelId)) {
          const vramNote = gpu.vram_total_gb ? `（剩余显存 ${Number(gpu.vram_free_gb || 0).toFixed(1)} GB）` : '';
          return { tone: 'success', text: `${label} 已加载到显存${vramNote}`, modelId };
        }
        const detail = rawMsg && !/^(就绪|加载中|正在)/i.test(rawMsg) ? rawMsg : '';
        return { tone: 'error', text: detail || `${label} 加载显存失败`, modelId };
      }

      const dl = Number(ms?.downloaded_count || 0);
      const total = Number(ms?.total_count || 0);
      const allDl = Boolean(ms?.all_downloaded) || (total > 0 && dl >= total);
      if (allDl && !looksLikeError(rawMsg)) {
        return { tone: 'success', text: `${label} 权重已下载完成，可点击「加载模型」`, modelId };
      }
      const detail = rawMsg && !/^(就绪|下载中|正在)/i.test(rawMsg) ? rawMsg : '';
      return { tone: 'error', text: detail || `${label} 权重下载未完成`, modelId };
    }

    const isColabNodeType = type => (M.isType ? M.isType(type) : M.TYPES.includes(type));
    const choicesForCatalog = cat => {
      const models = cat?.models;
      if (models && typeof models === 'object' && (models.video?.length || models.image?.length)) {
        return [...(models.video || []), ...(models.image || [])];
      }
      return allChoices();
    };
    const catalogBuckets = () => {
      const models = catalog?.models;
      if (models && typeof models === 'object' && (models.video?.length || models.image?.length)) {
        return models;
      }
      return FALLBACK_MODELS;
    };
    const allChoices = () => {
      const buckets = catalogBuckets();
      return [...(buckets.video || []), ...(buckets.image || [])];
    };
    const selected = node => allChoices().find(item => item.id === node.modelId) || allChoices()[0] || null;
    const activeKind = node => {
      const item = selected(node);
      if (item?.kind) return item.kind;
      return M.modelKind ? M.modelKind(node) : (node.type === 'easycolab_h3_video' ? 'video' : 'image');
    };
    const live = s => sessions.get(s.id) === s && getNodeState(s.id) === s.node && getNodeElement(s.id) === s.el;

    function applyModelDefaults(node, item) {
      if (!node || !item) return;
      node.modelId = item.id;
      if (!node.parameters || typeof node.parameters !== 'object' || Array.isArray(node.parameters)) {
        node.parameters = {};
      }
      const defaults = item.defaults || {};
      node.parameters.task_mode = item.default_mode;
      node.parameters.num_inference_steps = defaults.num_inference_steps;
      node.parameters.width = defaults.width;
      node.parameters.height = defaults.height;
      node.parameters.custom_size = false;
      if (defaults.fps !== undefined) node.parameters.fps = defaults.fps;
      else delete node.parameters.fps;
      if (defaults.keep_ref_video_audio !== undefined) {
        node.parameters.keep_ref_video_audio = defaults.keep_ref_video_audio === true;
      } else {
        delete node.parameters.keep_ref_video_audio;
      }
    }

    function preferredLoadedModelId(cat) {
      if (!cat?.connected) return '';
      const validIds = new Set(choicesForCatalog(cat).map(item => item.id));
      const loaded = Array.isArray(cat.loaded_model_ids)
        ? cat.loaded_model_ids.filter(id => validIds.has(id))
        : [];
      if (!loaded.length) return '';
      const activeId = String(cat.gpu?.active_model_id || '');
      if (activeId && loaded.includes(activeId)) return activeId;
      return loaded[0];
    }

    const supportsVideoRef = item => Boolean(
      item && (
        item.supports_video_ref
        || item.modes?.some(m => Number(m?.max_videos || 0) > 0)
        || M.supportsVideoRefModel?.(item.id)
      )
    );
    const preferredVideoMode = item => (
      (item?.modes || []).find(m => m.id === 'motion_transfer')
      || (item?.modes || []).find(m => Number(m?.max_videos || 0) > 0)
      || null
    );

    function maybeAutoFollowLoadedModel(s, cat) {
      if (!s?.node?._autoFollowLoaded) return false;
      delete s.node._autoFollowLoaded;
      if (!cat?.connected) return false;
      if (incoming(s, 'audio').length > 0 || incoming(s, 'video').length > 0) return false;
      const loadedId = preferredLoadedModelId(cat);
      if (!loadedId || loadedId === s.node.modelId) return false;
      const item = choicesForCatalog(cat).find(choice => choice.id === loadedId);
      if (!item) return false;
      applyModelDefaults(s.node, item);
      return true;
    }

    function beforeConnectCreated(fromId, toId) {
      const src = getNodeState?.(fromId);
      const mediaType = src?.type;
      const s = sessions.get(toId);
      const target = s?.node || getNodeState?.(toId);
      if ((mediaType !== 'audio' && mediaType !== 'video') || !target || !isColabNodeType(target.type)) return;
      delete target._autoFollowLoaded;
      const cur = selected(target);
      const isCompatible = mediaType === 'video'
        ? supportsVideoRef(cur)
        : Boolean(cur?.kind === 'video' && cur?.supports_audio_ref);
      if (isCompatible) {
        const curMode = modeFor(target, cur);
        const modeNeedsUpdate = mediaType === 'video'
          ? !(Number(curMode?.max_videos || 0) > 0)
          : Boolean(cur.modes?.some(m => m.id === 'multiref') && target.parameters?.task_mode !== 'multiref');
        if (modeNeedsUpdate) {
          const nextMode = mediaType === 'video'
            ? preferredVideoMode(cur)
            : (cur.modes || []).find(m => m.id === 'multiref');
          if (nextMode) {
            if (!target.parameters || typeof target.parameters !== 'object' || Array.isArray(target.parameters)) {
              target.parameters = {};
            }
            target.parameters.task_mode = nextMode.id;
            if (s) renderCatalog(s);
            saveState?.();
          }
        }
        return;
      }
      const choices = choicesForCatalog(catalog);
      const loadedIds = catalog?.connected && Array.isArray(catalog.loaded_model_ids) ? catalog.loaded_model_ids : [];
      const chosen = mediaType === 'video'
        ? (
          choices.find(c => c.id === 'minimax_h3_ref2va_tara' && loadedIds.includes(c.id))
          || choices.find(c => loadedIds.includes(c.id) && supportsVideoRef(c))
          || choices.find(c => c.id === 'minimax_h3_ref2va_tara')
          || choices.find(c => supportsVideoRef(c))
        )
        : (
          choices.find(c => loadedIds.includes(c.id) && c.kind === 'video' && c.supports_audio_ref)
          || choices.find(c => c.kind === 'video' && c.supports_audio_ref)
          || choices.find(c => c.kind === 'video')
        );
      if (!chosen) return;
      applyModelDefaults(target, chosen);
      const chosenMode = mediaType === 'video'
        ? preferredVideoMode(chosen)
        : (chosen.modes || []).find(m => m.id === 'multiref');
      if (chosenMode) {
        target.parameters.task_mode = chosenMode.id;
      }
      if (s) renderCatalog(s);
      saveState?.();
    }

    function modeFor(node, item) {
      if (!item) return null;
      const saved = String(node.parameters?.task_mode || item.default_mode || '');
      return (item.modes || []).find(m => m.id === saved) || (item.modes || [])[0] || null;
    }

    function sizeValueFor(node, item) {
      if (node.parameters?.custom_size) return 'custom';
      const defaults = item?.defaults || {};
      const width = Number(node.parameters?.width || defaults.width || 1056);
      const height = Number(node.parameters?.height || defaults.height || 608);
      const key = `${width}x${height}`;
      const presets = item?.size_presets || [];
      if (presets.some(p => p.value === key)) return key;
      return node.parameters?.width && node.parameters?.height ? 'custom' : (presets[0]?.value || key);
    }

    function paramValue(node, item, name) {
      const stored = node.parameters?.[name];
      if (stored !== undefined && stored !== '') return stored;
      return item?.defaults?.[name];
    }

    function modelOptions(node) {
      const buckets = catalogBuckets();
      const videos = buckets.video || [];
      const images = buckets.image || [];
      const renderGroup = (label, list) => !list.length ? '' : `<optgroup label="${esc(label)}">${
        list.map(item => `<option value="${esc(item.id)}"${item.id === node.modelId ? ' selected' : ''}>${esc(item.label)}</option>`).join('')
      }</optgroup>`;
      return renderGroup('音视频模型 (Video + Audio)', videos) + renderGroup('4K 图像模型 (Image)', images);
    }

    function fieldsHtml(node) {
      const item = selected(node);
      if (!item) return '';
      const mode = modeFor(node, item);
      const video = item.kind === 'video';
      const blocks = [];

      blocks.push(
        `<label><span>任务模式</span><select class="desk-select" data-easycolab-h3-field="task_mode">${
          (item.modes || []).map(m => `<option value="${esc(m.id)}"${m.id === mode?.id ? ' selected' : ''}>${esc(m.label)}</option>`).join('')
        }</select></label>`
      );

      const currentSize = sizeValueFor(node, item);
      blocks.push(
        `<label><span>分辨率预设</span><select class="desk-select" data-easycolab-h3-field="size">${
          (item.size_presets || []).map(p => `<option value="${esc(p.value)}"${p.value === currentSize ? ' selected' : ''}>${esc(p.label)}</option>`).join('')
        }<option value="custom"${currentSize === 'custom' ? ' selected' : ''}>自定义宽高 (32 倍数)</option></select></label>`
      );

      if (currentSize === 'custom') {
        const w = Number(paramValue(node, item, 'width') || item.defaults.width);
        const h = Number(paramValue(node, item, 'height') || item.defaults.height);
        const maxDim = video ? 1920 : 5472;
        const minDim = video ? 256 : 512;
        blocks.push(
          `<label><span>宽度 (${minDim}~${maxDim})</span><input type="number" min="${minDim}" max="${maxDim}" step="32" data-easycolab-h3-field="width" value="${esc(w)}"></label>`
        );
        blocks.push(
          `<label><span>高度 (${minDim}~${maxDim})</span><input type="number" min="${minDim}" max="${maxDim}" step="32" data-easycolab-h3-field="height" value="${esc(h)}"></label>`
        );
      }

      if (video) {
        const frames = M.snapFrames(paramValue(node, item, 'num_frames'));
        const fps = Number(paramValue(node, item, 'fps') ?? item.defaults.fps ?? 24);
        const stepsCfg = item.steps_range || { min: 4, max: 60, step: 1 };
        const steps = Number(paramValue(node, item, 'num_inference_steps') ?? item.defaults.num_inference_steps);
        blocks.push(
          `<label><span>视频总帧数 (17k+5)</span><select class="desk-select" data-easycolab-h3-field="num_frames">${
            (item.frame_presets || FALLBACK_FRAME_PRESETS).map(p => `<option value="${esc(p.value)}"${Number(p.value) === frames ? ' selected' : ''}>${esc(p.label)}</option>`).join('')
          }</select></label>`
        );
        blocks.push(
          `<label><span>采样步数 (${stepsCfg.min}~${stepsCfg.max})</span><input type="number" min="${stepsCfg.min}" max="${stepsCfg.max}" step="${stepsCfg.step || 1}" data-easycolab-h3-field="num_inference_steps" value="${esc(steps)}"></label>`
        );
        blocks.push(
          `<label><span>帧率 (FPS)</span><input type="number" min="12" max="60" step="1" data-easycolab-h3-field="fps" value="${esc(fps)}"></label>`
        );
      } else {
        blocks.push(
          `<label><span>采样步数</span><span class="desk-easycolab-h3__readonly">6 步 · PDD 蒸馏固定</span></label>`
        );
      }

      if (item.supports_ref_image_size && ['multiref', 'motion_transfer'].includes(mode?.id)) {
        const refSize = String(paramValue(node, item, 'ref_image_size') || 'match');
        blocks.push(
          `<label><span>参考图缩放</span><select class="desk-select" data-easycolab-h3-field="ref_image_size">${
            [
              { value: 'match', label: 'match · 原图适配' },
              { value: 'max', label: 'max · 2048 高精面部' }
            ].map(o => `<option value="${o.value}"${o.value === refSize ? ' selected' : ''}>${o.label}</option>`).join('')
          }</select></label>`
        );
      }

      const seed = Number(paramValue(node, item, 'seed') ?? -1);
      const batch = Number(paramValue(node, item, 'batch_count') ?? 1);
      blocks.push(
        `<label><span>随机种子 (-1 随机)</span><input type="number" min="-1" max="2147483647" step="1" data-easycolab-h3-field="seed" value="${esc(seed)}"></label>`
      );
      blocks.push(
        `<label><span>批量连抽</span><select class="desk-select" data-easycolab-h3-field="batch_count">${
          [1, 2, 3, 4].map(n => `<option value="${n}"${n === batch ? ' selected' : ''}>${n} ${video ? '条' : '张'}</option>`).join('')
        }</select></label>`
      );

      if (item.supports_corrector) {
        const corrEnabled = paramValue(node, item, 'corrector_enabled') !== false;
        const corrStrength = Number(paramValue(node, item, 'corrector_strength') ?? 1.0);
        const corrBudget = Number(paramValue(node, item, 'corrector_budget_fraction') ?? 0.5);
        const corrStart = Number(paramValue(node, item, 'corrector_start_step') ?? 0);
        const corrEnd = Number(paramValue(node, item, 'corrector_end_step') ?? -1);
        blocks.push(
          `<div class="desk-easycolab-h3__corrector">
            <div class="desk-easycolab-h3__corrector-head">
              <label class="desk-easycolab-h3__check"><input type="checkbox" data-easycolab-h3-field="corrector_enabled" ${corrEnabled ? 'checked' : ''}><span>启用 s3_corrector 速度残差修正器</span></label>
            </div>
            ${corrEnabled ? `<div class="desk-easycolab-h3__corrector-grid">
              <label><span>修正强度 (0~1.5)</span><input type="number" min="0" max="1.5" step="0.05" data-easycolab-h3-field="corrector_strength" value="${esc(corrStrength)}"></label>
              <label><span>预算比例 (0~1)</span><input type="number" min="0" max="1" step="0.05" data-easycolab-h3-field="corrector_budget_fraction" value="${esc(corrBudget)}"></label>
              <label><span>起始步数</span><input type="number" min="0" max="40" step="1" data-easycolab-h3-field="corrector_start_step" value="${esc(corrStart)}"></label>
              <label><span>结束步 (-1 全程)</span><input type="number" min="-1" max="40" step="1" data-easycolab-h3-field="corrector_end_step" value="${esc(corrEnd)}"></label>
            </div>` : ''}
          </div>`
        );
      }

      if (item.supports_lora) {
        const loraEnabled = paramValue(node, item, 'lora_enabled') !== false;
        const loraStrength = Number(paramValue(node, item, 'lora_strength') ?? 0.8);
        blocks.push(
          `<div class="desk-easycolab-h3__corrector">
            <div class="desk-easycolab-h3__corrector-head">
              <label class="desk-easycolab-h3__check"><input type="checkbox" data-easycolab-h3-field="lora_enabled" ${loraEnabled ? 'checked' : ''}><span>启用 KOOK 尘星写实 LoRA（默认）</span></label>
            </div>
            ${loraEnabled ? `<div class="desk-easycolab-h3__corrector-grid">
              <label><span>LoRA 强度 (0~1.5)</span><input type="number" min="0" max="1.5" step="0.05" data-easycolab-h3-field="lora_strength" value="${esc(loraStrength)}"></label>
            </div>` : ''}
          </div>`
        );
      }

      if (item.supports_tara) {
        const taraEnabled = paramValue(node, item, 'tara_enabled') !== false;
        const taraLora = Number(paramValue(node, item, 'tara_lora_strength') ?? 1.0);
        const taraStrength = Number(paramValue(node, item, 'tara_strength') ?? 2.0);
        const taraWin = Number(paramValue(node, item, 'tara_window_seconds') ?? 0.20);
        const taraFalloff = Number(paramValue(node, item, 'tara_falloff_seconds') ?? 0.25);
        const taraPenalty = Number(paramValue(node, item, 'tara_max_penalty') ?? 6.0);
        blocks.push(
          `<div class="desk-easycolab-h3__corrector">
            <div class="desk-easycolab-h3__corrector-head">
              <label class="desk-easycolab-h3__check"><input type="checkbox" data-easycolab-h3-field="tara_enabled" ${taraEnabled ? 'checked' : ''}><span>启用 TARA 时序动作对齐 (BFSNodes)</span></label>
            </div>
            ${taraEnabled ? `<div class="desk-easycolab-h3__corrector-grid">
              <label><span>Motion LoRA (0~2)</span><input type="number" min="0" max="2" step="0.05" data-easycolab-h3-field="tara_lora_strength" value="${esc(taraLora)}"></label>
              <label><span>时序强度 (0~6)</span><input type="number" min="0" max="6" step="0.1" data-easycolab-h3-field="tara_strength" value="${esc(taraStrength)}"></label>
              <label><span>时间窗/秒</span><input type="number" min="0.05" max="2" step="0.05" data-easycolab-h3-field="tara_window_seconds" value="${esc(taraWin)}"></label>
              <label><span>衰减窗/秒</span><input type="number" min="0.05" max="2" step="0.05" data-easycolab-h3-field="tara_falloff_seconds" value="${esc(taraFalloff)}"></label>
              <label><span>惩罚上限 (0~20)</span><input type="number" min="0" max="20" step="0.5" data-easycolab-h3-field="tara_max_penalty" value="${esc(taraPenalty)}"></label>
            </div>` : ''}
          </div>`
        );
      }

      if (video && Number(mode?.max_videos || 0) > 0) {
        const keepRefAudio = paramValue(node, item, 'keep_ref_video_audio') === true;
        blocks.push(
          `<div class="desk-easycolab-h3__corrector">
            <div class="desk-easycolab-h3__corrector-head">
              <label class="desk-easycolab-h3__check"><input type="checkbox" data-easycolab-h3-field="keep_ref_video_audio" ${keepRefAudio ? 'checked' : ''}><span>保留参考视频原声 (&lt;Video 1&gt;)</span></label>
            </div>
            <small class="desk-easycolab-h3__audio-hint">开启后自动提取 &lt;Video 1&gt; 原声音轨，并在生成完成后无损画面合入输出视频；若 &lt;Video 1&gt; 无音轨则自动保留云端原音频。</small>
          </div>`
        );
      }

      if (item.supports_soundscape) {
        const soundscape = String(node.parameters?.soundscape_prompt || '');
        const music = String(node.parameters?.music_prompt || '');
        blocks.push(
          `<label class="desk-easycolab-h3__wide"><span>环境音效与台词对白（可选）</span><input type="text" maxlength="2000" placeholder="例如：海浪拍岸声、脚步声、角色用中文轻声说台词" data-easycolab-h3-field="soundscape_prompt" value="${esc(soundscape)}"></label>`
        );
        blocks.push(
          `<label class="desk-easycolab-h3__wide"><span>背景音乐风格（可选）</span><input type="text" maxlength="2000" placeholder="例如：温暖大提琴与柔和钢琴铺底" data-easycolab-h3-field="music_prompt" value="${esc(music)}"></label>`
        );
      }

      if (item.supports_negative) {
        const negative = String(node.parameters?.negative_prompt || '');
        blocks.push(
          `<label class="desk-easycolab-h3__wide"><span>反向提示词 Negative（可选，自动合并已连接的负面文本节点）</span><input type="text" maxlength="4000" placeholder="例如：模糊、畸变、水印、多余肢体、画面闪烁" data-easycolab-h3-field="negative_prompt" value="${esc(negative)}"></label>`
        );
      }

      return blocks.join('');
    }

    function nodeHtml(node) {
      M.normalize(node);
      const item = selected(node);
      const video = activeKind(node) === 'video';
      const title = video ? 'Colab · 视频生成' : 'Colab · 图像生成';
      const sub = item?.short_label ? `Google Colab · ${item.short_label}` : 'Google Colab · 云端模型';
      return `<section class="desk-node desk-node--easycolab-h3 desk-node--${esc(node.type)} desk-glass" data-node-id="${esc(node.id)}" aria-label="${title}节点">
        <header class="desk-easycolab-h3__header" data-node-drag-handle>
          <span class="desk-easycolab-h3__icon" data-easycolab-h3-icon>${video ? M.ICON_VIDEO : M.ICON_IMAGE}</span>
          <div><strong data-easycolab-h3-title>${title}</strong><small data-easycolab-h3-subtitle>${esc(sub)}</small></div>
          <span class="desk-status-pill" data-easycolab-h3-status>检测中</span>
          <button class="desk-node-delete" data-node-delete aria-label="删除${title}节点" title="删除${title}节点"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7h16"></path><path d="M9 7V4h6v3"></path><path d="m7 7 1 13h8l1-13"></path><path d="M10 11v5M14 11v5"></path></svg></button>
        </header>
        <button class="desk-port desk-port--in" data-port="in" data-node-id="${esc(node.id)}" aria-label="连接提示词与参考素材"></button>
        <button class="desk-port desk-port--out" data-port="out" data-node-id="${esc(node.id)}" aria-label="连接生成结果"></button>
        <div class="desk-easycolab-h3__body" data-node-drag-ignore>
          <label class="desk-easycolab-h3__model"><span>云端模型</span><select class="desk-select" data-easycolab-h3-model>${modelOptions(node)}</select></label>
          <div class="desk-easycolab-h3__slots" data-easycolab-h3-slots></div>
          <div class="desk-easycolab-h3__fields" data-easycolab-h3-fields>${fieldsHtml(node)}</div>
          <div class="desk-easycolab-h3__inputs" data-easycolab-h3-source-hint>连接文本节点作为主提示词，连接图片、视频或音频节点作为参考</div>
          <footer class="desk-easycolab-h3__footer">
            <div>
              <small data-easycolab-h3-runtime>等待检查 Colab 状态</small>
              <div class="desk-easycolab-h3__toggles">
                <label class="desk-easycolab-h3__telegram"><input type="checkbox" data-easycolab-h3-telegram ${node.telegramEnabled ? 'checked' : ''}>发送到 Telegram</label>
                <label class="desk-easycolab-h3__telegram"><input type="checkbox" data-easycolab-h3-autosleep ${node.parameters?.auto_sleep ? 'checked' : ''}>完成后休眠省 CU</label>
              </div>
            </div>
            <div class="desk-easycolab-h3__actions">
              <button type="button" class="desk-button" data-easycolab-h3-wake hidden>唤醒 GPU</button>
              <button type="button" class="desk-button desk-button--danger" data-easycolab-h3-stop hidden>释放</button>
              <button type="button" class="desk-button" data-easycolab-h3-download hidden>下载权重</button>
              <button type="button" class="desk-button" data-easycolab-h3-load hidden>加载模型</button>
              <button type="button" class="desk-generation-action desk-easycolab-h3__run" data-easycolab-h3-run title="开始生成" aria-label="开始生成"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="m13.5 2-9 12h6l-1 8 10-13h-7z"></path></svg><span class="desk-generation-action__label">开始生成</span></button>
              <button type="button" class="desk-button" data-easycolab-h3-resend hidden>补发</button>
            </div>
          </footer>
        </div>
        <div class="desk-progress-float desk-easycolab-h3__progress" data-easycolab-h3-progress hidden role="status">
          <div class="desk-progress-float__panel">
            <div class="desk-progress-float__bar"><span data-easycolab-h3-bar></span><strong class="desk-progress-float__percent" data-easycolab-h3-percent>处理中</strong></div>
            <span data-easycolab-h3-stage>Colab 任务进行中</span>
          </div>
        </div>
      </section>`;
    }

    function incoming(s, type) {
      return (getCanvas().edges || [])
        .filter(edge => edge.to === s.id)
        .map(edge => getNodeState(edge.from))
        .filter(node => node?.type === type);
    }

    function modelLoaded(item) {
      if (!item || !catalog?.connected) return false;
      return Array.isArray(catalog.loaded_model_ids) && catalog.loaded_model_ids.includes(item.id);
    }

    function modelStateFor(item) {
      if (!item || !catalog?.connected) return null;
      return catalog?.model_states?.[item.id] || null;
    }

    function renderSlots(s, item, mode) {
      const container = s.el.querySelector('[data-easycolab-h3-slots]');
      if (!container) return;
      const texts = getTextNodes(s.id);
      const negTexts = typeof getNegativeTextNodes === 'function' ? getNegativeTextNodes(s.id) : [];
      const refs = getImageReferences(s.id);
      const audios = incoming(s, 'audio');
      const videos = incoming(s, 'video');
      const readyVideo = videos.find(v => String(v?.mediaUrl || v?.videoUrl || '').trim()) || null;
      const chips = [];

      chips.push(`<span class="desk-easycolab-h3__slot${texts.length ? ' is-ready' : ' is-missing'}"><b>主提示词</b><em>${texts.length ? `已连 ${texts.length} 个文本` : '请连文本节点'}</em></span>`);

      if (mode?.id === 'motion_transfer') {
        const vidText = readyVideo
          ? esc(String(readyVideo.mediaName || '参考视频').slice(0, 20))
          : (videos.length ? '视频未导入内容' : '必需 · 连视频节点');
        chips.push(`<span class="desk-easycolab-h3__slot${readyVideo ? ' is-ready' : ' is-missing'}"><b>参考视频 &lt;Video 1&gt;</b><em>${vidText}</em></span>`);
        const count = refs.length;
        const cap = mode.max_images || 9;
        const picSummary = count
          ? refs.slice(0, 3).map((_, idx) => `&lt;Picture ${idx + 1}&gt;`).join(' ') + (count > 3 ? ` …共 ${count} 张` : '')
          : '必需 · 连 1~9 张图';
        chips.push(`<span class="desk-easycolab-h3__slot${count ? ' is-ready' : ' is-missing'}"><b>角色参考图 (${count}/${cap})</b><em>${picSummary}</em></span>`);
        const audioName = audios[0]?.mediaName ? esc(String(audios[0].mediaName).slice(0, 20)) : '可选 · 连音频节点';
        chips.push(`<span class="desk-easycolab-h3__slot${audios.length ? ' is-ready' : ''}"><b>声纹 &lt;Audio 1&gt;</b><em>${audioName}</em></span>`);
      } else if (mode?.id === 'multiref') {
        const count = refs.length;
        const cap = mode.max_images || 9;
        const picSummary = count
          ? refs.slice(0, 3).map((_, idx) => `&lt;Picture ${idx + 1}&gt;`).join(' ') + (count > 3 ? ` …共 ${count} 张` : '')
          : '可连 1~9 张图';
        chips.push(`<span class="desk-easycolab-h3__slot${count ? ' is-ready' : ''}"><b>多图参考 (${count}/${cap})</b><em>${picSummary}</em></span>`);
        if (Number(mode?.max_videos || 0) > 0 || supportsVideoRef(item)) {
          const vidText = readyVideo
            ? esc(String(readyVideo.mediaName || '参考视频').slice(0, 20))
            : (videos.length ? '视频未导入内容' : '可选 · 连视频节点');
          chips.push(`<span class="desk-easycolab-h3__slot${readyVideo ? ' is-ready' : ''}"><b>参考视频 &lt;Video 1&gt;</b><em>${vidText}</em></span>`);
        }
        const audioName = audios[0]?.mediaName ? esc(String(audios[0].mediaName).slice(0, 20)) : '可选 · 连音频节点';
        chips.push(`<span class="desk-easycolab-h3__slot${audios.length ? ' is-ready' : ''}"><b>声纹 &lt;Audio 1&gt;</b><em>${audioName}</em></span>`);
      } else if (mode?.id === 'fl2va') {
        const firstLabel = refs[0] ? esc(String(refs[0].name || '图片 1').slice(0, 18)) : '必需 · 连图片 1';
        const lastLabel = refs[1] ? esc(String(refs[1].name || '图片 2').slice(0, 18)) : '可选 · 连图片 2';
        chips.push(`<span class="desk-easycolab-h3__slot${refs[0] ? ' is-ready' : ' is-missing'}"><b>首帧</b><em>${firstLabel}</em></span>`);
        chips.push(`<span class="desk-easycolab-h3__slot${refs[1] ? ' is-ready' : ''}"><b>尾帧</b><em>${lastLabel}</em></span>`);
      } else if (mode?.id === 'i2i_edit') {
        const p1 = refs[0] ? esc(String(refs[0].name || '图片 1').slice(0, 18)) : '必需 · 连图片 1';
        const p2 = refs[1] ? esc(String(refs[1].name || '图片 2').slice(0, 18)) : '可选 · 连图片 2';
        chips.push(`<span class="desk-easycolab-h3__slot${refs[0] ? ' is-ready' : ' is-missing'}"><b>&lt;Picture 1&gt;</b><em>${p1}</em></span>`);
        chips.push(`<span class="desk-easycolab-h3__slot${refs[1] ? ' is-ready' : ''}"><b>&lt;Picture 2&gt;</b><em>${p2}</em></span>`);
        if (refs.length > 2) {
          const cap = mode.max_images || 9;
          chips.push(`<span class="desk-easycolab-h3__slot is-ready"><b>更多参考 (${refs.length}/${cap})</b><em>&lt;Picture 3..${refs.length}&gt;</em></span>`);
        }
      }

      if (item?.supports_negative && negTexts.length > 0) {
        chips.push(`<span class="desk-easycolab-h3__slot is-ready"><b>负面文本</b><em>已连 ${negTexts.length} 个</em></span>`);
      }

      container.innerHTML = chips.join('');
    }

    function measureHeight(s) {
      const header = s.el.querySelector('.desk-easycolab-h3__header');
      const body = s.el.querySelector('.desk-easycolab-h3__body');
      const prev = s.el.style.height;
      s.el.style.height = 'auto';
      const boxHeight = Math.round(s.el.offsetHeight || s.el.scrollHeight || 0);
      const partsHeight = header && body
        ? Math.ceil((header.offsetHeight || header.scrollHeight || 0) + (body.scrollHeight || body.offsetHeight || 0) + 34)
        : 0;
      const minH = activeKind(s.node) === 'video' ? 640 : 440;
      const measured = Math.max(minH, boxHeight, partsHeight);
      s.el.style.height = prev || `${measured}px`;
      return measured;
    }

    function applyMeasuredHeight(s) {
      if (!live(s)) return;
      const measured = measureHeight(s);
      if (measured > 200) {
        s.el.style.height = `${measured}px`;
        if (Math.abs((s.node.height || 0) - measured) > 2) {
          s.node.height = measured;
          updateLinkPath?.();
          applyNodeLayout?.(s.id);
        }
      }
    }

    function syncHeight(s) {
      if (!live(s)) return;
      applyMeasuredHeight(s);
      if (typeof requestAnimationFrame === 'function') {
        if (s.heightRaf) cancelAnimationFrame(s.heightRaf);
        s.heightRaf = requestAnimationFrame(() => {
          s.heightRaf = 0;
          applyMeasuredHeight(s);
        });
      }
    }

    function paint(s) {
      if (!live(s)) return;
      const node = s.node;
      const busy = Boolean(s.pending) || M.active(node.status);
      const item = selected(node);
      const mode = modeFor(node, item);
      const video = activeKind(node) === 'video';
      const loaded = modelLoaded(item);

      const iconEl = s.el.querySelector('[data-easycolab-h3-icon]');
      const titleEl = s.el.querySelector('[data-easycolab-h3-title]');
      const subtitleEl = s.el.querySelector('[data-easycolab-h3-subtitle]');
      if (iconEl) iconEl.innerHTML = video ? M.ICON_VIDEO : M.ICON_IMAGE;
      if (titleEl) titleEl.textContent = video ? 'Colab · 视频生成' : 'Colab · 图像生成';
      if (subtitleEl) subtitleEl.textContent = item?.short_label ? `Google Colab · ${item.short_label}` : 'Google Colab · 云端模型';

      renderSlots(s, item, mode);

      const badge = s.el.querySelector('[data-easycolab-h3-status]');
      const colab = catalog?.colab || null;
      const colabWaking = Boolean(colab?.waking);
      const modelState = modelStateFor(item);
      const needsDownload = Boolean(
        catalog?.connected && item && !loaded && modelState && (
          modelState.cloud_registered === false || (Number(modelState.total_count || 0) > 0 && !modelState.all_downloaded)
        )
      );
      const isDownloading = Boolean(catalog?.gpu?.is_downloading);
      const isLoadingVram = Boolean(catalog?.gpu?.is_loading_vram);
      const rawProg = Number(catalog?.gpu?.task_progress);
      const taskPct = Number.isFinite(rawProg) && rawProg > 0
        ? Math.min(99, Math.max(1, Math.round(rawProg * 100)))
        : 0;
      const statusText = {
        idle: loaded ? '已就绪' : (catalog?.connected ? (needsDownload ? '待下载' : '待加载') : '待连接'),
        submitting: '提交中',
        queued: '处理中',
        processing: '处理中',
        running: '处理中',
        succeeded: '已完成',
        succeeded_no_telegram: '已归档',
        telegram_failed: '已生成，未发送',
        failed: '失败',
        canceled: '已停止'
      };
      const connectedIdleLabel = isDownloading
        ? '下载权重'
        : (isLoadingVram ? '加载显存' : (statusText[node.status] || '就绪'));
      badge.textContent = busy
        ? (statusText[node.status] || '处理中')
        : colabWaking
          ? '唤醒中'
          : catalogError
            ? '服务异常'
            : !catalog
              ? '检测中'
              : catalog.connected
                ? connectedIdleLabel
                : colab?.state === 'running_detached'
                  ? '运行中·未连'
                  : colab?.has_accounts
                    ? '已休眠'
                    : !catalog.configured
                      ? '待配置'
                      : '未连接';
      badge.classList.toggle(
        'is-success',
        !busy && ['idle', 'succeeded', 'succeeded_no_telegram'].includes(node.status) && Boolean(item) && Boolean(catalog?.connected) && loaded
      );

      const wakeBtn = s.el.querySelector('[data-easycolab-h3-wake]');
      if (wakeBtn) {
        const hasColabApi = Boolean(window.DesktopColabAPI?.wake);
        const showWake = Boolean(hasColabApi && !busy && !catalog?.connected && colab?.has_accounts);
        wakeBtn.hidden = !showWake;
        wakeBtn.disabled = Boolean(s.colabActionBusy);
        wakeBtn.textContent = colabWaking
          ? '取消唤醒'
          : (colab?.state === 'running_detached' ? '恢复连接' : '唤醒 GPU');
      }

      const stopBtn = s.el.querySelector('[data-easycolab-h3-stop]');
      if (stopBtn) {
        const hasStopApi = Boolean(window.DesktopColabAPI?.stop);
        const showStop = Boolean(
          hasStopApi && !busy && !colabWaking && (
            catalog?.connection_source === 'managed_colab' || colab?.state === 'running_detached'
          )
        );
        stopBtn.hidden = !showStop;
        stopBtn.disabled = Boolean(s.colabActionBusy);
      }

      const downloadBtn = s.el.querySelector('[data-easycolab-h3-download]');
      const showDownload = Boolean(catalog?.connected && item && !loaded && !busy && (needsDownload || isDownloading));
      if (downloadBtn) {
        const dlCount = Number(modelState?.downloaded_count || 0);
        const totalCount = Number(modelState?.total_count || 0);
        downloadBtn.hidden = !showDownload;
        downloadBtn.disabled = Boolean(s.downloadingModel || isDownloading || isLoadingVram);
        downloadBtn.textContent = (s.downloadingModel || isDownloading)
          ? (taskPct ? `下载中 ${taskPct}%` : '下载中…')
          : (totalCount > 0 ? `下载权重 (${dlCount}/${totalCount})` : '下载权重');
      }

      const loadBtn = s.el.querySelector('[data-easycolab-h3-load]');
      if (loadBtn) {
        const showLoad = Boolean(catalog?.connected && item && !loaded && !busy && !showDownload);
        loadBtn.hidden = !showLoad;
        loadBtn.disabled = Boolean(s.loadingModel || isLoadingVram || isDownloading);
        loadBtn.textContent = (s.loadingModel || isLoadingVram)
          ? (taskPct ? `加载中 ${taskPct}%` : '加载中…')
          : '加载模型';
      }

      const button = s.el.querySelector('[data-easycolab-h3-run]');
      button.disabled = busy || !item;
      button.setAttribute('aria-busy', String(busy));
      button.querySelector('span').textContent = busy
        ? '生成中'
        : node.status === 'telegram_failed'
          ? '再次生成'
          : node.status === 'failed'
            ? '重试生成'
            : '开始生成';

      const resendBtn = s.el.querySelector('[data-easycolab-h3-resend]');
      if (resendBtn) {
        resendBtn.hidden = node.status !== 'telegram_failed';
        resendBtn.disabled = Boolean(busy || s.pending);
      }

      const hint = s.el.querySelector('[data-easycolab-h3-source-hint]');
      if (catalogError) {
        hint.textContent = catalogError;
      } else if (colabWaking) {
        hint.textContent = colab?.wake_message || `正在唤醒 Colab ${colab?.gpu || 'G4'} 并部署服务…`;
      } else if (catalog && !catalog.configured) {
        hint.textContent = colab?.has_accounts
          ? 'Colab GPU 当前已休眠，可点击右下角「唤醒 GPU」直接启动连接'
          : '请先在设置 → 第三方 中绑定 Google 账号或填写 Colab 服务地址';
      } else if (catalog && !catalog.connected) {
        hint.textContent = catalog.connection_error || '未连接到 Colab 推理服务';
      } else if ((isDownloading || isLoadingVram) && catalog?.gpu?.task_message) {
        hint.textContent = catalog.gpu.task_message;
      } else if (needsDownload) {
        const dlCount = Number(modelState?.downloaded_count || 0);
        const totalCount = Number(modelState?.total_count || 0);
        hint.textContent = `当前模型权重尚未下载到云端磁盘（${dlCount}/${totalCount}），可点击右下角「下载权重」或直接提交自动下载加载`;
      } else {
        hint.textContent = item?.summary || '输出口按当前模型自动对接图片或视频节点';
      }

      const runtimeEl = s.el.querySelector('[data-easycolab-h3-runtime]');
      if (runtimeEl) {
        if (catalog?.connected) {
          const gpu = catalog.gpu || {};
          const gpuName = gpu.gpu_name || colab?.gpu || 'Colab GPU';
          const vram = gpu.vram_total_gb ? `显存 ${Number(gpu.vram_free_gb || 0).toFixed(1)}/${Number(gpu.vram_total_gb).toFixed(0)}G` : '';
          const ram = gpu.ram_total_gb ? `内存 ${Number(gpu.ram_free_gb || 0).toFixed(1)}/${Number(gpu.ram_total_gb).toFixed(0)}G` : '';
          let stateLabel;
          if (isDownloading) {
            stateLabel = taskPct ? `下载权重 ${taskPct}%` : '正在下载权重';
          } else if (isLoadingVram) {
            stateLabel = taskPct ? `加载显存 ${taskPct}%` : '正在加载显存';
          } else if (loaded) {
            stateLabel = '显存已就绪';
          } else if (needsDownload) {
            const dlCount = Number(modelState?.downloaded_count || 0);
            const totalCount = Number(modelState?.total_count || 0);
            stateLabel = totalCount > 0
              ? `权重 ${dlCount}/${totalCount}${catalog.auto_load_model ? '·提交自动下载' : ''}`
              : `待下载${catalog.auto_load_model ? '·提交自动下载' : ''}`;
          } else {
            stateLabel = catalog.auto_load_model ? '权重就绪·提交自动加载' : '权重就绪·待加载';
          }
          const rateLabel = catalog.connection_source === 'managed_colab' && colab?.burn_rate_hourly != null
            ? `${Number(colab.burn_rate_hourly).toFixed(2)} CU/h`
            : '';
          const idleMin = catalog.connection_source === 'managed_colab' && colab?.idle_remaining_seconds != null
            ? `${Math.max(1, Math.ceil(Number(colab.idle_remaining_seconds) / 60))}分后休眠`
            : '';
          runtimeEl.textContent = [gpuName, vram, ram, stateLabel, rateLabel, idleMin].filter(Boolean).join(' · ');
        } else if (colabWaking) {
          runtimeEl.textContent = `正在唤醒 ${colab?.gpu || 'G4'} · 请稍候`;
        } else if (colab?.has_accounts) {
          const bal = colab.paid_balance != null ? `${Number(colab.paid_balance).toFixed(2)} CU` : '已绑定';
          runtimeEl.textContent = `${colab.active_email} · ${bal}`;
        } else if (catalog?.configured) {
          runtimeEl.textContent = 'Colab 推理服务离线或等待连接';
        } else {
          runtimeEl.textContent = '未配置 Colab 连接';
        }
      }

      const progress = s.el.querySelector('[data-easycolab-h3-progress]');
      progress.hidden = !busy;
      if (busy) {
        s.el.querySelector('[data-easycolab-h3-bar]').style.width = `${Math.max(8, Math.min(96, Number(s.job?.progress || 15)))}%`;
        s.el.querySelector('[data-easycolab-h3-stage]').textContent = s.job?.progress_text || 'Colab 任务进行中';
        s.el.querySelector('[data-easycolab-h3-percent]').textContent = s.job?.progress ? `${s.job.progress}%` : '处理中';
      }
      const task = s.pending ? null : s.job;
      progressView?.update(progress, {
        visible: busy,
        running: busy,
        taskId: node.jobId,
        percent: task?.progress ?? null,
        title: task?.progress_text || (s.pending ? '正在上传素材并提交' : 'Colab 任务进行中'),
        detail: item?.label || (video ? 'Colab · 视频生成' : 'Colab · 图像生成'),
        startedAt: task?.started_at || task?.created_at || s.progressStartedAt,
        finishedAt: task?.finished_at
      }, s.el);

      s.el.querySelectorAll('.desk-easycolab-h3__body :is(input,select)').forEach(input => {
        input.disabled = busy;
      });
      syncHeight(s);
    }

    function renderCatalog(s) {
      if (!live(s)) return;
      const list = allChoices();
      if (list.length && !list.some(item => item.id === s.node.modelId)) {
        s.node.modelId = M.DEFAULT_MODEL_ID[s.node.type] || M.DEFAULT_MODEL_ID[M.TYPE] || list[0].id;
      }
      s.el.querySelector('[data-easycolab-h3-model]').innerHTML = modelOptions(s.node);
      s.el.querySelector('[data-easycolab-h3-fields]').innerHTML = fieldsHtml(s.node);
      window.DesktopSelect?.enhanceIn?.(s.el);
      window.DesktopSelect?.refreshAll?.();
      paint(s);
      syncHeight(s);
    }

    function scheduleWakePoll() {
      if (wakePollTimer) clearTimeout(wakePollTimer);
      wakePollTimer = setTimeout(() => {
        wakePollTimer = null;
        if (sessions.size) loadCatalog().catch(() => {});
      }, 2500);
    }

    function loadCatalog(force = false) {
      if (force !== true && catalogPromise) return catalogPromise;
      const reqId = ++catalogReqId;
      const request = force === true ? api.catalog(true) : api.catalog();
      const nextPromise = request
        .then(value => {
          if (reqId !== catalogReqId) return value;
          const nowWaking = Boolean(value?.colab?.waking);
          const nowModelWorking = Boolean(value?.connected && (value?.gpu?.is_downloading || value?.gpu?.is_loading_vram));
          if (nowModelWorking) {
            if (!activeModelOp) {
              const aid = String(value?.gpu?.active_model_id || '');
              activeModelOp = {
                type: value?.gpu?.is_downloading ? 'download' : 'load',
                modelId: aid,
                label: modelDisplayLabel(aid),
                baselineMsg: ''
              };
            } else {
              activeModelOp.baselineMsg = '';
            }
            modelPollUntil = 0;
          } else if (!value?.connected) {
            modelPollUntil = 0;
            activeModelOp = null;
          }
          const curTaskMsg = String(value?.gpu?.task_message || '').trim();
          const isFreshErr = Boolean(
            looksLikeError(curTaskMsg) &&
            (!activeModelOp?.baselineMsg || curTaskMsg !== activeModelOp.baselineMsg || (activeModelOp?.label && curTaskMsg.includes(activeModelOp.label)))
          );
          const opCompletedFast = Boolean(
            !nowModelWorking && activeModelOp && (
              (activeModelOp.type === 'load' && activeModelOp.modelId && Array.isArray(value?.loaded_model_ids) && value.loaded_model_ids.includes(activeModelOp.modelId)) ||
              (activeModelOp.type === 'download' && activeModelOp.modelId && value?.model_states?.[activeModelOp.modelId]?.all_downloaded) ||
              isFreshErr
            )
          );
          if (opCompletedFast) {
            modelPollUntil = 0;
          }
          const modelGraceActive = Date.now() < modelPollUntil;
          const justFinishedModel = prevModelWorking && !nowModelWorking && !modelGraceActive;
          const nowBusy = nowWaking || nowModelWorking || modelGraceActive;
          if (nowBusy && sessions.size) {
            scheduleWakePoll();
          } else if (wakePollTimer) {
            clearTimeout(wakePollTimer);
            wakePollTimer = null;
          }
          if (prevWaking && !nowWaking && value?.colab?.wake_error) {
            sessions.forEach(s => feedback(s, value.colab.wake_error, 'error'));
          }
          prevWaking = nowWaking;
          prevModelWorking = nowModelWorking || modelGraceActive;
          catalog = value;
          catalogError = '';
          let switched = false;
          sessions.forEach(s => {
            if (maybeAutoFollowLoadedModel(s, value)) switched = true;
          });
          sessions.forEach(renderCatalog);
          if (switched) saveState?.();
          if (justFinishedModel && activeModelOp) {
            const outcome = resolveModelOutcome(activeModelOp, value);
            activeModelOp = null;
            const matching = [];
            sessions.forEach(s => {
              if (!outcome.modelId || s.node.modelId === outcome.modelId) matching.push(s);
            });
            const targets = matching.length ? matching : [...sessions.values()];
            targets.forEach(s => feedback(s, outcome.text, outcome.tone));
          } else if (justFinishedModel) {
            activeModelOp = null;
          }
          return value;
        })
        .catch(error => {
          if (reqId !== catalogReqId) throw error;
          sessions.forEach(s => {
            if (s?.node) delete s.node._autoFollowLoaded;
          });
          catalogError = error.message || 'Colab 目录加载失败';
          sessions.forEach(paint);
          throw error;
        })
        .finally(() => {
          if (catalogPromise === nextPromise) catalogPromise = null;
        });
      catalogPromise = nextPromise;
      return nextPromise;
    }

    function feedback(s, message = '', tone = 'info') {
      if (!live(s)) return;
      const task = s.job || {};
      const stage = message || task.progress_text || task.error || 'Colab 任务';
      const title = activeKind(s.node) === 'video' ? 'Colab · 视频生成' : 'Colab · 图像生成';
      reportStatus({
        message: `${title} · ${stage}`,
        tone,
        task: {
          ...task,
          task_id: s.node.jobId || '',
          node_id: s.id,
          node_title: `${title} · ${s.id.slice(-6)}`,
          operation_label: 'Colab 云端生成',
          provider_route: 'easycolab_h3',
          status: s.node.status,
          status_label: stage,
          detail_title: 'Colab 任务状态',
          progress_text: stage,
          raw_detail: task.error || message || stage
        }
      });
    }

    async function publish(s, task, onlyTarget = '') {
      if (!live(s) || !task?.result_files?.length || s.publishing) return;
      const targetType = (task.type === 'easycolab-h3-video' || task.video_paths?.length) ? 'video' : 'image';
      const paths = targetType === 'video' ? task.video_paths : task.image_paths;
      if (!paths?.length) return;
      s.publishing = true;
      try {
        const edges = (getCanvas().edges || []).filter(e => e.from === s.id && getNodeState(e.to)?.type === targetType);
        if (onlyTarget && !edges.some(e => e.to === onlyTarget)) return;
        if (!onlyTarget) {
          for (let i = edges.length; i < paths.length; i++) {
            const source = s.node;
            const id = addNode(targetType, { x: source.x + source.width + 260, y: source.y + 110 + i * 215 });
            connectNodes(s.id, id, { quiet: true, outputSlot: i });
            edges.push((getCanvas().edges || []).find(e => e.from === s.id && e.to === id));
          }
        }
        const targets = onlyTarget ? edges.filter(e => e.to === onlyTarget) : edges;
        for (let index = 0; index < targets.length; index++) {
          const edge = targets[index];
          const target = getNodeState(edge?.to);
          const rawSlot = edge?.outputSlot;
          const parsedSlot = (rawSlot !== undefined && rawSlot !== null && String(rawSlot).trim() !== '') ? Number(rawSlot) : NaN;
          const slot = Number.isInteger(parsedSlot) && parsedSlot >= 0 ? parsedSlot : edges.indexOf(edge);
          const mediaPath = paths[slot] || paths[0];
          if (!target || !mediaPath) continue;
          if (targetType === 'image') {
            await setImageFromResult(target.id, s.id, {
              imagePaths: paths,
              files: task.result_files,
              primaryFile: task.result_file,
              taskId: task.task_id,
              prompt: task.prompt,
              type: 'easycolab_h3'
            }, slot);
          } else {
            const ext = mediaPath.split(/[?#]/, 1)[0].split('.').pop().toLowerCase();
            const mimeType = { mov: 'video/quicktime', webm: 'video/webm' }[ext] || 'video/mp4';
            Object.assign(target, {
              mediaUrl: mediaPath,
              mediaName: task.result_files[slot] || task.result_file || (selected(s.node)?.short_label ? `${selected(s.node).short_label} 视频` : 'Colab 视频'),
              mimeType,
              status: 'succeeded',
              sourceTaskId: task.task_id
            });
            refreshVideoNode(target.id);
          }
        }
        s.node.resultJobId = task.task_id;
        saveState();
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
        feedback(s, '', task.error ? 'error' : (task.status === 'succeeded' ? 'success' : 'info'));
        saveState();
        if (!terminal(task.status)) s.timer = setTimeout(() => poll(s), 3000);
      } catch (error) {
        if (!live(s) || s.node.jobId !== id || (s.epoch || 0) !== epoch) return;
        s.notice = error.message;
        paint(s);
        feedback(s, error.message, 'error');
        if (!terminal(s.node.status)) s.timer = setTimeout(() => poll(s), 5000);
      }
    }

    async function uploadSources(s, mode) {
      const result = { image: [], audio: [], video: [] };
      const maxImages = Number(mode?.max_images || 0);
      const maxAudios = Number(mode?.max_audios || 0);
      const maxVideos = Number(mode?.max_videos || 0);

      if (maxImages > 0) {
        const refs = getImageReferences(s.id);
        if (refs.length > maxImages) {
          throw new Error(`当前模式最多支持 ${maxImages} 张参考图`);
        }
        for (const ref of refs) {
          const source = ref.base64 || ref.imageData || ref.imageUrl || ref.url;
          if (!source) continue;
          const blob = await api.sourceBlob(source, 'image');
          result.image.push(await api.upload(blob, ref.name || 'reference.png'));
        }
      }

      if (maxVideos > 0) {
        const videoNodes = incoming(s, 'video');
        if (videoNodes.length > maxVideos) {
          throw new Error(`当前模式最多支持 ${maxVideos} 段参考视频`);
        }
        for (const videoNode of videoNodes) {
          const src = String(videoNode.mediaUrl || videoNode.videoUrl || '').trim();
          if (!src) {
            throw new Error('已连接的参考视频节点尚未导入视频内容');
          }
          const blob = await api.sourceBlob(src, 'video');
          result.video.push(await api.upload(blob, videoNode.mediaName || 'guide_video.mp4'));
        }
      }

      if (maxAudios > 0) {
        const audioNodes = incoming(s, 'audio');
        if (audioNodes.length > maxAudios) {
          throw new Error(`当前模式最多支持 ${maxAudios} 段声纹音频`);
        }
        for (const audioNode of audioNodes) {
          let blob = await audioAssets?.get?.(audioNode.audioAssetId);
          if (!blob && audioNode.mediaUrl) {
            blob = await api.sourceBlob(audioNode.mediaUrl, 'audio');
          }
          if (blob) {
            result.audio.push(await api.upload(blob, audioNode.mediaName || 'voice_seed.wav'));
          }
        }
      }

      if (mode?.id === 'motion_transfer') {
        if (!result.video.length) {
          throw new Error('视频动作复刻模式需要连接 1 段参考动作视频 (<Video 1>)');
        }
        if (!result.image.length) {
          throw new Error('视频动作复刻模式需要至少连接 1 张目标角色参考图 (<Picture 1>)');
        }
      }
      if (mode?.id === 'fl2va' && !result.image.length) {
        throw new Error('首尾帧模式需要至少连接 1 张参考图');
      }
      if (mode?.id === 'multiref' && !result.image.length && !result.audio.length && !result.video.length) {
        throw new Error('多参考模式需要至少连接 1 张参考图、1 段参考视频或 1 段音频');
      }
      if (mode?.id === 'i2i_edit' && !result.image.length) {
        throw new Error('指令修图模式需要至少连接 1 张参考图');
      }
      return result;
    }

    async function requestWakeOrRecover(s) {
      const colabApi = window.DesktopColabAPI;
      if (!colabApi || s.colabActionBusy) return;
      s.colabActionBusy = true;
      paint(s);
      try {
        const colab = catalog?.colab || {};
        if (colab.waking) {
          await colabApi.cancelWake();
          feedback(s, '已取消 Colab 唤醒', 'info');
        } else if (colab.state === 'running_detached') {
          const res = await colabApi.recover();
          feedback(s, res?.message || '已恢复 Colab 服务连接', 'success');
        } else {
          prevWaking = true;
          await colabApi.wake();
          feedback(s, '已发起 Colab GPU 唤醒，请稍候…', 'info');
        }
        await loadCatalog().catch(() => {});
      } catch (error) {
        feedback(s, error?.message || 'Colab 操作失败', 'error');
      } finally {
        s.colabActionBusy = false;
        if (live(s)) paint(s);
      }
    }

    async function requestStopColab(s) {
      const colabApi = window.DesktopColabAPI;
      if (!colabApi || s.colabActionBusy) return;
      if (typeof window.confirm === 'function' && !window.confirm('确认释放当前 Colab 云端 GPU 实例并停止计费？')) {
        return;
      }
      s.colabActionBusy = true;
      paint(s);
      try {
        const res = await colabApi.stop({ scope: 'current' });
        feedback(s, res?.message || '已释放 Colab 实例', 'success');
        await loadCatalog().catch(() => {});
      } catch (error) {
        feedback(s, error?.message || '释放 Colab 实例失败', 'error');
      } finally {
        s.colabActionBusy = false;
        if (live(s)) paint(s);
      }
    }

    function notifySettingsRefresh() {
      if (typeof window.dispatchEvent === 'function' && typeof CustomEvent === 'function') {
        window.dispatchEvent(new CustomEvent('desktop:easycolab-h3-settings-updated'));
      }
    }

    async function requestModelDownload(s) {
      const item = selected(s.node);
      if (!item || s.downloadingModel || !api.downloadModel) return;
      s.downloadingModel = true;
      const label = item.short_label || item.label || item.id;
      const baselineMsg = String(catalog?.gpu?.task_message || '').trim();
      activeModelOp = { type: 'download', modelId: item.id, label, baselineMsg };
      prevModelWorking = true;
      modelPollUntil = Date.now() + 8000;
      paint(s);
      try {
        const res = await api.downloadModel(item.id);
        feedback(s, res?.message || `已开始在云端下载 ${item.short_label} 权重`, 'info');
        await loadCatalog(true).catch(() => {});
        if (prevModelWorking) scheduleWakePoll();
        notifySettingsRefresh();
      } catch (error) {
        modelPollUntil = 0;
        prevModelWorking = false;
        activeModelOp = null;
        feedback(s, error?.message || '下载权重失败', 'error');
      } finally {
        s.downloadingModel = false;
        if (live(s)) paint(s);
      }
    }

    async function requestModelLoad(s) {
      const item = selected(s.node);
      if (!item || s.loadingModel) return;
      s.loadingModel = true;
      const label = item.short_label || item.label || item.id;
      const baselineMsg = String(catalog?.gpu?.task_message || '').trim();
      activeModelOp = { type: 'load', modelId: item.id, label, baselineMsg };
      prevModelWorking = true;
      modelPollUntil = Date.now() + 8000;
      paint(s);
      try {
        const res = await api.loadModel(item.id);
        feedback(s, res.message || `已请求加载 ${item.short_label} 到显存`, 'info');
        await loadCatalog(true).catch(() => {});
        if (prevModelWorking) scheduleWakePoll();
        notifySettingsRefresh();
      } catch (error) {
        modelPollUntil = 0;
        prevModelWorking = false;
        activeModelOp = null;
        feedback(s, error.message || '加载模型失败', 'error');
      } finally {
        s.loadingModel = false;
        if (live(s)) paint(s);
      }
    }

    async function run(id) {
      const s = sessions.get(id);
      if (!s || s.pending || M.active(s.node.status)) return;
      s.progressStartedAt = Date.now();
      let enteredSubmit = false;
      try {
        if (!catalog) await loadCatalog();
        if (!catalog?.configured) {
          throw new Error('请先在设置 → 第三方 中绑定 Google Colab 账号并唤醒 GPU，或填写外部兼容地址');
        }
        const item = selected(s.node);
        if (!item) throw new Error('请先选择云端模型');
        const mode = modeFor(s.node, item);
        const texts = getTextNodes(s.id).map(node => materializeText(node)).filter(Boolean);
        const prompt = texts.map(v => String(v || '').trim()).filter(Boolean).join('\n\n');
        if (!prompt) throw new Error('请连接含有提示词的文本节点');

        const connectedNeg = item.supports_negative && typeof getNegativeTextNodes === 'function'
          ? getNegativeTextNodes(s.id).map(node => String(materializeText(node) || '').trim()).filter(Boolean)
          : [];
        const inlineNeg = item.supports_negative ? String(s.node.parameters?.negative_prompt || '').trim() : '';
        const negativePrompt = [...connectedNeg, ...(inlineNeg ? [inlineNeg] : [])].join('\n\n');

        enteredSubmit = true;
        s.pending = true;
        s.epoch = (s.epoch || 0) + 1;
        clearTimeout(s.timer);
        s.node.jobId = '';
        s.job = null;
        s.node.status = 'submitting';
        s.notice = '';
        paint(s);
        feedback(s, '正在上传参考素材并提交任务');

        const tokens = await uploadSources(s, mode);
        if (!live(s)) return;

        const sizeKey = sizeValueFor(s.node, item);
        let width = Number(paramValue(s.node, item, 'width') || item.defaults.width);
        let height = Number(paramValue(s.node, item, 'height') || item.defaults.height);
        if (sizeKey !== 'custom') {
          const [wRaw, hRaw] = sizeKey.split('x').map(Number);
          if (wRaw > 0 && hRaw > 0) {
            width = wRaw;
            height = hRaw;
          }
        }
        const parameters = {
          task_mode: mode.id,
          width,
          height,
          seed: Number(paramValue(s.node, item, 'seed') ?? -1),
          batch_count: Number(paramValue(s.node, item, 'batch_count') ?? 1),
          auto_sleep: s.node.parameters?.auto_sleep === true
        };

        if (item.kind === 'video') {
          parameters.num_frames = M.snapFrames(paramValue(s.node, item, 'num_frames'));
          parameters.num_inference_steps = Number(paramValue(s.node, item, 'num_inference_steps') ?? item.defaults.num_inference_steps);
          parameters.fps = Number(paramValue(s.node, item, 'fps') ?? item.defaults.fps ?? 24);
          if (s.node.parameters?.soundscape_prompt) {
            parameters.soundscape_prompt = String(s.node.parameters.soundscape_prompt);
          }
          if (s.node.parameters?.music_prompt) {
            parameters.music_prompt = String(s.node.parameters.music_prompt);
          }
          if (item.supports_ref_image_size) {
            parameters.ref_image_size = String(paramValue(s.node, item, 'ref_image_size') || 'match');
          }
          if (item.supports_corrector) {
            parameters.corrector_enabled = paramValue(s.node, item, 'corrector_enabled') !== false;
            parameters.corrector_strength = Number(paramValue(s.node, item, 'corrector_strength') ?? 1.0);
            parameters.corrector_budget_fraction = Number(paramValue(s.node, item, 'corrector_budget_fraction') ?? 0.5);
            parameters.corrector_start_step = Number(paramValue(s.node, item, 'corrector_start_step') ?? 0);
            parameters.corrector_end_step = Number(paramValue(s.node, item, 'corrector_end_step') ?? -1);
          }
          if (item.supports_lora) {
        const loraEnabled = paramValue(node, item, 'lora_enabled') !== false;
        const loraStrength = Number(paramValue(node, item, 'lora_strength') ?? 0.8);
        blocks.push(
          `<div class="desk-easycolab-h3__corrector">
            <div class="desk-easycolab-h3__corrector-head">
              <label class="desk-easycolab-h3__check"><input type="checkbox" data-easycolab-h3-field="lora_enabled" ${loraEnabled ? 'checked' : ''}><span>启用 KOOK 尘星写实 LoRA（默认）</span></label>
            </div>
            ${loraEnabled ? `<div class="desk-easycolab-h3__corrector-grid">
              <label><span>LoRA 强度 (0~1.5)</span><input type="number" min="0" max="1.5" step="0.05" data-easycolab-h3-field="lora_strength" value="${esc(loraStrength)}"></label>
            </div>` : ''}
          </div>`
        );
      }

      if (item.supports_tara) {
            parameters.tara_enabled = paramValue(s.node, item, 'tara_enabled') !== false;
            parameters.tara_lora_strength = Number(paramValue(s.node, item, 'tara_lora_strength') ?? 1.0);
            parameters.tara_strength = Number(paramValue(s.node, item, 'tara_strength') ?? 2.0);
            parameters.tara_window_seconds = Number(paramValue(s.node, item, 'tara_window_seconds') ?? 0.20);
            parameters.tara_falloff_seconds = Number(paramValue(s.node, item, 'tara_falloff_seconds') ?? 0.25);
            parameters.tara_max_penalty = Number(paramValue(s.node, item, 'tara_max_penalty') ?? 6.0);
          }
          if (Number(mode?.max_videos || 0) > 0) {
            parameters.keep_ref_video_audio = paramValue(s.node, item, 'keep_ref_video_audio') === true;
          }
        } else if (item.supports_lora) {
          parameters.lora_enabled = paramValue(s.node, item, 'lora_enabled') !== false;
          parameters.lora_strength = Number(paramValue(s.node, item, 'lora_strength') ?? item.defaults.lora_strength ?? 0.8);
        }

        const reply = await api.submit({
          kind: item.kind,
          model_id: item.id,
          task_mode: mode.id,
          prompt,
          negative_prompt: negativePrompt,
          parameters,
          image_upload_tokens: tokens.image,
          audio_upload_tokens: tokens.audio,
          video_upload_tokens: tokens.video,
          telegram_enabled: s.node.telegramEnabled,
          auto_sleep: s.node.parameters?.auto_sleep === true
        });
        if (!live(s)) return;
        s.node.jobId = reply.task_id;
        s.node.resultJobId = '';
        s.node.status = reply.status || 'queued';
        feedback(s, '任务已提交，等待云端执行');
        saveState();
      } catch (error) {
        if (live(s)) {
          if (!enteredSubmit) {
            s.epoch = (s.epoch || 0) + 1;
            clearTimeout(s.timer);
            s.node.jobId = '';
            s.job = null;
          }
          s.node.status = 'failed';
          s.notice = error.message;
          feedback(s, error.message, 'error');
        }
      } finally {
        if (live(s)) {
          s.pending = false;
          paint(s);
          saveState();
          if (s.node.jobId && M.active(s.node.status)) poll(s);
        }
      }
    }

    function applyFieldChange(node, input) {
      const key = input.dataset.easycolabH3Field;
      if (!key) return false;
      if (key === 'size') {
        if (input.value === 'custom') {
          node.parameters.custom_size = true;
          return true;
        }
        node.parameters.custom_size = false;
        const [w, h] = String(input.value || '').split('x').map(Number);
        if (w > 0 && h > 0) {
          node.parameters.width = w;
          node.parameters.height = h;
        }
        return true;
      }
      if (key === 'task_mode' || key === 'corrector_enabled' || key === 'tara_enabled' || key === 'lora_enabled') {
        node.parameters[key] = input.type === 'checkbox' ? input.checked : input.value;
        return true;
      }
      if (input.type === 'checkbox') {
        node.parameters[key] = input.checked;
      } else if (input.type === 'number' || key === 'num_frames' || key === 'batch_count') {
        const trimmed = String(input.value ?? '').trim();
        if (trimmed === '') {
          delete node.parameters[key];
        } else {
          const numeric = Number(trimmed);
          if (Number.isFinite(numeric)) node.parameters[key] = numeric;
          else delete node.parameters[key];
        }
      } else {
        node.parameters[key] = input.value;
      }
      return false;
    }

    function mount(node) {
      const el = getNodeElement(node.id);
      if (!el || sessions.has(node.id)) return;
      M.normalize(node);
      const s = { id: node.id, node, el, abort: new AbortController() };
      sessions.set(node.id, s);

      el.addEventListener('click', event => {
        if (event.target.closest('[data-easycolab-h3-resend]')) {
          const taskId = s.node.jobId || s.node.resultJobId || s.job?.task_id || s.job?.id;
          if (!taskId) {
            feedback(s, '没有可补发的任务。', 'error');
            return;
          }
          const resendBtn = s.el.querySelector('[data-easycolab-h3-resend]');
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
        if (event.target.closest('[data-easycolab-h3-wake]')) {
          requestWakeOrRecover(s);
          return;
        }
        if (event.target.closest('[data-easycolab-h3-stop]')) {
          requestStopColab(s);
          return;
        }
        if (event.target.closest('[data-easycolab-h3-download]')) {
          requestModelDownload(s);
          return;
        }
        if (event.target.closest('[data-easycolab-h3-load]')) {
          requestModelLoad(s);
          return;
        }
        if (event.target.closest('[data-easycolab-h3-run]')) {
          run(s.id);
        }
      }, { signal: s.abort.signal });

      el.addEventListener('change', event => {
        const input = event.target;
        if (input.matches('[data-easycolab-h3-model]')) {
          delete node._autoFollowLoaded;
          node.modelId = input.value;
          const item = selected(node);
          if (item) applyModelDefaults(node, item);
          renderCatalog(s);
          saveState?.();
          return;
        }
        if (input.matches('[data-easycolab-h3-telegram]')) {
          node.telegramEnabled = input.checked;
          saveState();
          paint(s);
          return;
        }
        if (input.matches('[data-easycolab-h3-autosleep]')) {
          node.parameters.auto_sleep = input.checked;
          saveState();
          paint(s);
          return;
        }
        if (input.dataset.easycolabH3Field) {
          const rebuild = applyFieldChange(node, input);
          if (rebuild) renderCatalog(s);
          else paint(s);
          saveState();
        }
      }, { signal: s.abort.signal });

      if (node.status === 'submitting' && !node.jobId) node.status = 'failed';
      if (typeof ResizeObserver === 'function') {
        const bodyHost = el.querySelector('.desk-easycolab-h3__body');
        if (bodyHost) {
          s.ro = new ResizeObserver(() => { syncHeight(s); });
          s.ro.observe(bodyHost);
        }
      }
      bindSettingsListener();
      if (catalog && maybeAutoFollowLoadedModel(s, catalog)) {
        saveState?.();
      }
      renderCatalog(s);
      if (node.jobId) poll(s);
      if (!catalog) loadCatalog().catch(() => {});
    }

    function dispose(id) {
      const s = sessions.get(id);
      if (!s) return;
      if (s.heightRaf && typeof cancelAnimationFrame === 'function') {
        cancelAnimationFrame(s.heightRaf);
        s.heightRaf = 0;
      }
      s.ro?.disconnect?.();
      s.ro = null;
      progressView?.releaseWithin(s.el);
      sessions.delete(id);
      s.abort.abort();
      clearTimeout(s.timer);
    }

    function handleSettingsUpdated() {
      Promise.resolve(catalogPromise).catch(() => {}).then(() => loadCatalog(true)).catch(() => {});
    }

    function bindSettingsListener() {
      if (settingsListenerBound || typeof window.addEventListener !== 'function') return;
      window.addEventListener('desktop:easycolab-h3-settings-updated', handleSettingsUpdated);
      settingsListenerBound = true;
    }

    function unbindSettingsListener() {
      if (!settingsListenerBound) return;
      if (typeof window.removeEventListener === 'function') {
        window.removeEventListener('desktop:easycolab-h3-settings-updated', handleSettingsUpdated);
      }
      settingsListenerBound = false;
    }

    function disposeAll() {
      catalogReqId += 1;
      catalogPromise = null;
      if (wakePollTimer) {
        clearTimeout(wakePollTimer);
        wakePollTimer = null;
      }
      unbindSettingsListener();
      [...sessions.keys()].forEach(dispose);
    }

    function reconcile() {
      [...sessions.values()].forEach(s => { if (!live(s)) dispose(s.id); });
      Object.values(getCanvas().nodes).filter(n => isColabNodeType(n.type)).forEach(mount);
    }

    function graphChanged() {
      sessions.forEach(paint);
    }

    function connected(from, to) {
      const s = sessions.get(from);
      if (s?.job?.result_files?.length && !s.publishing) {
        publish(s, s.job, to).catch(error => feedback(s, error.message, 'error'));
      }
      const targetSession = sessions.get(to);
      const src = getNodeState?.(from);
      if (targetSession && live(targetSession) && (src?.type === 'video' || src?.type === 'audio')) {
        const item = selected(targetSession.node);
        const mode = modeFor(targetSession.node, item);
        if (src.type === 'video' && supportsVideoRef(item) && !(Number(mode?.max_videos || 0) > 0)) {
          const nextMode = preferredVideoMode(item);
          if (nextMode) {
            targetSession.node.parameters.task_mode = nextMode.id;
            renderCatalog(targetSession);
            saveState?.();
            graphChanged();
            return;
          }
        }
        if (src.type === 'audio' && item?.kind === 'video' && item?.supports_audio_ref && !(Number(mode?.max_audios || 0) > 0)) {
          const nextMode = (item.modes || []).find(m => Number(m?.max_audios || 0) > 0);
          if (nextMode) {
            targetSession.node.parameters.task_mode = nextMode.id;
            renderCatalog(targetSession);
            saveState?.();
            graphChanged();
            return;
          }
        }
      }
      graphChanged();
    }

    function getCancelableTasks() {
      const list = [];
      sessions.forEach(s => {
        if (!live(s) || !s.node.jobId || !M.active(s.node.status)) return;
        list.push({
          domain: 'easycolab_h3',
          taskId: s.node.jobId,
          label: selected(s.node)?.short_label || (activeKind(s.node) === 'video' ? 'Colab 视频' : 'Colab 图像'),
          applyReceipt: receipt => {
            if (!live(s)) return;
            s.node.status = receipt?.status || 'canceled';
            s.job = { ...(s.job || {}), ...(receipt || {}), status: s.node.status };
            paint(s);
            saveState();
          }
        });
      });
      return list;
    }

    bindSettingsListener();

    return Object.freeze({
      nodeHtml,
      reconcile,
      dispose,
      disposeAll,
      run,
      graphChanged,
      getCancelableTasks,
      showStatus: id => {
        const s = sessions.get(id);
        if (!s) return;
        if (s.pending) {
          feedback(s, s.notice || '正在上传参考素材并提交任务');
          return;
        }
        if (s.job || s.notice) feedback(s, s.notice || '');
      },
      connections: {
        targets: M.targets,
        policy: M.policy,
        beforeConnectCreated,
        changed: connected,
        removed: graphChanged
      }
    });
  }

  window.DesktopCanvasEasyColabH3 = Object.freeze({ create });
})();
