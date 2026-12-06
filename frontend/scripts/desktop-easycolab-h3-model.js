// Independent Google Colab compute node schema and connection contract. No transport or DOM.
(function () {
  const TYPE = 'easycolab_h3';
  const LEGACY_TYPES = Object.freeze(['easycolab_h3_image', 'easycolab_h3_video']);
  const TYPES = Object.freeze([TYPE]);
  const ALL_TYPES = Object.freeze([TYPE, ...LEGACY_TYPES]);
  const DEFAULT_MODEL_ID = Object.freeze({
    easycolab_h3: 'minimax_h3_image',
    easycolab_h3_image: 'minimax_h3_image',
    easycolab_h3_video: 'minimax_h3_10eros_max'
  });
  const MODEL_KINDS = Object.freeze({
    minimax_h3_image: 'image',
    minimax_h3_10eros_max: 'video',
    minimax_h3_ref2va_tara: 'video',
    minimax_h3_sulphur3: 'video',
    minimax_h3_sulphur3_pih3: 'video',
    minimax_h3_triprism: 'video',
    minimax_h3: 'video'
  });
  const VIDEO_REF_MODELS = new Set([
    'minimax_h3_ref2va_tara',
    'minimax_h3_10eros_max',
    'minimax_h3_triprism'
  ]);
  const supportsVideoRefModel = modelId => VIDEO_REF_MODELS.has(String(modelId || ''));
  const isType = type => ALL_TYPES.includes(type);
  const active = status => ['submitting', 'queued', 'processing', 'running'].includes(status);

  function migrateNode(node) {
    if (node && typeof node === 'object' && LEGACY_TYPES.includes(node.type)) {
      if (!node.modelId) node.modelId = DEFAULT_MODEL_ID[node.type] || DEFAULT_MODEL_ID[TYPE];
      node.type = TYPE;
    }
    return node;
  }

  function modelKind(node) {
    const id = String(node?.modelId || '');
    if (MODEL_KINDS[id]) return MODEL_KINDS[id];
    return node?.type === 'easycolab_h3_video' ? 'video' : 'image';
  }

  function snapFrames(value) {
    const raw = Number(value);
    const clamped = Math.max(22, Math.min(362, Number.isFinite(raw) ? Math.round(raw) : 124));
    const k = Math.max(1, Math.min(21, Math.round((clamped - 5) / 17)));
    return 17 * k + 5;
  }

  function normalize(node) {
    migrateNode(node);
    if (!TYPES.includes(node?.type)) return node;
    node.width = 680;
    node.modelId = String(node.modelId || DEFAULT_MODEL_ID[TYPE] || 'minimax_h3_image');
    const isVideo = modelKind(node) === 'video';
    node.height = Math.max(isVideo ? 640 : 440, Number(node.height) || (isVideo ? 800 : 480));
    node.parameters = node.parameters && typeof node.parameters === 'object' && !Array.isArray(node.parameters)
      ? node.parameters
      : {};
    node.telegramEnabled = node.telegramEnabled === true;
    node.jobId = /^easycolab_h3_[a-f0-9]{32}$/.test(node.jobId || '') ? node.jobId : '';
    node.resultJobId = String(node.resultJobId || '');
    node.status = String(node.status || 'idle');
    return node;
  }

  const targets = Object.freeze({
    text: TYPES,
    image: TYPES,
    image_group: TYPES,
    video: TYPES,
    audio: TYPES,
    [TYPE]: ['image', 'video']
  });

  function policy(from, to, _options, edges = []) {
    const fromType = isType(from?.type) ? TYPE : from?.type;
    const toType = isType(to?.type) ? TYPE : to?.type;
    if (!targets[fromType]?.includes(toType)) return null;
    if (
      Array.isArray(edges)
      && from?.id
      && to?.id
      && edges.some(edge => edge.from === to.id && edge.to === from.id)
    ) {
      return { reject: '不能在同一媒体节点与 Colab 节点之间形成双向循环连线。' };
    }
    if (fromType === 'video') {
      if (!to?.modelId) {
        return { inputRole: 'video', outputRole: 'video', single: true, replaceAllInputs: false };
      }
      if (modelKind(to) !== 'video') {
        return { reject: '当前 Colab 图像模型不支持参考视频输入，请切换为 Ref2VA · TARA、10Eros-Max 或 TriPRISM 后再连线。' };
      }
      if (!supportsVideoRefModel(to.modelId)) {
        return { reject: '当前视频模型不支持参考视频 (<Video 1>)，请切换为 Ref2VA · TARA、10Eros-Max 或 TriPRISM 后再连线。' };
      }
      return { inputRole: 'video', outputRole: 'video', single: true, replaceAllInputs: false };
    }
    if (fromType === 'audio') {
      if (!to?.modelId) {
        return { inputRole: 'audio', outputRole: 'audio', single: true, replaceAllInputs: false };
      }
      if (modelKind(to) !== 'video') {
        return { reject: '当前 Colab 图像模型不支持声纹音频输入，请切换为视频模型后再连线。' };
      }
      return { inputRole: 'audio', outputRole: 'audio', single: true, replaceAllInputs: false };
    }
    if (fromType === TYPE) {
      const outKind = modelKind(from);
      if (toType !== outKind) {
        return {
          reject: outKind === 'video'
            ? '当前 Colab 视频模型仅可输出到视频节点。'
            : '当前 Colab 图像模型仅可输出到图片节点。'
        };
      }
      return { inputRole: outKind, outputRole: outKind, single: false, replaceAllInputs: true };
    }
    const role = fromType === 'text' ? 'prompt' : 'image';
    return {
      inputRole: role,
      outputRole: role,
      single: false,
      replaceAllInputs: false
    };
  }

  const ICON_CLOUD = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M6.5 19h10.75a4.25 4.25 0 0 0 .5-8.47A5.5 5.5 0 0 0 7.1 8.85 4 4 0 0 0 6.5 19Z"/><path d="m13 11.5-2.5 3.2h2l-.5 2.8 2.5-3.2h-2z"/></svg>';
  const ICON_IMAGE = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><rect x="3" y="4" width="18" height="16" rx="3"/><circle cx="8.5" cy="9.5" r="1.5"/><path d="m4 17 5-5 3 3 3-4 5 6"/></svg>';
  const ICON_VIDEO = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><rect x="3" y="4" width="18" height="16" rx="3"/><path d="m10 9 5 3-5 3z"/></svg>';

  const MENU_ITEMS = Object.freeze([
    {
      type: TYPE,
      title: 'Colab 云端节点',
      subtitle: 'Google Colab · 图像 / 视频模型',
      icon: ICON_CLOUD
    }
  ]);

  window.DesktopEasyColabH3Model = Object.freeze({
    TYPE,
    LEGACY_TYPES,
    TYPES,
    ALL_TYPES,
    DEFAULT_MODEL_ID,
    MODEL_KINDS,
    MENU_ITEMS,
    ICON_CLOUD,
    ICON_IMAGE,
    ICON_VIDEO,
    isType,
    migrateNode,
    modelKind,
    snapFrames,
    normalize,
    active,
    targets,
    policy,
    VIDEO_REF_MODELS,
    supportsVideoRefModel
  });
})();
