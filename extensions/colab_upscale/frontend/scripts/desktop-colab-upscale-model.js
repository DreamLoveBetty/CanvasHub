// Pure state, model catalog defaults, parameter normalization, and connection policy
// for the built-in Colab Super-Resolution (`colab_upscale`) node extension.
// Supports Kandinsky ImageSR 2.0 (image), Kandinsky 6.0 VSR 2.0 (video), and ReCaVSR Wan2.2-5B (video).
(function () {
  'use strict';

  const TYPE = 'colab_upscale';
  const WIDTH = 440;
  const MIN_HEIGHT = 360;
  const HEIGHT = 430;

  const MODEL_KINDS = Object.freeze({ IMAGE: 'image', VIDEO: 'video' });
  const INPUT_SOURCE_TYPES = Object.freeze({
    IMAGE: Object.freeze(['image', 'image_group']),
    VIDEO: Object.freeze(['video', 'video_compose']),
  });
  const ALL_INPUT_TYPES = Object.freeze([...INPUT_SOURCE_TYPES.IMAGE, ...INPUT_SOURCE_TYPES.VIDEO]);
  const OUTPUT_TYPES = Object.freeze(['image', 'video']);

  const IMAGE_MODEL_IDS = Object.freeze(['kandinsky_image_sr']);
  const VIDEO_MODEL_IDS = Object.freeze(['kandinsky_video_sr', 'recavsr_upscaler']);

  const FALLBACK_MODELS = Object.freeze({
    image: Object.freeze([
      Object.freeze({
        id: 'kandinsky_image_sr',
        kind: 'image',
        role: 'upscale',
        label: 'Kandinsky ImageSR 2.0 (图像超分 · 2×/4×)',
        short_label: 'Kandinsky ImageSR 2.0',
        summary: '1 步扩散图像超分 · 支持 2× / 4× 放大与 creativity (0~8) 细节控制，支持 BF16 与 INT8 ConvRot',
        default_mode: 'i2i_edit',
        modes: Object.freeze([
          Object.freeze({ id: 'i2i_edit', label: '图像超分', max_images: 1, max_audios: 0, max_videos: 0, requires_media: true }),
        ]),
        defaults: Object.freeze({
          scale: '2x',
          precision: 'bf16',
          creativity: 4,
          kernels: 'fast',
          tile_batch_size: 1,
          seed: 42,
          batch_count: 1,
          auto_sleep: false,
        }),
        scale_options: Object.freeze(['2x', '4x']),
        precision_options: Object.freeze([
          Object.freeze({ value: 'bf16', label: 'BF16 原生画质 (8.6 GB)' }),
          Object.freeze({ value: 'int8', label: 'INT8 ConvRot 快速省显存 (4.9 GB)' }),
        ]),
        supports_creativity: true,
        supports_stitch: false,
        supports_window_frames: false,
        supports_color_fix: false,
      }),
    ]),
    video: Object.freeze([
      Object.freeze({
        id: 'kandinsky_video_sr',
        kind: 'video',
        role: 'upscale',
        label: 'Kandinsky 6.0 VSR 2.0 (视频精修超分 · 2×/2.25×/4×)',
        short_label: 'Kandinsky VSR 2.0',
        summary: '2 步 π-Flow 蒸馏视频精修超分 · 皮肤/毛发微纹理细腻，支持 2× / 2.25× / 4× 与长视频滑窗，保留原音轨',
        default_mode: 'video_upscale',
        modes: Object.freeze([
          Object.freeze({ id: 'video_upscale', label: '视频超分', max_images: 0, max_audios: 0, max_videos: 1, requires_media: true }),
        ]),
        defaults: Object.freeze({
          scale: '2x',
          precision: 'bf16',
          stitch: 'pixels',
          kernels: 'fast',
          window_frames: 121,
          overlap: 0.2,
          fps: 24,
          encoder: 'auto',
          seed: 42,
          batch_count: 1,
          auto_sleep: false,
        }),
        scale_options: Object.freeze(['2x', '2.25x', '4x']),
        precision_options: Object.freeze([
          Object.freeze({ value: 'bf16', label: 'BF16 原生画质' }),
          Object.freeze({ value: 'int8', label: 'INT8 ConvRot 省显存' }),
        ]),
        supports_creativity: false,
        supports_stitch: true,
        supports_window_frames: true,
        supports_color_fix: false,
      }),
      Object.freeze({
        id: 'recavsr_upscaler',
        kind: 'video',
        role: 'upscale',
        label: 'ReCaVSR · Wan2.2-5B (极速流式视频超分 · 1.5×/2×/4×)',
        short_label: 'ReCaVSR 4K',
        summary: 'Wan2.2-5B 1 步流式超分 + FlashDecoder · 4K 极速放大不爆显存，原生透传音轨与帧率',
        default_mode: 'video_upscale',
        modes: Object.freeze([
          Object.freeze({ id: 'video_upscale', label: '极速流式视频超分', max_images: 0, max_audios: 0, max_videos: 1, requires_media: true }),
        ]),
        defaults: Object.freeze({
          scale: '2x',
          precision: 'bf16',
          color_fix: 'none',
          kernels: 'fast',
          encoder: 'auto',
          seed: 42,
          batch_count: 1,
          auto_sleep: false,
        }),
        scale_options: Object.freeze(['1.5x', '2x', '4x']),
        precision_options: Object.freeze([
          Object.freeze({ value: 'bf16', label: 'BF16 满血主干' }),
          Object.freeze({ value: 'int8', label: 'INT8 ConvRot 提速 1.8×' }),
        ]),
        supports_creativity: false,
        supports_stitch: false,
        supports_window_frames: false,
        supports_color_fix: true,
      }),
    ]),
  });

  const ICON = '<svg viewBox="0 0 24 24" class="desk-node-icon" aria-hidden="true"><path d="M15 3h6v6M9 21H3v-6M21 3l-7 7M3 21l7-7"/><path d="M14 14l2 4 4 2-4 2-2 4-2-4-4-2 4-2z" transform="scale(0.55) translate(13 13)"/></svg>';

  const MENU_ITEM = Object.freeze({
    type: TYPE,
    title: 'Colab 超分',
    subtitle: 'Kandinsky SR 2.0 / ReCaVSR · 图/视频',
    keywords: 'colab upscale super resolution kandinsky recavsr 超分 放大 4k 高清',
    icon: ICON,
    paletteGroup: 'enhance',
  });

  const STATUS_LABELS = Object.freeze({
    idle: '未运行',
    submitting: '上传提交',
    queued: '排队中',
    processing: '超分中',
    running: '超分中',
    cancelling: '停止中',
    succeeded: '完成 ✓',
    succeeded_no_telegram: '已出图',
    failed: '失败',
    telegram_failed: 'TG 失败',
    canceled: '已停止',
    cancelled: '已停止',
  });

  const TERMINAL_STATUSES = Object.freeze(['succeeded', 'succeeded_no_telegram', 'failed', 'telegram_failed', 'canceled', 'cancelled']);
  const ACTIVE_STATUSES = Object.freeze(['submitting', 'queued', 'processing', 'running', 'cancelling']);

  const active = status => ACTIVE_STATUSES.includes(String(status || ''));
  const terminal = status => TERMINAL_STATUSES.includes(String(status || ''));
  const normalizeKind = (value, fallback = MODEL_KINDS.IMAGE) => (value === MODEL_KINDS.VIDEO ? MODEL_KINDS.VIDEO : (value === MODEL_KINDS.IMAGE ? MODEL_KINDS.IMAGE : fallback));

  function sourceKindForNode(node) {
    if (!node || typeof node !== 'object') return '';
    if (INPUT_SOURCE_TYPES.VIDEO.includes(node.type)) return MODEL_KINDS.VIDEO;
    if (INPUT_SOURCE_TYPES.IMAGE.includes(node.type)) return MODEL_KINDS.IMAGE;
    return '';
  }

  function listForKind(kind, catalog = FALLBACK_MODELS) {
    const cleanKind = normalizeKind(kind);
    const items = catalog?.[cleanKind];
    if (Array.isArray(items) && items.length) return items;
    return FALLBACK_MODELS[cleanKind] || [];
  }

  function findModel(modelId, catalog = FALLBACK_MODELS) {
    const id = String(modelId || '').trim();
    for (const kind of [MODEL_KINDS.IMAGE, MODEL_KINDS.VIDEO]) {
      const hit = listForKind(kind, catalog).find(item => item.id === id);
      if (hit) return hit;
    }
    for (const kind of [MODEL_KINDS.IMAGE, MODEL_KINDS.VIDEO]) {
      const fallbackHit = FALLBACK_MODELS[kind].find(item => item.id === id);
      if (fallbackHit) return fallbackHit;
    }
    return null;
  }

  function modelKind(modelId, catalog = FALLBACK_MODELS) {
    const spec = findModel(modelId, catalog);
    return spec?.kind === MODEL_KINDS.VIDEO ? MODEL_KINDS.VIDEO : MODEL_KINDS.IMAGE;
  }

  function defaultsForModel(modelId, catalog = FALLBACK_MODELS) {
    const spec = findModel(modelId, catalog) || FALLBACK_MODELS.image[0];
    return { ...(spec.defaults || {}) };
  }

  const clampInt = (val, lo, hi, fallback) => {
    const parsed = Number.parseInt(val, 10);
    if (!Number.isFinite(parsed)) return fallback;
    return Math.min(hi, Math.max(lo, parsed));
  };

  const clampFloat = (val, lo, hi, fallback) => {
    const parsed = Number(val);
    if (!Number.isFinite(parsed)) return fallback;
    return Math.round(Math.min(hi, Math.max(lo, parsed)) * 100) / 100;
  };

  function normalizeParameters(modelId, rawParams = {}, catalog = FALLBACK_MODELS) {
    const spec = findModel(modelId, catalog) || FALLBACK_MODELS.image[0];
    const defaults = spec.defaults || {};
    const src = rawParams && typeof rawParams === 'object' ? rawParams : {};

    const allowedScales = Array.isArray(spec.scale_options) && spec.scale_options.length ? spec.scale_options : ['2x'];
    const rawScale = String(src.scale ?? defaults.scale ?? allowedScales[0]).trim().toLowerCase();
    const scale = allowedScales.includes(rawScale) ? rawScale : String(defaults.scale || allowedScales[0]);

    const rawPrecision = String(src.precision ?? defaults.precision ?? 'bf16').trim().toLowerCase();
    const precision = rawPrecision === 'int8' ? 'int8' : 'bf16';

    const rawKernels = String(src.kernels ?? defaults.kernels ?? 'fast').trim().toLowerCase();
    const kernels = rawKernels === 'exact' ? 'exact' : 'fast';

    const rawSeed = src.seed ?? defaults.seed ?? 42;
    const parsedSeed = Number.parseInt(rawSeed, 10);
    const seed = Number.isFinite(parsedSeed) ? parsedSeed : 42;

    const base = {
      scale,
      precision,
      kernels,
      seed,
      batch_count: 1,
      auto_sleep: Boolean(src.auto_sleep ?? defaults.auto_sleep ?? false),
    };

    if (spec.id === 'kandinsky_image_sr') {
      base.creativity = clampInt(src.creativity, 0, 8, Number.isFinite(defaults.creativity) ? defaults.creativity : 4);
      base.tile_batch_size = clampInt(src.tile_batch_size, 1, 8, Number.isFinite(defaults.tile_batch_size) ? defaults.tile_batch_size : 1);
      return base;
    }

    const rawEncoder = String(src.encoder ?? defaults.encoder ?? 'auto').trim().toLowerCase();
    base.encoder = ['auto', 'hevc nvenc', 'h264 nvenc', 'h264'].includes(rawEncoder) ? rawEncoder : 'auto';

    if (spec.id === 'kandinsky_video_sr') {
      const rawStitch = String(src.stitch ?? defaults.stitch ?? 'pixels').trim().toLowerCase();
      base.stitch = rawStitch === 'latent' ? 'latent' : 'pixels';
      base.window_frames = clampInt(src.window_frames, 41, 361, Number.isFinite(defaults.window_frames) ? defaults.window_frames : 121);
      base.overlap = clampFloat(src.overlap, 0.05, 0.5, Number.isFinite(defaults.overlap) ? defaults.overlap : 0.2);
      base.fps = clampInt(src.fps, 12, 60, Number.isFinite(defaults.fps) ? defaults.fps : 24);
      return base;
    }

    const rawColorFix = String(src.color_fix ?? defaults.color_fix ?? 'none').trim().toLowerCase();
    base.color_fix = ['none', 'adain', 'wavelet'].includes(rawColorFix) ? rawColorFix : 'none';
    return base;
  }

  function resolveModelIdForKind(kind, requestedModelId, preferredVideoModelId = 'kandinsky_video_sr', catalog = FALLBACK_MODELS) {
    const cleanKind = normalizeKind(kind);
    const list = listForKind(cleanKind, catalog);
    if (cleanKind === MODEL_KINDS.IMAGE) {
      const hit = list.find(item => item.id === requestedModelId) || list[0];
      return hit?.id || IMAGE_MODEL_IDS[0];
    }
    const candidate = String(requestedModelId || '').trim();
    const hit = list.find(item => item.id === candidate);
    if (hit) return hit.id;
    const pref = list.find(item => item.id === preferredVideoModelId);
    return pref?.id || list[0]?.id || VIDEO_MODEL_IDS[0];
  }

  function normalize(node) {
    if (!node || typeof node !== 'object') return node;
    node.width = WIDTH;
    node.height = Math.max(MIN_HEIGHT, Number.isFinite(Number(node.height)) ? Number(node.height) : HEIGHT);
    node.title = String(node.title || 'Colab 超分').slice(0, 80);

    const rawLocked = node.lockedKind === MODEL_KINDS.VIDEO ? MODEL_KINDS.VIDEO : (node.lockedKind === MODEL_KINDS.IMAGE ? MODEL_KINDS.IMAGE : '');
    node.lockedKind = rawLocked;

    const initialKind = rawLocked || normalizeKind(node.mediaKind, MODEL_KINDS.IMAGE);
    node.mediaKind = initialKind;
    node.preferredVideoModelId = VIDEO_MODEL_IDS.includes(node.preferredVideoModelId)
      ? node.preferredVideoModelId
      : (VIDEO_MODEL_IDS.includes(node.modelId) ? node.modelId : 'kandinsky_video_sr');

    node.modelId = resolveModelIdForKind(node.mediaKind, node.modelId, node.preferredVideoModelId);
    if (node.mediaKind === MODEL_KINDS.VIDEO && VIDEO_MODEL_IDS.includes(node.modelId)) {
      node.preferredVideoModelId = node.modelId;
    }

    node.parameters = normalizeParameters(node.modelId, node.parameters || {});
    node.telegramEnabled = Boolean(node.telegramEnabled);
    node.jobId = String(node.jobId || '');
    node.status = String(node.status || 'idle');
    node.stage = String(node.stage || '');
    node.progress = Number.isFinite(Number(node.progress)) ? Math.max(0, Math.min(100, Number(node.progress))) : 0;
    node.error = String(node.error || '');
    node.resultTaskId = String(node.resultTaskId || '');
    node.resultKind = node.resultKind === MODEL_KINDS.VIDEO ? MODEL_KINDS.VIDEO : (node.resultKind === MODEL_KINDS.IMAGE ? MODEL_KINDS.IMAGE : '');
    if (!node.resultPayload || typeof node.resultPayload !== 'object') node.resultPayload = null;
    return node;
  }

  function hasDirectedPath(edges, startId, targetId) {
    if (!startId || !targetId) return false;
    if (startId === targetId) return true;
    const list = Array.isArray(edges) ? edges : [];
    const seen = new Set([startId]);
    const queue = [startId];
    while (queue.length) {
      const current = queue.shift();
      for (const edge of list) {
        if (!edge || edge.from !== current) continue;
        if (edge.to === targetId) return true;
        if (edge.to && !seen.has(edge.to)) {
          seen.add(edge.to);
          queue.push(edge.to);
        }
      }
    }
    return false;
  }

  const targets = Object.freeze({
    image: Object.freeze([TYPE]),
    image_group: Object.freeze([TYPE]),
    video: Object.freeze([TYPE]),
    video_compose: Object.freeze([TYPE]),
    [TYPE]: OUTPUT_TYPES,
  });

  function policy(from, to, _options = {}, edges = []) {
    if (!from || !to) return null;
    if (to.type === TYPE) {
      const srcKind = sourceKindForNode(from);
      if (!srcKind) return null;
      if (from.id && to.id && hasDirectedPath(edges, to.id, from.id)) {
        return { reject: '不能形成循环连线' };
      }
      return { inputRole: srcKind, outputRole: srcKind, single: true };
    }
    if (from.type === TYPE) {
      if (!OUTPUT_TYPES.includes(to.type)) return null;
      if (from.id && to.id && hasDirectedPath(edges, to.id, from.id)) {
        return { reject: '不能形成循环连线' };
      }
      const locked = from.lockedKind === MODEL_KINDS.IMAGE || from.lockedKind === MODEL_KINDS.VIDEO
        ? from.lockedKind
        : '';
      if (locked && locked !== to.type) {
        return {
          reject: locked === MODEL_KINDS.IMAGE
            ? '当前已接入图片输入，请连接图片节点输出'
            : '当前已接入视频输入，请连接视频节点输出',
        };
      }
      return { inputRole: to.type, outputRole: to.type, single: true };
    }
    return null;
  }

  const exportsObj = Object.freeze({
    TYPE,
    WIDTH,
    MIN_HEIGHT,
    HEIGHT,
    MODEL_KINDS,
    INPUT_SOURCE_TYPES,
    ALL_INPUT_TYPES,
    OUTPUT_TYPES,
    IMAGE_MODEL_IDS,
    VIDEO_MODEL_IDS,
    FALLBACK_MODELS,
    ICON,
    MENU_ITEM,
    STATUS_LABELS,
    TERMINAL_STATUSES,
    ACTIVE_STATUSES,
    active,
    terminal,
    normalizeKind,
    sourceKindForNode,
    listForKind,
    findModel,
    modelKind,
    defaultsForModel,
    normalizeParameters,
    resolveModelIdForKind,
    normalize,
    hasDirectedPath,
    targets,
    policy,
  });

  window.DesktopColabUpscaleModel = exportsObj;
})();
