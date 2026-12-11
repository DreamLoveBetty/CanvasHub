// Ideogram 4.6 MLX BF16 canvas state schema and connection contract. No DOM or transport.
(function () {
  const TYPE = 'ideogram46';
  const WIDTH = 660;
  const HEIGHT = 400;
  const MIN_STEPS = 4;
  const MAX_STEPS = 30;
  const DEFAULT_STEPS = 12;
  const MAX_REFERENCES = 4;

  const MAGIC_PROMPT_MODES = Object.freeze([
    Object.freeze(['api', '开启 · 画布 LLM API']),
    Object.freeze(['off', '关闭 · 原始提示词']),
  ]);

  const PRESET_RATIOS = Object.freeze(['1:1', '4:5', '5:4', '3:4', '4:3', '2:3', '3:2', '9:16', '16:9']);
  const ASPECT_RATIOS = Object.freeze([...PRESET_RATIOS, 'custom']);

  const clamp = (value, lo, hi, fallback) =>
    Number.isFinite(Number(value)) ? Math.max(lo, Math.min(hi, Number(value))) : fallback;

  const snap16 = (value, fallback = 1024) =>
    Math.max(256, Math.min(2048, Math.round(clamp(value, 256, 2048, fallback) / 16) * 16));

  function dimensionsForRatio(ratio) {
    if (!PRESET_RATIOS.includes(ratio)) return null;
    const [a, b] = ratio.split(':').map(Number);
    const w = snap16(Math.sqrt(1024 ** 2 * a / b));
    const h = snap16(w * b / a);
    return { width: w, height: h };
  }

  function ratioFromDimensions(width, height) {
    return PRESET_RATIOS.find(ratio => {
      const size = dimensionsForRatio(ratio);
      return size && size.width === width && size.height === height;
    }) || PRESET_RATIOS.find(ratio => {
      const [a, b] = ratio.split(':').map(Number);
      return Math.abs(width / height - a / b) < 0.015;
    }) || 'custom';
  }

  const active = status => ['submitting', 'queued', 'processing', 'running'].includes(String(status || ''));

  function outputPosition(source, previous = null) {
    return { x: source.x + source.width + 100, y: previous ? previous.y + previous.height + 40 : source.y };
  }

  function normalize(node) {
    if (!node || node.type !== TYPE) return node;
    node.width = WIDTH;
    node.height = HEIGHT;
    node.mode = ['text', 'edit'].includes(node.mode) ? node.mode : 'text';
    node.magicPromptMode = ['api', 'off'].includes(node.magicPromptMode) ? node.magicPromptMode : 'api';

    const dims = dimensionsForRatio(node.ratio);
    node.imageWidth = snap16(node.imageWidth, dims?.width || 1024);
    node.imageHeight = snap16(node.imageHeight, dims?.height || 1024);
    node.ratio = PRESET_RATIOS.includes(node.ratio) && dims && dims.width === node.imageWidth && dims.height === node.imageHeight
      ? node.ratio
      : ratioFromDimensions(node.imageWidth, node.imageHeight);

    node.steps = Math.round(clamp(node.steps, MIN_STEPS, MAX_STEPS, DEFAULT_STEPS));
    node.imageCount = Math.round(clamp(node.imageCount, 1, 4, 1));
    node.seed = node.seed === null || node.seed === undefined
      ? ''
      : String(node.seed).replace(/[^0-9]/g, '').slice(0, 10);
    node.snapback = node.snapback !== false;
    node.telegramEnabled = node.telegramEnabled === true;
    node.referenceOrder = [...new Set(
      (Array.isArray(node.referenceOrder) ? node.referenceOrder : [])
        .filter(id => typeof id === 'string' && id.length < 300)
    )];
    node.jobId = /^ideogram46_[a-f0-9]{32}$/.test(String(node.jobId || '')) ? node.jobId : '';
    node.resultJobId = String(node.resultJobId || '');
    node.status = String(node.status || 'idle');
    return node;
  }

  const targets = Object.freeze({
    text: Object.freeze([TYPE]),
    image: Object.freeze([TYPE]),
    image_group: Object.freeze([TYPE]),
    layout: Object.freeze([TYPE]),
    pose: Object.freeze([TYPE]),
    [TYPE]: Object.freeze(['image']),
  });

  function policy(from, to) {
    if (!targets[from?.type]?.includes(to?.type)) return null;
    if (from.type === TYPE && to.type === 'image') {
      return { inputRole: 'image', outputRole: 'image', single: false, replaceAllInputs: true };
    }
    return {
      inputRole: from.type === 'text' ? 'prompt' : 'image',
      outputRole: from.type === 'text' ? 'prompt' : 'image',
      single: false,
    };
  }

  function imageInputIds(node, canvas) {
    return [...new Set(
      (canvas?.edges || [])
        .filter(edge => edge.to === node.id && policy(canvas?.nodes?.[edge.from], node)?.inputRole === 'image')
        .map(edge => edge.from)
    )];
  }

  const missingInputIds = (node, canvas, refs) =>
    imageInputIds(node, canvas).filter(id => !refs.some(ref => ref.sourceNodeId === id || ref.imageGroupId === id));

  const resolveMode = (node, canvas) => (imageInputIds(node, canvas).length ? 'edit' : 'text');

  const ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.65"><rect x="3.5" y="4.5" width="17" height="15" rx="3"/><path d="M8 9h8M12 9v6M8 15h8"/></svg>';
  const MENU_ITEM = Object.freeze({
    type: TYPE,
    title: 'Ideogram 4.6 · MLX',
    subtitle: '本地 BF16 · 排版/编辑',
    paletteGroup: 'image',
    icon: ICON,
  });

  window.DesktopIdeogram46Model = Object.freeze({
    TYPE,
    WIDTH,
    HEIGHT,
    MIN_STEPS,
    MAX_STEPS,
    DEFAULT_STEPS,
    MAX_REFERENCES,
    MAGIC_PROMPT_MODES,
    PRESET_RATIOS,
    ASPECT_RATIOS,
    ICON,
    MENU_ITEM,
    snap16,
    dimensionsForRatio,
    ratioFromDimensions,
    active,
    outputPosition,
    normalize,
    targets,
    policy,
    imageInputIds,
    missingInputIds,
    resolveMode,
  });
})();
