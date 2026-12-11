// Settings-center card for Ideogram 4.6 MLX BF16: venv readiness, local weights binding, and resident unload.
(function () {
  function create({ api, escapeHtml: esc, rerender, notify } = {}) {
    const state = {
      loaded: false,
      loading: false,
      busy: false,
      data: null,
      modelDirInput: '',
      tokenizerDirInput: '',
    };
    const tell = (message, tone = 'info') => notify?.(message, tone);

    const gib = bytes => `${((Number(bytes) || 0) / 1024 ** 3).toFixed(2)} GiB`;

    async function refresh(force = false) {
      if (state.loading) return;
      state.loading = true;
      try {
        state.data = await api.status(force);
        state.loaded = true;
      } finally {
        state.loading = false;
        rerender?.();
      }
    }

    const card = (body, ok) => (
      `<section class="desk-settings-card ${ok ? 'is-ok' : 'is-warn'} desk-moss-tools desk-ideogram46-tools" data-ideogram46-tools>`
      + '<header><span class="desk-settings-dot" aria-hidden="true"></span><h3>Ideogram 4.6（MLX BF16）</h3></header>'
      + `<div class="desk-settings-card__body">${body}</div></section>`
    );

    const row = (label, value) => (
      `<div class="desk-moss-tools__row"><span>${esc(label)}</span><strong title="${esc(value)}">${esc(value)}</strong></div>`
    );

    function filesHtml(files) {
      if (!files || typeof files !== 'object') return '';
      const order = ['dit', 'text_encoder', 'vae', 'tokenizer'];
      return '<div class="desk-ideogram46-tools__files">' + order.map(key => {
        const item = files[key];
        if (!item) return '';
        const badge = item.exists ? `就绪 · ${gib(item.bytes)}` : '缺失';
        return `<div class="desk-ideogram46-tools__file ${item.exists ? 'is-ok' : 'is-missing'}"><span>${esc(item.label || key)}</span><em>${esc(item.filename || '')}</em><strong>${esc(badge)}</strong></div>`;
      }).join('') + '</div>';
    }

    function render() {
      if (!state.loaded) {
        return card(`<div class="desk-settings-empty">${state.loading ? '正在读取 Ideogram 4.6 MLX 状态…' : '打开页面后读取 Ideogram 4.6 状态。'}</div>`, false);
      }
      const data = state.data || {};
      const pkgs = data.packages || {};
      const llm = data.llm_config || {};
      const envSummary = data.environment_ready
        ? `${data.python_label || 'Python'} · MLX ${pkgs.mlx || '?'} · Transformers ${pkgs.transformers || '?'}`
        : (data.reasons?.[0] || '环境未就绪');
      const llmSummary = [llm.provider || 'default', llm.model || '默认模型'].filter(Boolean).join(' · ');
      const stateText = data.ready
        ? (data.warm ? '已就绪 · 模型热驻留中' : '已就绪')
        : '未就绪';

      return card(
        '<div class="desk-moss-tools__rows">'
        + row('引擎 / 精度', 'Ideogram 4.6-dev · MLX BF16（官方 12 步）')
        + row('运行状态', stateText)
        + row('共享 .venv', envSummary)
        + row('Magic Prompt', `画布 LLM API（${llmSummary}）`)
        + row('权重来源', `${data.model_dir_label || '未配置'}（合计 ${gib(data.total_bytes)}）`)
        + '</div>'
        + filesHtml(data.files)
        + (data.reasons || []).map(reason => `<p class="desk-settings-form__hint">${esc(reason)}</p>`).join('')
        + '<div class="desk-ideogram46-tools__form">'
        + `<label><span>本地权重根目录</span><input type="text" class="desk-input" placeholder="/path/to/Ideogram-4.6-dev-Comfy" value="${esc(state.modelDirInput)}" data-ideogram46-model-dir ${state.busy ? 'disabled' : ''}></label>`
        + `<label><span>分词器目录（可选）</span><input type="text" class="desk-input" placeholder="留空自动探测 tokenizer/" value="${esc(state.tokenizerDirInput)}" data-ideogram46-tokenizer-dir ${state.busy ? 'disabled' : ''}></label>`
        + '</div>'
        + '<div class="desk-settings-form__actions">'
        + `<button type="button" class="${data.ready ? '' : 'is-primary'}" data-ideogram46-bind ${state.busy ? 'disabled' : ''}>绑定权重目录</button>`
        + `<button type="button" data-ideogram46-refresh ${state.busy || state.loading ? 'disabled' : ''}>重新检查</button>`
        + `<button type="button" data-ideogram46-unload ${state.busy || !data.warm ? 'disabled' : ''}>释放常驻显存</button>`
        + '</div>'
        + '<p class="desk-settings-form__hint">复用画布共享主 .venv 运行生图 worker（零额外装包）；Magic Prompt 直接走画布现有 LLM API 链路，在申请本地 GPU 锁前执行。</p>',
        Boolean(data.ready)
      );
    }

    function handleInput(event) {
      const modelInput = event.target?.closest?.('[data-ideogram46-model-dir]');
      if (modelInput) {
        state.modelDirInput = modelInput.value;
        return true;
      }
      const tokInput = event.target?.closest?.('[data-ideogram46-tokenizer-dir]');
      if (tokInput) {
        state.tokenizerDirInput = tokInput.value;
        return true;
      }
      return false;
    }

    async function doBind() {
      const modelDir = String(state.modelDirInput || '').trim();
      if (!modelDir) {
        tell('请输入本地权重根目录路径', 'error');
        return;
      }
      state.busy = true;
      rerender?.();
      try {
        const res = await api.bindModels({
          model_dir: modelDir,
          tokenizer_dir: String(state.tokenizerDirInput || '').trim(),
        });
        if (res.status) state.data = res.status;
        else await refresh(true);
        window.dispatchEvent(new CustomEvent('ideogram46-status-changed'));
        tell('Ideogram 4.6 权重目录已绑定并校验通过。', 'success');
      } finally {
        state.busy = false;
        rerender?.();
      }
    }

    async function doUnload() {
      state.busy = true;
      rerender?.();
      try {
        const res = await api.unload();
        if (res.status) state.data = res.status;
        else await refresh(true);
        window.dispatchEvent(new CustomEvent('ideogram46-status-changed'));
        tell('已释放 Ideogram 4.6 常驻 worker 内存。', 'success');
      } finally {
        state.busy = false;
        rerender?.();
      }
    }

    function handleClick(event) {
      if (event.target?.closest?.('[data-ideogram46-bind]')) {
        event.preventDefault();
        if (!state.busy) doBind().catch(err => tell(err?.message || '绑定失败', 'error'));
        return true;
      }
      if (event.target?.closest?.('[data-ideogram46-refresh]')) {
        event.preventDefault();
        if (!state.busy && !state.loading) {
          refresh(true)
            .then(() => window.dispatchEvent(new CustomEvent('ideogram46-status-changed')))
            .catch(err => tell(err?.message || '检查失败', 'error'));
        }
        return true;
      }
      if (event.target?.closest?.('[data-ideogram46-unload]')) {
        event.preventDefault();
        if (!state.busy) doUnload().catch(err => tell(err?.message || '释放显存失败', 'error'));
        return true;
      }
      return false;
    }

    return Object.freeze({
      render,
      handleClick,
      handleInput,
      refresh: () => refresh(true),
      activate: () => refresh(false),
      deactivate: () => {},
    });
  }

  window.DesktopIdeogram46Tools = Object.freeze({ create });
})();
