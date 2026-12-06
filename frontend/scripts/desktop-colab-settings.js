// Google Colab direct runtime settings card controller. Credentials remain server-side.
(function () {
  function create({ api, h3Api, renderCard, escapeHtml, onRender, onRuntimeChanged, notify }) {
    const esc = escapeHtml;
    let status = null;
    let h3Catalog = null;
    let busy = false;
    let message = '';
    let tone = 'info';
    let oauth = null;
    let logsOpen = false;
    let logsFollowBottom = true;
    let savedLogsScrollTop = 0;
    let manualOpen = false;
    let manualTouched = false;
    let pollTimer = null;
    let pollEpoch = 0;
    let refreshSeq = 0;
    let catalogSeq = 0;
    let oauthReqId = 0;
    let prevWaking = false;
    let prevModelWorking = false;
    let modelPollUntil = 0;
    let activeModelOp = null;
    let modelNotice = null;

    function flattenCatalogModels(raw) {
      if (Array.isArray(raw)) return raw;
      if (raw && typeof raw === 'object') {
        return [...(Array.isArray(raw.video) ? raw.video : []), ...(Array.isArray(raw.image) ? raw.image : [])];
      }
      return [];
    }

    function allCatalogModels(catalogData) {
      const seen = new Set();
      const merged = [
        ...flattenCatalogModels(catalogData?.models),
        ...flattenCatalogModels(catalogData?.upscale_models),
      ];
      return merged.filter(item => {
        const id = String(item?.id || '');
        if (!id || seen.has(id)) return false;
        seen.add(id);
        return true;
      });
    }

    function modelLabelById(id) {
      if (!id) return '';
      const item = allCatalogModels(h3Catalog).find(m => m?.id === id);
      return String(item?.short_label || item?.label || id);
    }

    function looksLikeErrorMessage(text) {
      return /(失败|出错|错误|异常|超时|不足|error|failed|exception|denied|rejected)/i.test(String(text || ''));
    }

    function buildModelOutcome(op, catalogData) {
      const gpu = catalogData?.gpu || {};
      const loadedIds = Array.isArray(catalogData?.loaded_model_ids) ? catalogData.loaded_model_ids : [];
      const modelId = String(op?.modelId || gpu.active_model_id || '');
      const label = op?.label || modelLabelById(modelId) || '云端模型';
      const ms = (modelId && catalogData?.model_states?.[modelId]) || null;
      const rawMsg = String(gpu.task_message || '').trim();

      if (op?.type === 'load' || (!op?.type && modelId && loadedIds.includes(modelId))) {
        if (modelId && loadedIds.includes(modelId)) {
          const vramNote = gpu.vram_total_gb
            ? `（剩余显存 ${Number(gpu.vram_free_gb || 0).toFixed(1)} GB）`
            : '';
          return { tone: 'success', text: `${label} 已加载到显存${vramNote}` };
        }
        const detail = rawMsg && !/^(就绪|加载中|正在)/i.test(rawMsg) ? rawMsg : '';
        return { tone: 'error', text: detail || `${label} 加载显存失败` };
      }

      const dl = Number(ms?.downloaded_count || 0);
      const total = Number(ms?.total_count || 0);
      const allDl = Boolean(ms?.all_downloaded) || (total > 0 && dl >= total);
      if (allDl && !looksLikeErrorMessage(rawMsg)) {
        return {
          tone: 'success',
          text: `${label} 权重已下载完成${total > 0 ? `（${dl}/${total}）` : ''}，可点击「加载显存」`
        };
      }
      const detail = rawMsg && !/^(就绪|下载中|正在)/i.test(rawMsg) ? rawMsg : '';
      return {
        tone: 'error',
        text: detail || `${label} 权重下载未完成${total > 0 ? `（${dl}/${total}）` : ''}`
      };
    }

    function clearPollTimer() {
      if (pollTimer) {
        clearTimeout(pollTimer);
        pollTimer = null;
      }
    }

    function stopPolling() {
      pollEpoch += 1;
      clearPollTimer();
    }

    function schedulePolling(fast = false, expectedEpoch = pollEpoch) {
      if (expectedEpoch !== pollEpoch) return;
      clearPollTimer();
      const scheduledEpoch = pollEpoch;
      pollTimer = setTimeout(() => {
        pollTimer = null;
        if (scheduledEpoch !== pollEpoch) return;
        void refresh(false, { silent: true, expectedEpoch: scheduledEpoch });
      }, fast ? 1500 : 2500);
    }

    function formatIdleSeconds(seconds) {
      if (seconds == null || !Number.isFinite(Number(seconds))) return '';
      const total = Math.max(0, Math.round(Number(seconds)));
      const mins = Math.floor(total / 60);
      const secs = total % 60;
      if (mins >= 1) return `${mins} 分后闲置释放`;
      return `${secs} 秒后闲置释放`;
    }

    function stateBadge(data) {
      const state = data?.state || 'sleeping';
      if (state === 'waking') return { label: '唤醒中', cls: 'is-working' };
      if (state === 'connected') return { label: '已直连', cls: 'is-ok' };
      if (state === 'running_detached') return { label: '云端运行中·未连', cls: 'is-warn' };
      if (state === 'sdk_missing') return { label: '缺少 SDK', cls: 'is-warn' };
      if (state === 'unauthenticated') return { label: '未绑定账号', cls: 'is-warn' };
      return { label: '已休眠', cls: '' };
    }

    function renderAccountRow(account) {
      const email = String(account?.email || '');
      const ok = account?.status_ok !== false;
      const active = Boolean(account?.is_active);
      const vms = Number(account?.active_assignments || 0);
      const accels = Array.isArray(account?.accelerators) && account.accelerators.length
        ? account.accelerators.join(', ')
        : '';
      const bal = account?.paid_balance != null ? `${Number(account.paid_balance).toFixed(2)} CU` : '余额待查';
      const rate = account?.burn_rate_hourly != null ? `${Number(account.burn_rate_hourly).toFixed(2)} CU/h` : '';
      const meta = [
        active ? '当前主账号' : '',
        bal,
        vms > 0 ? `${vms} 台实例${accels ? ` (${accels})` : ''}` : '无活跃实例',
        rate
      ].filter(Boolean).join(' · ');

      return `
        <div class="desk-settings-account ${ok ? 'is-ok' : 'is-warn'} ${active ? 'is-selected' : ''}">
          <div class="desk-settings-account__main">
            <strong title="${esc(email)}">${esc(email)}</strong>
            <span>${esc(active ? '当前' : (ok ? '就绪' : '异常'))}</span>
          </div>
          <div class="desk-settings-account__meta" title="${esc(meta)}">${esc(meta)}</div>
          ${account?.error ? `<div class="desk-settings-account__error">${esc(account.error)}</div>` : ''}
          <div class="desk-settings-account__actions">
            <button type="button" data-colab-action="account-switch" data-colab-email="${esc(email)}" ${active || busy ? 'disabled' : ''}>设为当前</button>
            <button type="button" data-colab-action="account-delete" data-colab-email="${esc(email)}" ${busy ? 'disabled' : ''}>解绑</button>
          </div>
        </div>
      `;
    }

    function renderModelRow(model, modelStates, loadedIds, modelWorking, gpu) {
      const id = String(model?.id || '');
      const ms = modelStates?.[id] || {};
      const unregistered = ms.cloud_registered === false;
      const dl = Number(ms.downloaded_count || 0);
      const total = Number(ms.total_count || 0);
      const allDl = !unregistered && (Boolean(ms.all_downloaded) || (total > 0 && dl >= total));
      const loaded = loadedIds.includes(id) || Boolean(ms.model_loaded);
      const needsDl = unregistered || (total > 0 && !allDl);
      const isDownloading = Boolean(gpu?.is_downloading);
      const isLoading = Boolean(gpu?.is_loading_vram);
      const targetModelId = String(activeModelOp?.modelId || gpu?.active_model_id || '');
      const isCurrentTarget = Boolean(targetModelId && targetModelId === id);
      const kindLabel = model?.role === 'upscale'
        ? (model?.kind === 'video' ? '视频超分' : '图像超分')
        : (model?.kind === 'video' ? '视频' : '图像');
      const statusBadge = loaded
        ? '显存已加载'
        : (unregistered ? '待注册下载' : (needsDl ? `未下载 (${dl}/${total})` : (total > 0 ? `已下载 (${dl}/${total})` : '权重待确认')));
      const rowCls = loaded ? 'is-ok' : (needsDl ? 'is-warn' : '');
      const metaParts = [
        model?.repo_id || '',
        total > 0 ? `权重 ${dl}/${total}` : '',
        unregistered ? '请先点击上方「无损探测恢复」热更新云端扩展' : '',
        model?.summary || ''
      ].filter(Boolean);
      let actionHtml = '';
      if (loaded) {
        actionHtml = `<button type="button" data-colab-action="model-unload" data-colab-model-id="${esc(id)}" ${busy || modelWorking ? 'disabled' : ''}>卸载显存</button>`;
      } else if (needsDl) {
        const label = isDownloading && (isCurrentTarget || !targetModelId) ? '下载中…' : '下载权重';
        actionHtml = `<button type="button" class="is-primary" data-colab-action="model-download" data-colab-model-id="${esc(id)}" ${busy || modelWorking ? 'disabled' : ''}>${label}</button>`;
      } else {
        const label = isLoading && (isCurrentTarget || !targetModelId) ? '加载中…' : '加载显存';
        actionHtml = `<button type="button" class="is-primary" data-colab-action="model-load" data-colab-model-id="${esc(id)}" ${busy || modelWorking ? 'disabled' : ''}>${label}</button>`;
      }

      return `
        <div class="desk-colab-model-row ${rowCls}" data-colab-model-row="${esc(id)}">
          <div class="desk-colab-model-row__info">
            <div class="desk-colab-model-row__main">
              <strong>${esc(model?.short_label || model?.label || id)}</strong>
              <span class="desk-colab-model-row__kind">${esc(kindLabel)}</span>
              <span class="desk-colab-model-row__badge">${esc(statusBadge)}</span>
            </div>
            <div class="desk-colab-model-row__meta" title="${esc(metaParts.join(' · '))}">${esc(metaParts.join(' · '))}</div>
          </div>
          <div class="desk-settings-form__actions desk-settings-form__actions--compact desk-colab-model-row__actions">
            ${actionHtml}
          </div>
        </div>
      `;
    }

    function renderModelsSection(isConnected) {
      const models = allCatalogModels(h3Catalog);
      if (!isConnected || !h3Catalog?.connected || !models.length) return '';
      const gpu = h3Catalog.gpu || {};
      const modelStates = h3Catalog.model_states || {};
      const loadedIds = Array.isArray(h3Catalog.loaded_model_ids) ? h3Catalog.loaded_model_ids : [];
      const isDownloading = Boolean(gpu.is_downloading);
      const isLoading = Boolean(gpu.is_loading_vram);
      const modelWorking = isDownloading || isLoading;
      const rawProg = Number(gpu.task_progress);
      const pct = Number.isFinite(rawProg) && rawProg > 0
        ? Math.min(99, Math.max(1, Math.round(rawProg * 100)))
        : 0;
      const progMsg = gpu.task_message || (isDownloading ? '正在云端下载模型权重…' : '正在加载模型到云端显存…');
      const vramChip = gpu.vram_total_gb
        ? `<span>显存 ${Number(gpu.vram_free_gb || 0).toFixed(1)}/${Number(gpu.vram_total_gb).toFixed(0)} GB 可用</span>`
        : '';
      const ramChip = gpu.ram_total_gb
        ? `<span>内存 ${Number(gpu.ram_free_gb || 0).toFixed(1)}/${Number(gpu.ram_total_gb).toFixed(0)} GB 可用</span>`
        : '';
      const diskChip = gpu.disk_total_gb
        ? `<span>磁盘 ${Number(gpu.disk_free_gb || 0).toFixed(1)}/${Number(gpu.disk_total_gb).toFixed(0)} GB 可用</span>`
        : '';

      let inlineStatusText = '';
      let inlineStatusTone = 'working';
      if (modelWorking) {
        inlineStatusText = `${pct ? `${pct}% · ` : ''}${progMsg}`;
        inlineStatusTone = 'working';
      } else if (modelNotice?.text) {
        inlineStatusText = modelNotice.text;
        inlineStatusTone = modelNotice.tone || 'info';
      } else if (looksLikeErrorMessage(gpu.task_message)) {
        inlineStatusText = String(gpu.task_message || '').trim();
        inlineStatusTone = 'error';
      }

      return `
        <div class="desk-colab-models" data-colab-models-box>
          <div class="desk-colab-models__head">
            <div class="desk-colab-models__title-wrap">
              <strong class="desk-colab-models__title">云端模型权重与显存</strong>
              <div class="desk-settings-pool-summary">
                ${vramChip}
                ${ramChip}
                ${diskChip}
                <span class="${loadedIds.length ? 'is-ok' : ''}">已加载 ${loadedIds.length}</span>
              </div>
            </div>
            <div class="desk-colab-models__bar">
              ${inlineStatusText
                ? `<div class="desk-settings-pool-activity desk-colab-models__status is-${esc(inlineStatusTone)}" data-colab-model-progress role="status" aria-live="polite" title="${esc(inlineStatusText)}"><span class="desk-colab-models__status-text">${esc(inlineStatusText)}</span></div>`
                : ''}
              <div class="desk-settings-form__actions desk-settings-form__actions--compact desk-colab-models__actions">
                <button type="button" data-colab-action="models-refresh" ${busy ? 'disabled' : ''}>刷新模型</button>
                ${loadedIds.length
                  ? `<button type="button" data-colab-action="model-unload-all" ${busy || modelWorking ? 'disabled' : ''}>清空显存</button>`
                  : ''}
              </div>
            </div>
          </div>
          <div class="desk-colab-models__list">
            ${models.map(model => renderModelRow(model, modelStates, loadedIds, modelWorking, gpu)).join('')}
          </div>
        </div>
      `;
    }

    function render(prefHtml = '', manualHtml = '', easycolabConfig = {}) {
      const data = status || {};
      const sdk = data.sdk || { available: true };
      const accounts = Array.isArray(data.accounts) ? data.accounts : [];
      const runtime = data.runtime || {};
      const wake = data.wake || {};
      const badge = stateBadge(data);
      const waking = Boolean(wake.waking);
      const isConnected = Boolean(runtime.active || easycolabConfig?.managed_connected);
      const canRecover = !isConnected && data.state === 'running_detached';
      const hasActiveVm = isConnected || Number(data.total_active_vms || 0) > 0;
      const showManualDefault = manualTouched
        ? manualOpen
        : Boolean(easycolabConfig?.base_url || easycolabConfig?.password_configured || easycolabConfig?.session_detected);

      const gpuBadge = runtime.gpu || (accounts.find(a => a.is_active)?.accelerators?.[0] || '');
      const totalBal = accounts.length ? `${Number(data.total_paid_balance || 0).toFixed(2)} CU` : '0.00 CU';
      const totalRate = `${Number(data.total_burn_rate_hourly || 0).toFixed(2)} CU/h`;
      const idleLabel = formatIdleSeconds(runtime.idle_remaining_seconds);
      const logs = Array.isArray(wake.logs) ? wake.logs : [];

      const feedbackText = (!waking && wake.error)
        ? wake.error
        : (waking ? (wake.message || message || '正在唤醒 Colab GPU…') : message);
      const feedbackTone = (tone === 'error' || (!waking && wake.error))
        ? 'error'
        : (waking ? 'working' : (tone === 'success' ? 'success' : 'info'));

      const sdkWarning = sdk.available === false
        ? `<div class="desk-settings-pool-activity is-error" role="status">未检测到 google-colab-cli：${esc(sdk.install_hint || '')}</div>`
        : '';

      const oauthBox = oauth ? `
        <div class="desk-colab-oauth">
          <div class="desk-settings-pool-toolbar">
            <a href="${esc(oauth.authorize_url)}" target="_blank" rel="noopener noreferrer">打开 Google 授权页</a>
            <span>完成后复制页面显示的授权码粘贴到下方</span>
          </div>
          <div class="desk-colab-oauth__row">
            <input type="text" class="desk-input" data-colab-oauth-code autocomplete="off" spellcheck="false" placeholder="粘贴 Google 授权码或回调 URL">
            <div class="desk-settings-form__actions">
              <button type="button" class="is-primary" data-colab-action="oauth-finish" ${busy ? 'disabled' : ''}>完成绑定</button>
              <button type="button" data-colab-action="oauth-cancel" ${busy ? 'disabled' : ''}>取消</button>
            </div>
          </div>
        </div>
      ` : '';

      const logsBox = logsOpen && logs.length ? `
        <div class="desk-colab-logs" data-colab-logs-box>
          <pre>${esc(logs.join('\n'))}</pre>
        </div>
      ` : '';

      const cardBody = `
        <div class="desk-settings-form desk-colab-panel" data-colab-panel aria-busy="${busy}">
          <p class="desk-settings-form__hint">直连 Colab GPU，自动部署推理并按闲置超时释放。</p>
          ${sdkWarning}
          <div class="desk-settings-pool-toolbar">
            <div class="desk-settings-pool-summary">
              <span class="${esc(badge.cls)}">${esc(badge.label)}</span>
              ${gpuBadge ? `<span>GPU ${esc(gpuBadge)}</span>` : ''}
              <span>账号 ${accounts.length}</span>
              <span>余额 ${esc(totalBal)}</span>
              <span>速率 ${esc(totalRate)}</span>
              ${idleLabel ? `<span>${esc(idleLabel)}</span>` : ''}
            </div>
            <div class="desk-settings-form__actions desk-settings-form__actions--compact">
              <button type="button" data-colab-action="refresh" ${busy ? 'disabled' : ''}>刷新额度</button>
              <button type="button" data-colab-action="import-local" ${busy || sdk.available === false ? 'disabled' : ''}>导入本机账号</button>
              <button type="button" class="is-primary" data-colab-action="oauth-start" ${busy || sdk.available === false ? 'disabled' : ''}>绑定 Google 账号</button>
            </div>
          </div>
          ${feedbackText ? `<div class="desk-settings-pool-activity is-${esc(feedbackTone)}" data-colab-feedback role="status" aria-live="polite">${esc(feedbackText)}</div>` : ''}
          ${oauthBox}
          <div class="desk-colab-accounts">
            ${accounts.length
              ? accounts.map(renderAccountRow).join('')
              : '<div class="desk-settings-empty desk-settings-empty--compact">暂无已绑定 Google 账号，可点击「绑定 Google 账号」或「导入本机账号」。</div>'}
          </div>
          ${prefHtml}
          <div class="desk-settings-form__actions desk-colab-runtime-actions">
            ${waking
              ? `<button type="button" class="desk-button--danger" data-colab-action="wake-cancel">取消唤醒</button>`
              : `<button type="button" class="is-primary" data-colab-action="wake" ${busy || !accounts.length || sdk.available === false ? 'disabled' : ''}>${isConnected ? '重新检查 / 唤醒' : '唤醒并连接 GPU'}</button>`}
            ${accounts.length && sdk.available !== false
              ? `<button type="button" data-colab-action="recover" ${busy || waking ? 'disabled' : ''}>${canRecover ? '立即恢复连接' : '无损探测恢复'}</button>`
              : ''}
            ${accounts.length && sdk.available !== false
              ? `<button type="button" class="${hasActiveVm ? 'desk-button--danger' : ''}" data-colab-action="stop-all" ${busy ? 'disabled' : ''}>关闭云端主机并释放实例</button>`
              : ''}
            ${logs.length
              ? `<button type="button" data-colab-action="toggle-logs">${logsOpen ? '收起部署日志' : `部署日志 (${logs.length})`}</button>`
              : ''}
            ${manualHtml
              ? `<button type="button" data-colab-action="toggle-manual">${showManualDefault ? '收起外部兼容配置' : '外部地址 / 兼容设置'}</button>`
              : ''}
          </div>
          ${logsBox}
          ${renderModelsSection(isConnected)}
          ${manualHtml ? `<div class="desk-colab-manual" data-colab-manual-box ${showManualDefault ? '' : 'hidden'}>${manualHtml}</div>` : ''}
        </div>
      `;

      const ready = Boolean(isConnected || easycolabConfig?.effective_base_url || easycolabConfig?.base_url);
      return renderCard('Google Colab 云端算力', [cardBody], ready);
    }

    function syncCatalogLogs(cat) {
      const logs = Array.isArray(cat?.colab?.logs) ? cat.colab.logs : null;
      if (!logs || !logs.length) return;
      const cur = status && typeof status === 'object' ? status : { wake: {} };
      const prevWake = cur.wake && typeof cur.wake === 'object' ? cur.wake : {};
      status = { ...cur, wake: { ...prevWake, logs } };
    }

    async function fetchH3Catalog(force = false, { commit = true } = {}) {
      const reqId = ++catalogSeq;
      if (!h3Api?.catalog) {
        if (commit) h3Catalog = null;
        return null;
      }
      try {
        const nextCat = force ? await h3Api.catalog(true) : await h3Api.catalog();
        if (reqId !== catalogSeq) return commit ? h3Catalog : nextCat;
        if (commit) {
          h3Catalog = nextCat;
          syncCatalogLogs(h3Catalog);
        }
        return nextCat;
      } catch (_error) {
        if (commit && reqId === catalogSeq) h3Catalog = null;
        return null;
      }
    }

    async function syncH3Catalog(nextStatus, force = false, { commit = true } = {}) {
      if (!h3Api?.catalog) {
        if (commit) h3Catalog = null;
        return null;
      }
      if (nextStatus?.runtime?.active || nextStatus?.state === 'connected') {
        return fetchH3Catalog(force, { commit });
      }
      if (commit) h3Catalog = null;
      return null;
    }

    async function refresh(live = false, { silent = false, expectedEpoch = null } = {}) {
      if (!api?.status) return null;
      if (expectedEpoch !== null && expectedEpoch !== pollEpoch) return null;
      const seq = ++refreshSeq;
      const epoch = expectedEpoch !== null ? expectedEpoch : pollEpoch;
      if (!silent) {
        busy = true;
        onRender?.();
      }
      try {
        const next = await api.status(live);
        if (seq !== refreshSeq || epoch !== pollEpoch) return null;
        const nextCatalog = await syncH3Catalog(next, Boolean(live), { commit: false });
        if (seq !== refreshSeq || epoch !== pollEpoch) return null;
        h3Catalog = nextCatalog;
        const connected = Boolean(next?.runtime?.active || next?.state === 'connected');
        const nowWaking = Boolean(next?.wake?.waking);
        const nowModelWorking = Boolean(h3Catalog?.connected && (h3Catalog?.gpu?.is_downloading || h3Catalog?.gpu?.is_loading_vram));
        if (nowModelWorking) {
          if (!activeModelOp) {
            const aid = String(h3Catalog?.gpu?.active_model_id || '');
            activeModelOp = {
              type: h3Catalog?.gpu?.is_downloading ? 'download' : 'load',
              modelId: aid,
              label: modelLabelById(aid),
              baselineMsg: ''
            };
          } else {
            activeModelOp.baselineMsg = '';
          }
          modelPollUntil = 0;
        } else if (!connected) {
          modelPollUntil = 0;
          activeModelOp = null;
          modelNotice = null;
        }
        const curTaskMsg = String(h3Catalog?.gpu?.task_message || '').trim();
        const isFreshTaskError = Boolean(
          looksLikeErrorMessage(curTaskMsg) &&
          (!activeModelOp?.baselineMsg || curTaskMsg !== activeModelOp.baselineMsg || (activeModelOp?.label && curTaskMsg.includes(activeModelOp.label)))
        );
        const opCompletedFast = Boolean(
          !nowModelWorking && activeModelOp && (
            (activeModelOp.type === 'load' && activeModelOp.modelId && Array.isArray(h3Catalog?.loaded_model_ids) && h3Catalog.loaded_model_ids.includes(activeModelOp.modelId)) ||
            (activeModelOp.type === 'download' && activeModelOp.modelId && h3Catalog?.model_states?.[activeModelOp.modelId]?.all_downloaded) ||
            isFreshTaskError
          )
        );
        if (opCompletedFast) {
          modelPollUntil = 0;
        }
        const modelGraceActive = Date.now() < modelPollUntil;
        const justFinishedWake = prevWaking && !nowWaking;
        const justFinishedModel = prevModelWorking && !nowModelWorking && !modelGraceActive;
        const justFinished = justFinishedWake || justFinishedModel;
        prevWaking = nowWaking;
        prevModelWorking = nowModelWorking || modelGraceActive;
        status = next;
        syncCatalogLogs(h3Catalog);
        if (!silent) message = '';
        if (justFinishedModel) {
          modelNotice = buildModelOutcome(activeModelOp, h3Catalog);
          activeModelOp = null;
          if (!next?.wake?.error) {
            message = '';
            tone = 'info';
          }
          if (modelNotice?.text && notify) {
            notify(modelNotice.text, modelNotice.tone || 'info');
          }
        } else if (justFinishedWake) {
          message = '';
          tone = next?.wake?.error ? 'error' : 'info';
        }
        if (nowWaking || nowModelWorking || modelGraceActive) {
          schedulePolling(Boolean(nowModelWorking || modelGraceActive), epoch);
        } else {
          clearPollTimer();
        }
        if (justFinished) {
          onRuntimeChanged?.(next);
          window.dispatchEvent(new CustomEvent('desktop:easycolab-h3-settings-updated'));
        }
        return next;
      } catch (error) {
        if (seq !== refreshSeq || epoch !== pollEpoch) return null;
        if (!silent) {
          tone = 'error';
          message = error?.message || 'Colab 状态读取失败';
        }
        clearPollTimer();
        return null;
      } finally {
        if (!silent && seq === refreshSeq) busy = false;
        if (seq === refreshSeq && epoch === pollEpoch) onRender?.();
      }
    }

    async function runAction(fn, successMsg = '', { refreshAfter = true, notifyRuntime = false } = {}) {
      const actionEpoch = pollEpoch;
      busy = true;
      tone = 'working';
      message = '处理中…';
      onRender?.();
      try {
        const res = await fn();
        tone = 'success';
        message = successMsg || res?.message || '已完成';
        if (refreshAfter && actionEpoch === pollEpoch) {
          await refresh(false, { silent: true, expectedEpoch: actionEpoch });
        }
        if (notifyRuntime) {
          onRuntimeChanged?.(res);
          window.dispatchEvent(new CustomEvent('desktop:easycolab-h3-settings-updated'));
        }
        if (message && notify) notify(message, 'success');
        return res;
      } catch (error) {
        tone = 'error';
        message = error?.message || '操作失败';
        if (notify) notify(message, 'error');
        return null;
      } finally {
        busy = false;
        onRender?.();
      }
    }

    function readWakeOptions(panel) {
      const scope = panel || (typeof document !== 'undefined' ? document : null);
      const val = field => scope?.querySelector?.(`[data-system-setting-field="colab.${field}"]`);
      const gpuEl = val('default_gpu');
      const idleEl = val('idle_timeout_minutes');
      const persEl = val('persistent_wake');
      const raceEl = val('race_accounts');
      return {
        gpu: gpuEl ? String(gpuEl.value || 'G4') : (status?.config?.default_gpu || 'G4'),
        idle_timeout_minutes: idleEl ? Number(idleEl.value) : (status?.config?.idle_timeout_minutes ?? 20),
        persistent: persEl ? Boolean(persEl.checked) : (status?.config?.persistent_wake !== false),
        race_accounts: raceEl ? Boolean(raceEl.checked) : Boolean(status?.config?.race_accounts)
      };
    }

    function handleClick(event) {
      const btn = event.target?.closest?.('[data-colab-action]');
      if (!btn) return false;
      event.preventDefault();
      const action = btn.dataset.colabAction;
      const panel = btn.closest('[data-colab-panel]');

      if (action === 'toggle-logs') {
        logsOpen = !logsOpen;
        if (logsOpen) {
          logsFollowBottom = true;
          savedLogsScrollTop = 0;
        }
        onRender?.();
        return true;
      }
      if (action === 'toggle-manual') {
        manualTouched = true;
        const box = panel?.querySelector?.('[data-colab-manual-box]');
        const currentlyOpen = box ? !box.hidden : manualOpen;
        manualOpen = !currentlyOpen;
        onRender?.();
        return true;
      }
      if (action === 'oauth-cancel') {
        oauthReqId += 1;
        oauth = null;
        message = '';
        onRender?.();
        return true;
      }
      if (action === 'wake-cancel') {
        void runAction(() => api.cancelWake(), '已请求取消唤醒');
        return true;
      }
      if (busy || btn.disabled) return true;

      if (action === 'refresh') {
        void refresh(true);
        return true;
      }
      if (action === 'import-local') {
        void runAction(async () => {
          const res = await api.importLocalAccounts();
          const count = Number(res?.imported_count || 0);
          return { ...res, message: count ? `已导入 ${count} 个本机 colab-cli 账号` : (res?.message || '未发现可导入的新账号') };
        });
        return true;
      }
      if (action === 'oauth-start') {
        const reqId = ++oauthReqId;
        void (async () => {
          busy = true;
          tone = 'working';
          message = '正在生成 Google 授权链接…';
          onRender?.();
          try {
            const res = await api.oauthStart();
            if (reqId !== oauthReqId) return;
            const parsed = new URL(res.authorize_url);
            if (parsed.origin !== 'https://accounts.google.com') {
              throw new Error('Google 授权链接校验失败');
            }
            oauth = res;
            tone = 'info';
            message = '请点击下方链接完成 Google 授权后，将授权码粘贴回输入框。';
          } catch (error) {
            if (reqId !== oauthReqId) return;
            tone = 'error';
            message = error?.message || '生成授权链接失败';
          } finally {
            busy = false;
            onRender?.();
          }
        })();
        return true;
      }
      if (action === 'oauth-finish') {
        const code = String(panel?.querySelector?.('[data-colab-oauth-code]')?.value || '').trim();
        if (!code) {
          tone = 'error';
          message = '请先粘贴 Google 授权码或回调链接';
          onRender?.();
          return true;
        }
        void runAction(async () => {
          const res = await api.oauthFinish(oauth?.session_id || '', code);
          oauth = null;
          return { ...res, message: `已成功绑定 ${res?.email || 'Google 账号'}` };
        }, '', { refreshAfter: true, notifyRuntime: true });
        return true;
      }
      if (action === 'account-switch') {
        const email = btn.dataset.colabEmail || '';
        void runAction(() => api.switchAccount(email), `已切换主账号为 ${email}`);
        return true;
      }
      if (action === 'account-delete') {
        const email = btn.dataset.colabEmail || '';
        if (typeof window.confirm === 'function' && !window.confirm(`确认解绑画布内的 Google 账号 ${email}？（不会删除 ~/.config/colab-cli 中的原配置）`)) {
          return true;
        }
        void runAction(() => api.deleteAccount(email), `已解绑账号 ${email}`, { refreshAfter: true, notifyRuntime: true });
        return true;
      }
      if (action === 'wake') {
        const opts = readWakeOptions(panel);
        const actionEpoch = pollEpoch;
        prevWaking = true;
        logsOpen = true;
        logsFollowBottom = true;
        savedLogsScrollTop = 0;
        void runAction(async () => {
          const res = await api.wake(opts);
          if (actionEpoch === pollEpoch) schedulePolling(false, actionEpoch);
          return { ...res, message: `已发起 ${opts.gpu} 实例唤醒与部署` };
        }, '', { refreshAfter: true });
        return true;
      }
      if (action === 'recover') {
        void runAction(() => api.recover(), '', { refreshAfter: true, notifyRuntime: true });
        return true;
      }
      if (action === 'stop-all') {
        if (typeof window.confirm === 'function' && !window.confirm('确认关闭当前所有运行中的 Colab 云端主机并释放实例（停止计费）？')) {
          return true;
        }
        void runAction(() => api.stop({ scope: 'all' }), '', { refreshAfter: true, notifyRuntime: true });
        return true;
      }
      if (action === 'models-refresh') {
        modelNotice = null;
        void runAction(async () => {
          await fetchH3Catalog(true);
          return { message: '已刷新云端模型与显存状态' };
        }, '', { refreshAfter: false, notifyRuntime: true });
        return true;
      }
      if (action === 'model-download') {
        const modelId = btn.dataset.colabModelId || '';
        if (!h3Api?.downloadModel || !modelId) return true;
        const actionEpoch = pollEpoch;
        const label = modelLabelById(modelId);
        const baselineMsg = String(h3Catalog?.gpu?.task_message || '').trim();
        activeModelOp = { type: 'download', modelId, label, baselineMsg };
        modelNotice = null;
        prevModelWorking = true;
        modelPollUntil = Date.now() + 8000;
        logsOpen = true;
        logsFollowBottom = true;
        savedLogsScrollTop = 0;
        void runAction(async () => {
          const res = await h3Api.downloadModel(modelId);
          const nextCat = await fetchH3Catalog(true);
          const working = Boolean(nextCat?.connected && (nextCat?.gpu?.is_downloading || nextCat?.gpu?.is_loading_vram));
          const ms = nextCat?.model_states?.[modelId];
          const allDl = Boolean(ms?.all_downloaded);
          const nextMsg = String(nextCat?.gpu?.task_message || '').trim();
          const freshErr = looksLikeErrorMessage(nextMsg) && (!baselineMsg || nextMsg !== baselineMsg || nextMsg.includes(label));
          if (working && activeModelOp) {
            activeModelOp.baselineMsg = '';
          }
          if (!working && allDl && !freshErr) {
            const outcome = buildModelOutcome(activeModelOp, nextCat);
            prevModelWorking = false;
            modelPollUntil = 0;
            activeModelOp = null;
            modelNotice = outcome;
            return { ...res, message: outcome.text };
          }
          if (!working && freshErr) {
            prevModelWorking = false;
            modelPollUntil = 0;
            activeModelOp = null;
            modelNotice = { tone: 'error', text: nextMsg };
            throw new Error(nextMsg);
          }
          if (actionEpoch === pollEpoch) schedulePolling(true, actionEpoch);
          return res;
        }, '', { refreshAfter: false, notifyRuntime: true });
        return true;
      }
      if (action === 'model-load') {
        const modelId = btn.dataset.colabModelId || '';
        if (!h3Api?.loadModel || !modelId) return true;
        const actionEpoch = pollEpoch;
        const label = modelLabelById(modelId);
        const baselineMsg = String(h3Catalog?.gpu?.task_message || '').trim();
        activeModelOp = { type: 'load', modelId, label, baselineMsg };
        modelNotice = null;
        prevModelWorking = true;
        modelPollUntil = Date.now() + 8000;
        logsOpen = true;
        logsFollowBottom = true;
        savedLogsScrollTop = 0;
        void runAction(async () => {
          const res = await h3Api.loadModel(modelId);
          const nextCat = await fetchH3Catalog(true);
          const working = Boolean(nextCat?.connected && (nextCat?.gpu?.is_downloading || nextCat?.gpu?.is_loading_vram));
          const loadedAlready = Array.isArray(nextCat?.loaded_model_ids) && nextCat.loaded_model_ids.includes(modelId);
          const nextMsg = String(nextCat?.gpu?.task_message || '').trim();
          const freshErr = looksLikeErrorMessage(nextMsg) && (!baselineMsg || nextMsg !== baselineMsg || nextMsg.includes(label));
          if (working && activeModelOp) {
            activeModelOp.baselineMsg = '';
          }
          if (!working && loadedAlready) {
            const outcome = buildModelOutcome(activeModelOp, nextCat);
            prevModelWorking = false;
            modelPollUntil = 0;
            activeModelOp = null;
            modelNotice = outcome;
            return { ...res, message: outcome.text };
          }
          if (!working && freshErr) {
            prevModelWorking = false;
            modelPollUntil = 0;
            activeModelOp = null;
            modelNotice = { tone: 'error', text: nextMsg };
            throw new Error(nextMsg);
          }
          if (actionEpoch === pollEpoch) schedulePolling(true, actionEpoch);
          return res;
        }, '', { refreshAfter: false, notifyRuntime: true });
        return true;
      }
      if (action === 'model-unload') {
        const modelId = btn.dataset.colabModelId || '';
        if (!h3Api?.unloadModel || !modelId) return true;
        void runAction(async () => {
          const res = await h3Api.unloadModel(modelId);
          await fetchH3Catalog(true);
          modelNotice = { tone: 'info', text: res?.message || `已卸载 ${modelLabelById(modelId)}` };
          return res;
        }, '', { refreshAfter: false, notifyRuntime: true });
        return true;
      }
      if (action === 'model-unload-all') {
        if (!h3Api?.unloadModel) return true;
        void runAction(async () => {
          const res = await h3Api.unloadModel('');
          await fetchH3Catalog(true);
          modelNotice = { tone: 'info', text: res?.message || '已清空显存中的模型' };
          return res;
        }, '', { refreshAfter: false, notifyRuntime: true });
        return true;
      }
      return false;
    }

    function captureDomState(root) {
      const pre = root?.querySelector?.('[data-colab-logs-box] pre');
      if (!pre) return;
      const maxScroll = Math.max(0, Number(pre.scrollHeight || 0) - Number(pre.clientHeight || 0));
      const curTop = Math.max(0, Number(pre.scrollTop || 0));
      logsFollowBottom = (maxScroll - curTop) <= 16;
      savedLogsScrollTop = curTop;
    }

    function applyLogScrollPosition(pre) {
      const maxScroll = Math.max(0, Number(pre.scrollHeight || 0) - Number(pre.clientHeight || 0));
      pre.scrollTop = logsFollowBottom ? maxScroll : Math.min(savedLogsScrollTop, maxScroll);
    }

    function syncDomState(root) {
      const pre = root?.querySelector?.('[data-colab-logs-box] pre');
      if (!pre) return;
      applyLogScrollPosition(pre);
      if (typeof requestAnimationFrame === 'function') {
        requestAnimationFrame(() => {
          if (pre.isConnected !== false) {
            applyLogScrollPosition(pre);
          }
        });
      }
    }

    return {
      render,
      refresh,
      handleClick,
      captureDomState,
      syncDomState,
      stopPolling,
      openManual: () => { manualTouched = true; manualOpen = true; },
      getStatus: () => status
    };
  }

  window.DesktopColabSettings = Object.freeze({ create });
})();
