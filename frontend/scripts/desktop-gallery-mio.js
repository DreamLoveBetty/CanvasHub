// Mio Design Archive view in the gallery workspace: volume 9-grid / flat tile browser,
// incremental sync controls against the public GitHub mirror, volume sheet modal,
// and 1:1 archival paper item detail modal (following CanvasHub light/dark theme).
(function () {
  const SERIES_LABELS = Object.freeze({
    hair: '发型',
    cloth: '服装',
    pose: '姿势'
  });
  const SERIES_ORDER = Object.freeze({
    hair: 0,
    cloth: 1,
    pose: 2
  });
  const DEFAULT_PREFIX = 'masterpiece, best quality, very aesthetic, absurdres';
  const DEFAULT_NEGATIVE = 'lowres, worst quality, low quality, bad anatomy, bad hands, extra fingers, missing fingers, text, watermark, signature, jpeg artifacts, multiple views';
  const SYNC_POLL_MS = 900;

  function seriesLabel(series) {
    return SERIES_LABELS[String(series || '').trim()] || String(series || '设计');
  }

  function pad2(value) {
    const n = Number(value || 0);
    return String(Number.isFinite(n) ? Math.max(0, Math.trunc(n)) : 0).padStart(2, '0');
  }

  function pad3(value) {
    const n = Number(value || 0);
    return String(Number.isFinite(n) ? Math.max(0, Math.trunc(n)) : 0).padStart(3, '0');
  }

  function safeHttpUrl(raw) {
    const text = String(raw || '').trim();
    if (!text) return '';
    try {
      const parsed = new URL(text);
      return parsed.protocol === 'http:' || parsed.protocol === 'https:' ? text : '';
    } catch (_err) {
      return '';
    }
  }

  function normalizeUpdateInfo(raw) {
    if (!raw || typeof raw !== 'object') return null;
    return {
      ok: Boolean(raw.ok),
      hasUpdates: Boolean(raw.has_updates ?? raw.hasUpdates),
      localSynced: Boolean(raw.local_synced ?? raw.localSynced),
      newVolumes: Number(raw.new_volumes ?? raw.newVolumes ?? 0),
      missingImages: Number(raw.missing_images ?? raw.missingImages ?? 0),
      totalImages: Number(raw.total_images ?? raw.totalImages ?? 0)
    };
  }

  function normalizeRun(run) {
    if (!run || typeof run !== 'object') return null;
    const progressPercent = Number(run.progress_percent ?? run.progressPercent ?? 0);
    return {
      runId: String(run.run_id || run.runId || ''),
      status: String(run.status || '').trim(),
      phase: String(run.phase || '').trim(),
      message: String(run.message || '').trim(),
      startedAt: Number(run.started_at ?? run.startedAt ?? 0),
      finishedAt: Number(run.finished_at ?? run.finishedAt ?? 0),
      totalVolumes: Number(run.total_volumes ?? run.totalVolumes ?? 0),
      totalItems: Number(run.total_items ?? run.totalItems ?? 0),
      totalImages: Number(run.total_images ?? run.totalImages ?? 0),
      processedImages: Number(run.processed_images ?? run.processedImages ?? 0),
      downloadedImages: Number(run.downloaded_images ?? run.downloadedImages ?? 0),
      skippedImages: Number(run.skipped_images ?? run.skippedImages ?? 0),
      errorCount: Number(run.error_count ?? run.errorCount ?? 0),
      progressPercent: Math.max(0, Math.min(100, Number.isFinite(progressPercent) ? progressPercent : 0))
    };
  }

  function normalizeTagDict(rawDict) {
    const dict = {};
    if (!rawDict || typeof rawDict !== 'object') return dict;
    Object.entries(rawDict).forEach(([key, value]) => {
      const k = String(key || '').trim().toLowerCase();
      if (k) dict[k] = String(value || '').trim();
    });
    return dict;
  }

  function normalizeLibrary(raw) {
    const source = raw && typeof raw === 'object' ? raw : {};
    const rawVolumes = Array.isArray(source.volumes) ? source.volumes : [];
    const volumes = rawVolumes
      .filter(v => v && typeof v === 'object')
      .map(v => {
        const items = (Array.isArray(v.items) ? v.items : [])
          .filter(it => it && typeof it === 'object')
          .map(it => ({
            no: Number(it.no || 0),
            id: String(it.id || ''),
            name: String(it.name || ''),
            tags: Array.isArray(it.tags) ? it.tags.map(t => String(t || '').trim()).filter(Boolean) : [],
            zh: String(it.zh || ''),
            prompt: String(it.prompt || ''),
            promptZh: String(it.prompt_zh ?? it.promptZh ?? ''),
            tile: String(it.tile || ''),
            tileCached: Boolean(it.tile_cached ?? it.tileCached ?? Boolean(it.tile_url || it.tileUrl)),
            tileUrl: String(it.tile_url ?? it.tileUrl ?? ''),
            tileThumbUrl: String(it.tile_thumb_url ?? it.tileThumbUrl ?? '')
          }));
        return {
          slug: String(v.slug || ''),
          series: String(v.series || ''),
          vol: Number(v.vol || 0),
          date: String(v.date || ''),
          url: safeHttpUrl(v.url),
          themeZh: String(v.theme_zh ?? v.themeZh ?? ''),
          themeEn: String(v.theme_en ?? v.themeEn ?? ''),
          tags: Array.isArray(v.tags) ? v.tags.map(t => String(t || '').trim()).filter(Boolean) : [],
          title: String(v.title || ''),
          note: String(v.note || ''),
          sheet: String(v.sheet || ''),
          sheetCached: Boolean(v.sheet_cached ?? v.sheetCached ?? Boolean(v.sheet_url || v.sheetUrl)),
          sheetUrl: String(v.sheet_url ?? v.sheetUrl ?? ''),
          sheetThumbUrl: String(v.sheet_thumb_url ?? v.sheetThumbUrl ?? ''),
          count: Number(v.count || items.length),
          items
        };
      })
      .sort((a, b) => {
        const sa = SERIES_ORDER[a.series] ?? 99;
        const sb = SERIES_ORDER[b.series] ?? 99;
        return (sa - sb) || (a.vol - b.vol);
      });

    const rawCounts = source.counts && typeof source.counts === 'object' ? source.counts : {};
    const totalItems = Number(rawCounts.items ?? volumes.reduce((acc, v) => acc + v.items.length, 0));
    return {
      synced: Boolean(source.synced),
      repoUrl: String(source.repo_url ?? source.repoUrl ?? ''),
      rawBase: String(source.raw_base ?? source.rawBase ?? ''),
      source: String(source.source || ''),
      sourceUrl: safeHttpUrl(source.source_url ?? source.sourceUrl ?? ''),
      generated: String(source.generated || ''),
      syncedAt: String(source.synced_at ?? source.syncedAt ?? ''),
      prefix: String(source.prefix || DEFAULT_PREFIX),
      negative: String(source.negative || DEFAULT_NEGATIVE),
      tagdict: normalizeTagDict(source.tagdict),
      counts: {
        volumes: Number(rawCounts.volumes ?? volumes.length),
        items: totalItems,
        images: Number(rawCounts.images ?? (volumes.length + totalItems)),
        localImages: Number(rawCounts.local_images ?? rawCounts.localImages ?? 0),
        missingImages: Number(rawCounts.missing_images ?? rawCounts.missingImages ?? 0),
        bySeries: rawCounts.by_series ?? rawCounts.bySeries ?? {}
      },
      volumes,
      activeRun: normalizeRun(source.active_run ?? source.activeRun),
      lastRun: normalizeRun(source.last_run ?? source.lastRun)
    };
  }

  function itemMatchesQuery(item, queryLower) {
    if (!queryLower) return true;
    const hay = [
      item.name,
      item.id,
      item.zh,
      item.prompt,
      item.promptZh,
      ...(item.tags || [])
    ].join(' ').toLowerCase();
    return hay.includes(queryLower);
  }

  function volumeMatchesOwnQuery(vol, queryLower) {
    if (!queryLower) return true;
    const hay = [
      vol.title,
      vol.slug,
      vol.themeZh,
      vol.themeEn,
      vol.note,
      `vol.${pad2(vol.vol)}`,
      `vol ${vol.vol}`,
      seriesLabel(vol.series),
      ...(vol.tags || [])
    ].join(' ').toLowerCase();
    return hay.includes(queryLower);
  }

  function filterVolumes(volumes, { series = 'all', query = '' } = {}) {
    const cleanSeries = String(series || 'all').trim();
    const q = String(query || '').trim().toLowerCase();
    const result = [];
    for (const vol of (Array.isArray(volumes) ? volumes : [])) {
      if (cleanSeries !== 'all' && vol.series !== cleanSeries) continue;
      if (!q || volumeMatchesOwnQuery(vol, q)) {
        result.push({
          ...vol,
          matchedItems: vol.items || []
        });
        continue;
      }
      const matchedItems = (vol.items || []).filter(item => itemMatchesQuery(item, q));
      if (matchedItems.length) {
        result.push({
          ...vol,
          matchedItems
        });
      }
    }
    return result;
  }

  function buildPromptTokens(prompt, tagdict = {}) {
    const dict = tagdict && typeof tagdict === 'object' ? tagdict : {};
    return String(prompt || '')
      .split(',')
      .map(part => part.trim())
      .filter(Boolean)
      .map(token => ({
        token,
        zh: dict[token.toLowerCase()] || ''
      }));
  }

  function resolvePromptZh(item, tagdict = {}) {
    const explicit = String(item?.promptZh || item?.prompt_zh || '').trim();
    if (explicit) return explicit;
    const tokens = buildPromptTokens(item?.prompt || '', tagdict);
    return tokens.map(entry => entry.zh || entry.token).join('，');
  }

  function create({
    api,
    sendToCanvas,
    applyPrompt,
    closeGallery,
    notify,
    showError,
    copyText,
    escapeHtml,
    mediaUrl
  }) {
    let root = null;
    let gridController = null;
    let modalController = null;
    let modalHost = null;
    let volModalEl = null;
    let itemModalEl = null;
    let lightboxEl = null;

    let library = null;
    let loading = false;
    let error = '';
    let series = 'all';
    let mode = 'volumes';
    let query = '';
    let updateInfo = null;
    let checkingUpdates = false;
    let syncRun = null;
    let syncPollTimer = 0;
    let syncPollGen = 0;
    let loadRequestId = 0;

    let activeVolume = null;
    let activeItem = null;
    let activeItemContext = [];
    let lightboxState = null;

    const esc = value => escapeHtml(String(value ?? ''));
    const resolveUrl = url => (url ? (typeof mediaUrl === 'function' ? mediaUrl(url) : String(url)) : '');

    function isRunActive(run) {
      return Boolean(run && ['running', 'queued', 'manifest', 'downloading'].includes(run.status));
    }

    function stopSyncPolling() {
      syncPollGen += 1;
      if (syncPollTimer) {
        window.clearTimeout(syncPollTimer);
        syncPollTimer = 0;
      }
    }

    function scheduleSyncPoll(runId) {
      stopSyncPolling();
      if (!runId || !root?.isConnected) return;
      const gen = syncPollGen;
      syncPollTimer = window.setTimeout(() => {
        if (gen !== syncPollGen || !root?.isConnected) return;
        pollSyncRun(runId, gen).catch(() => {});
      }, SYNC_POLL_MS);
    }

    async function pollSyncRun(runId, expectedGen = syncPollGen) {
      if (!runId || expectedGen !== syncPollGen || !root?.isConnected) return;
      try {
        const data = await api.getMioArchiveSyncRun(runId);
        if (expectedGen !== syncPollGen || !root?.isConnected) return;
        const nextRun = normalizeRun(data?.run);
        if (!nextRun) {
          syncRun = null;
          paintWorkspace();
          return;
        }
        syncRun = nextRun;
        paintWorkspace();
        if (isRunActive(nextRun)) {
          scheduleSyncPoll(runId);
          return;
        }
        stopSyncPolling();
        if (nextRun.status === 'completed') {
          notify?.(nextRun.message || 'Mio 档案同步完成。');
          updateInfo = { ...(updateInfo || {}), hasUpdates: false, missingImages: 0 };
          await loadLibrary({ checkUpdates: false });
        } else if (nextRun.status === 'cancelled') {
          notify?.(nextRun.message || '已停止 Mio 档案同步。');
          await loadLibrary({ checkUpdates: false });
        } else if (nextRun.status === 'error') {
          showError?.(new Error(nextRun.message || 'Mio 档案同步失败'));
        }
      } catch (err) {
        if (expectedGen !== syncPollGen || !root?.isConnected) return;
        stopSyncPolling();
        showError?.(err);
      }
    }

    async function loadLibrary({ checkUpdates = false } = {}) {
      const reqId = ++loadRequestId;
      loading = true;
      error = '';
      paintWorkspace();
      try {
        const raw = await api.getMioArchiveLibrary();
        if (reqId !== loadRequestId) return null;
        library = normalizeLibrary(raw);
        if (library.activeRun) {
          syncRun = library.activeRun;
          if (isRunActive(syncRun)) scheduleSyncPoll(syncRun.runId);
        } else if (!isRunActive(syncRun) && library.lastRun) {
          syncRun = library.lastRun;
        }
        loading = false;
        paintWorkspace();
        if (checkUpdates && library.synced && !isRunActive(syncRun)) {
          runUpdateCheck({ silent: true }).catch(() => {});
        }
        return library;
      } catch (err) {
        if (reqId !== loadRequestId) return null;
        loading = false;
        error = String(err?.message || err || 'Mio 档案读取失败');
        paintWorkspace();
        return null;
      }
    }

    async function runUpdateCheck({ silent = false } = {}) {
      if (checkingUpdates || !root?.isConnected) return updateInfo;
      const gen = syncPollGen;
      checkingUpdates = true;
      paintWorkspace();
      try {
        const res = await api.checkMioArchiveUpdates();
        if (gen !== syncPollGen || !root?.isConnected) return null;
        const normalized = normalizeUpdateInfo(res);
        updateInfo = normalized;
        if (!silent) {
          if (normalized?.hasUpdates) {
            const parts = [];
            if (normalized.newVolumes > 0) parts.push(`${normalized.newVolumes} 卷有更新`);
            if (normalized.missingImages > 0) parts.push(`${normalized.missingImages} 张待补齐`);
            notify?.(`发现可同步内容${parts.length ? `（${parts.join('，')}）` : ''}。`);
          } else {
            notify?.('Mio 档案已是最新版本。');
          }
        }
        return res;
      } catch (err) {
        if (gen !== syncPollGen || !root?.isConnected) return null;
        if (!silent) showError?.(err);
        return null;
      } finally {
        checkingUpdates = false;
        if (gen === syncPollGen && root?.isConnected) {
          paintWorkspace();
        }
      }
    }

    async function startSync({ force = false } = {}) {
      if (isRunActive(syncRun) || !root?.isConnected) return;
      const gen = syncPollGen;
      try {
        const res = await api.startMioArchiveSync({ force });
        if (gen !== syncPollGen || !root?.isConnected) return;
        const run = normalizeRun(res?.run);
        if (!run) throw new Error('未能启动 Mio 档案同步任务');
        syncRun = run;
        paintWorkspace();
        if (isRunActive(run)) {
          scheduleSyncPoll(run.runId);
        } else if (run.status === 'completed') {
          await loadLibrary({ checkUpdates: false });
        }
      } catch (err) {
        if (gen !== syncPollGen || !root?.isConnected) return;
        showError?.(err);
      }
    }

    async function stopSync() {
      if (!syncRun?.runId) return;
      const gen = syncPollGen;
      try {
        const res = await api.stopMioArchiveSync(syncRun.runId);
        if (gen !== syncPollGen || !root?.isConnected) return;
        if (res?.run) syncRun = normalizeRun(res.run);
        paintWorkspace();
      } catch (err) {
        if (gen !== syncPollGen || !root?.isConnected) return;
        showError?.(err);
      }
    }

    function itemDisplaySrc(item) {
      return resolveUrl(item?.tileThumbUrl || item?.tileUrl || '');
    }

    function itemOriginalSrc(item) {
      return resolveUrl(item?.tileUrl || item?.tileThumbUrl || '');
    }

    function sheetDisplaySrc(vol) {
      return resolveUrl(vol?.sheetThumbUrl || vol?.sheetUrl || '');
    }

    function sheetOriginalSrc(vol) {
      return resolveUrl(vol?.sheetUrl || vol?.sheetThumbUrl || '');
    }

    function buildCanvasPayloadForItem(vol, item) {
      const imageUrl = itemOriginalSrc(item);
      return {
        id: `mio_${item.id}`,
        assetId: `mio_${item.id}`,
        taskId: item.id,
        imageUrl,
        imagePath: imageUrl,
        title: `${item.name} (${item.id})`,
        prompt: item.prompt || '',
        type: 'mio_archive',
        provider: 'mio_archive',
        sourceKind: 'mio_archive',
        hasTaskRecord: false,
        source: 'gallery'
      };
    }

    function buildCanvasPayloadForSheet(vol) {
      const imageUrl = sheetOriginalSrc(vol);
      return {
        id: `mio_sheet_${vol.slug}`,
        assetId: `mio_sheet_${vol.slug}`,
        taskId: vol.slug,
        imageUrl,
        imagePath: imageUrl,
        title: `${vol.title || vol.slug} 九宫格`,
        prompt: vol.note || vol.themeZh || '',
        type: 'mio_archive',
        provider: 'mio_archive',
        sourceKind: 'mio_archive',
        hasTaskRecord: false,
        source: 'gallery'
      };
    }

    function findVolumeAndItem(slug, itemId) {
      const vols = library?.volumes || [];
      const vol = vols.find(v => v.slug === slug);
      if (!vol) return { vol: null, item: null };
      if (!itemId) return { vol, item: null };
      const item = (vol.items || []).find(it => it.id === itemId) || null;
      return { vol, item };
    }

    function getFilteredList() {
      const vols = library?.volumes || [];
      return filterVolumes(vols, { series, query });
    }

    function buildFlatNavigationContext(filteredVols) {
      const list = [];
      filteredVols.forEach(vol => {
        (vol.matchedItems || vol.items || []).forEach(item => {
          list.push({ vol, item });
        });
      });
      return list;
    }

    function renderWorkspaceHtml() {
      const running = isRunActive(syncRun);
      const counts = library?.counts || { volumes: 0, items: 0, images: 0, localImages: 0, missingImages: 0 };
      const filteredVols = getFilteredList();
      const visibleItemsCount = filteredVols.reduce(
        (acc, v) => acc + (v.matchedItems ? v.matchedItems.length : (v.items || []).length),
        0
      );
      const hasUpdates = Boolean(updateInfo?.hasUpdates) || counts.missingImages > 0;
      const countText = library?.synced
        ? (mode === 'volumes'
          ? `${pad2(filteredVols.length)} 卷 · ${pad3(visibleItemsCount)} 件`
          : `${pad2(filteredVols.length)} 卷 · ${pad3(visibleItemsCount)} 件 · 平铺视图`)
        : '未同步本地档案';

      const seriesButtons = [
        ['all', '全部'],
        ['hair', '发型'],
        ['cloth', '服装'],
        ['pose', '姿势']
      ].map(([key, label]) => `
        <button type="button" data-mio-series="${key}" aria-pressed="${series === key ? 'true' : 'false'}">${label}</button>
      `).join('');

      const progressHtml = running ? `
        <div class="desk-mio__progress" role="status" aria-live="polite">
          <div class="desk-mio__progress-meta">
            <strong>${esc(syncRun.message || '正在同步 Mio 档案...')}</strong>
            <span>${syncRun.progressPercent}% · ${syncRun.processedImages}/${syncRun.totalImages || '?'}</span>
          </div>
          <div class="desk-mio__progress-track">
            <div class="desk-mio__progress-fill" style="width:${syncRun.progressPercent}%"></div>
          </div>
        </div>
      ` : '';

      let bodyHtml = '';
      if (loading && !library) {
        bodyHtml = `<div class="desk-mio__empty"><h3>正在加载 Mio 设计档案…</h3><p>读取本地已缓存分卷与提示词索引。</p></div>`;
      } else if (error && !library?.synced) {
        bodyHtml = `<div class="desk-mio__empty"><h3>档案加载失败</h3><p>${esc(error)}</p><button type="button" class="desk-mio__cta" data-mio-action="reload">重试加载</button></div>`;
      } else if (!library?.synced) {
        bodyHtml = `
          <div class="desk-mio__empty">
            <div class="desk-mio__eyebrow">KIRISHIMA MIO · POSE / CLOTH / HAIR STUDIES</div>
            <h3>霧島澪 · 姿势与服装设计档案</h3>
            <p>同步自公开 GitHub 归档镜像（约 54 卷 / 493 件单品，全库约 22 MB），支持分卷九宫格、平铺浏览、中英逐词提示词对照与一键发送到画布。</p>
            <button type="button" class="desk-mio__cta" data-mio-action="sync" ${running ? 'disabled' : ''}>${running ? '正在同步…' : '立即同步 Mio 档案'}</button>
          </div>
        `;
      } else if (!filteredVols.length) {
        bodyHtml = `<div class="desk-mio__empty"><h3>没有匹配的档案条目</h3><p>尝试切换系列筛选或更换搜索词（如 P-03、托腮、蕾丝、Kick）。</p></div>`;
      } else if (mode === 'volumes') {
        bodyHtml = `<div class="desk-mio__volumes">${filteredVols.map(vol => {
          const sheetThumb = sheetDisplaySrc(vol);
          const itemCount = vol.matchedItems ? vol.matchedItems.length : (vol.items || []).length;
          const cleanTitle = (vol.title || '').replace(/^Mio’s\s*/i, '').replace(/^Mio's\s*/i, '') || vol.themeZh || vol.slug;
          return `
            <article class="desk-mio-vol-card" tabindex="0" role="button" data-mio-open-vol="${esc(vol.slug)}" aria-label="${esc(vol.title || vol.slug)}">
              <figure>
                ${sheetThumb
                  ? `<img loading="lazy" decoding="async" src="${esc(sheetThumb)}" data-fallback="${esc(sheetOriginalSrc(vol))}" alt="${esc(vol.title || vol.slug)}">`
                  : '<div class="desk-mio__placeholder">未缓存九宫格 · 点击同步补齐</div>'}
                <span class="desk-mio-vol-card__badge">VOL.${pad2(vol.vol)}</span>
              </figure>
              <div class="desk-mio-vol-card__meta">
                <div class="desk-mio__eyebrow">${esc(seriesLabel(vol.series))} SERIES · ${itemCount} ITEMS</div>
                <h3>${esc(cleanTitle)}</h3>
                <div class="desk-mio-vol-card__en">${esc(vol.themeEn)}${vol.themeZh ? ` · ${esc(vol.themeZh)}` : ''}</div>
                <p class="desk-mio-vol-card__note">${esc(vol.note || '')}</p>
                <div class="desk-mio-vol-card__foot">
                  <span>${esc(vol.date || '')}</span>
                  <span>查看 ${itemCount} 件 →</span>
                </div>
              </div>
            </article>
          `;
        }).join('')}</div>`;
      } else {
        bodyHtml = `<div class="desk-mio__flat">${filteredVols.map(vol => {
          const items = vol.matchedItems || vol.items || [];
          return `
            <section class="desk-mio-flatgroup">
              <div class="desk-mio-flathead">
                <h3>${esc(vol.title || vol.slug)}</h3>
                <span>${esc(vol.themeZh)}${vol.date ? ` · ${esc(vol.date)}` : ''}</span>
                <div class="desk-mio-flathead__actions">
                  <button type="button" class="desk-mio-link-btn" data-mio-open-vol="${esc(vol.slug)}">查看九宫格</button>
                  ${safeHttpUrl(vol.url) ? `<a href="${esc(safeHttpUrl(vol.url))}" target="_blank" rel="noopener noreferrer">原帖 ↗</a>` : ''}
                </div>
              </div>
              <div class="desk-mio-flatgrid">
                ${items.map(item => {
                  const thumb = itemDisplaySrc(item);
                  return `
                    <button type="button" class="desk-mio-tile" data-mio-open-item="${esc(item.id)}" data-mio-vol="${esc(vol.slug)}" draggable="${item.tileUrl ? 'true' : 'false'}" title="${esc(item.name)}">
                      <span class="desk-mio-tile__no">${pad2(item.no)}</span>
                      ${thumb
                        ? `<img loading="lazy" decoding="async" src="${esc(thumb)}" data-fallback="${esc(itemOriginalSrc(item))}" alt="${esc(item.name)}">`
                        : '<div class="desk-mio__placeholder is-tile">待同步</div>'}
                      <div class="desk-mio-tile__nm">${esc(item.name)}</div>
                      <div class="desk-mio-tile__id">${esc(item.id)}</div>
                    </button>
                  `;
                }).join('')}
              </div>
            </section>
          `;
        }).join('')}</div>`;
      }

      const syncLabel = running
        ? `同步中 ${syncRun.progressPercent}%`
        : (hasUpdates ? '同步更新' : (library?.synced ? '同步 / 校验' : '立即同步'));

      return `
        <div class="desk-mio desk-mio-theme">
          <div class="desk-mio__bar">
            <div class="desk-mio__seg" role="group" aria-label="档案系列">${seriesButtons}</div>
            <div class="desk-mio__summary">
              <span class="desk-mio__count">${esc(countText)}</span>
              ${library?.generated ? `<span class="desk-mio__date">源库 ${esc(library.generated)}</span>` : ''}
              ${counts.missingImages > 0 ? `<span class="desk-mio__badge-warn">待下载 ${counts.missingImages} 张</span>` : ''}
              ${updateInfo?.hasUpdates && counts.missingImages === 0 ? `<span class="desk-mio__badge-update">发现新卷</span>` : ''}
            </div>
            <div class="desk-mio__bar-actions">
              ${library?.synced ? `<button type="button" class="desk-mio__viewswitch" data-mio-action="toggle-mode">${mode === 'volumes' ? `平铺 ${visibleItemsCount} 件 ↓` : '回到分卷 ↑'}</button>` : ''}
              ${library?.synced ? `<button type="button" class="desk-mio__ghost-btn" data-mio-action="check-updates" ${checkingUpdates || running ? 'disabled' : ''}>${checkingUpdates ? '检查中…' : '检查更新'}</button>` : ''}
              <button type="button" class="desk-mio__sync-btn${hasUpdates ? ' is-accent' : ''}" data-mio-action="sync" ${running ? 'disabled' : ''}>${esc(syncLabel)}</button>
              ${running ? `<button type="button" class="desk-mio__ghost-btn" data-mio-action="stop-sync">停止</button>` : ''}
            </div>
          </div>
          ${progressHtml}
          <div class="desk-mio__content">${bodyHtml}</div>
        </div>
      `;
    }

    function paintWorkspace() {
      if (!root?.isConnected) return;
      const content = root.querySelector('.desk-mio__content');
      const prevScroll = content ? content.scrollTop : 0;
      root.innerHTML = renderWorkspaceHtml();
      const nextContent = root.querySelector('.desk-mio__content');
      if (nextContent && prevScroll > 0) nextContent.scrollTop = prevScroll;
    }

    function ensureModalHost() {
      if (modalHost?.isConnected) return modalHost;
      modalHost = document.createElement('div');
      modalHost.className = 'desk-mio-modals-root desk-mio-theme';
      modalHost.innerHTML = `
        <div class="desk-mio-vol-modal" id="deskMioVolModal" role="dialog" aria-modal="true" aria-label="分卷详情" hidden>
          <div class="desk-mio-vol-modal__backdrop" data-mio-close-vol></div>
          <div class="desk-mio-vol-modal__panel"></div>
        </div>
        <div class="desk-mio-item-modal" id="deskMioItemModal" role="dialog" aria-modal="true" aria-label="单品提示词详情" hidden>
          <div class="desk-mio-item-modal__backdrop" data-mio-close-item></div>
          <div class="desk-mio-item-modal__panel"></div>
        </div>
        <div class="desk-mio-lightbox" id="deskMioLightbox" role="dialog" aria-modal="true" aria-label="高清原图查看" hidden>
          <button type="button" class="desk-mio-lightbox__close" data-mio-close-lightbox aria-label="关闭大图">×</button>
          <img alt="">
        </div>
      `;
      document.body.appendChild(modalHost);
      volModalEl = modalHost.querySelector('#deskMioVolModal');
      itemModalEl = modalHost.querySelector('#deskMioItemModal');
      lightboxEl = modalHost.querySelector('#deskMioLightbox');
      bindModalEvents();
      return modalHost;
    }

    function openVolumeModal(slug) {
      const { vol } = findVolumeAndItem(slug);
      if (!vol) return;
      activeVolume = vol;
      ensureModalHost();
      const panel = volModalEl.querySelector('.desk-mio-vol-modal__panel');
      const sheetThumb = sheetDisplaySrc(vol);
      const sheetOrig = sheetOriginalSrc(vol);
      const items = vol.items || [];
      panel.innerHTML = `
        <div class="desk-mio-vol-modal__sheetpane">
          ${sheetOrig
            ? `<img src="${esc(sheetOrig)}" data-fallback="${esc(sheetThumb)}" alt="${esc(vol.title || vol.slug)}" data-mio-lightbox-src="${esc(sheetOrig)}" data-mio-lightbox-alt="${esc(vol.title || vol.slug)}">`
            : '<div class="desk-mio__placeholder">九宫格图片未同步</div>'}
        </div>
        <div class="desk-mio-vol-modal__content">
          <button type="button" class="desk-mio-modal-close" data-mio-close-vol aria-label="关闭分卷">×</button>
          <div class="desk-mio__eyebrow">${esc(seriesLabel(vol.series))} SERIES · VOL.${pad2(vol.vol)}</div>
          <h2>${esc(vol.title || vol.themeZh || vol.slug)}</h2>
          <div class="desk-mio-vol-modal__men">${esc(vol.themeEn)}${vol.themeZh ? ` · ${esc(vol.themeZh)}` : ''}</div>
          ${vol.note ? `<div class="desk-mio-vol-modal__mnote">${esc(vol.note)}</div>` : ''}
          <div class="desk-mio-vol-modal__mmeta">
            <span>${esc(vol.date || '')}</span>
            <span>${items.length} 件</span>
            ${safeHttpUrl(vol.url) ? `<a href="${esc(safeHttpUrl(vol.url))}" target="_blank" rel="noopener noreferrer">在 X 查看原帖 ↗</a>` : ''}
            ${sheetOrig ? `<button type="button" class="desk-mio-inline-action" data-mio-send-sheet="${esc(vol.slug)}">发送九宫格到画布</button>` : ''}
          </div>
          <div class="desk-mio-vol-modal__mgrid">
            ${items.map(item => {
              const thumb = itemDisplaySrc(item);
              return `
                <button type="button" class="desk-mio-mitem" data-mio-open-item="${esc(item.id)}" data-mio-vol="${esc(vol.slug)}" draggable="${item.tileUrl ? 'true' : 'false'}">
                  ${thumb
                    ? `<img loading="lazy" decoding="async" src="${esc(thumb)}" data-fallback="${esc(itemOriginalSrc(item))}" alt="${esc(item.name)}">`
                    : '<div class="desk-mio__placeholder is-tile">待同步</div>'}
                  <div class="desk-mio-mitem__n"><b>${pad2(item.no)}</b>${esc(item.name)}</div>
                  ${item.zh ? `<div class="desk-mio-mitem__zh">${esc(item.zh)}</div>` : ''}
                  <div class="desk-mio-mitem__it">${esc(item.id)}</div>
                  ${item.tags?.length ? `<div class="desk-mio-mitem__tg">${esc(item.tags.join(' · '))}</div>` : ''}
                </button>
              `;
            }).join('')}
          </div>
        </div>
      `;
      volModalEl.hidden = false;
      volModalEl.setAttribute('aria-hidden', 'false');
    }

    function closeVolumeModal() {
      activeVolume = null;
      if (!volModalEl) return;
      volModalEl.hidden = true;
      volModalEl.setAttribute('aria-hidden', 'true');
    }

    function openItemModal(slug, itemId, contextList = null) {
      const { vol, item } = findVolumeAndItem(slug, itemId);
      if (!vol || !item) return;
      ensureModalHost();
      if (Array.isArray(contextList) && contextList.length) {
        activeItemContext = contextList;
      } else if (activeVolume && activeVolume.slug === vol.slug) {
        activeItemContext = (vol.items || []).map(it => ({ vol, item: it }));
      } else {
        activeItemContext = buildFlatNavigationContext(getFilteredList());
        if (!activeItemContext.some(entry => entry.item.id === item.id)) {
          activeItemContext = (vol.items || []).map(it => ({ vol, item: it }));
        }
      }
      activeItem = { vol, item };
      renderItemModal();
    }

    function renderItemModal() {
      if (!activeItem || !itemModalEl) return;
      const { vol, item } = activeItem;
      const tagdict = library?.tagdict || {};
      const prefix = library?.prefix || DEFAULT_PREFIX;
      const negative = library?.negative || DEFAULT_NEGATIVE;
      const tokens = buildPromptTokens(item.prompt || '', tagdict);
      const zhSentence = resolvePromptZh(item, tagdict);
      const origImg = itemOriginalSrc(item);
      const fallbackImg = itemDisplaySrc(item);
      const idx = activeItemContext.findIndex(entry => entry.item.id === item.id && entry.vol.slug === vol.slug);
      const hasNav = activeItemContext.length > 1 && idx >= 0;

      const panel = itemModalEl.querySelector('.desk-mio-item-modal__panel');
      panel.innerHTML = `
        <button type="button" class="desk-mio-modal-close" data-mio-close-item aria-label="关闭详情">×</button>
        <div class="desk-mio-iv__media">
          ${hasNav ? `<button type="button" class="desk-mio-iv__nav is-prev" data-mio-step-item="-1" title="上一张 (←)" aria-label="上一张">‹</button>` : ''}
          ${origImg
            ? `<img src="${esc(origImg)}" data-fallback="${esc(fallbackImg)}" alt="${esc(item.name)}" data-mio-lightbox-src="${esc(origImg)}" data-mio-lightbox-alt="${esc(item.name)}">`
            : '<div class="desk-mio__placeholder">图片未同步</div>'}
          ${hasNav ? `<button type="button" class="desk-mio-iv__nav is-next" data-mio-step-item="1" title="下一张 (→)" aria-label="下一张">›</button>` : ''}
        </div>
        <div class="desk-mio-iv__info">
          <div class="desk-mio__eyebrow">${esc(seriesLabel(vol.series))} · VOL.${pad2(vol.vol)}${vol.themeEn ? ` · ${esc(vol.themeEn)}` : ''}</div>
          <h3>${esc(item.name)}</h3>
          <div class="desk-mio-iv__id">${esc(item.id)} · NO.${pad2(item.no)}</div>
          ${item.zh ? `<p class="desk-mio-iv__zh">${esc(item.zh)}</p>` : ''}
          <div class="desk-mio-iv__block">
            <div class="desk-mio-iv__label">PROMPT · 中英对照</div>
            <pre class="desk-mio-iv__prompt">${esc(item.prompt || '')}</pre>
            <div class="desk-mio-iv__promptzh">
              <b>中文对照</b>
              <span>${esc(zhSentence)}</span>
            </div>
            <div class="desk-mio-iv__tags">
              ${tokens.map(entry => `
                <button type="button" class="desk-mio-iv__tag" data-mio-copy-token="${esc(entry.token)}" title="点击复制标签: ${esc(entry.token)}">
                  <em>${esc(entry.token)}</em><span>${esc(entry.zh || '—')}</span>
                </button>
              `).join('')}
            </div>
            <div class="desk-mio-iv__actions">
              <button type="button" class="desk-mio-iv__btn is-solid" data-mio-copy="prompt">复制提示词</button>
              <button type="button" class="desk-mio-iv__btn" data-mio-copy="full">复制含前缀</button>
              <button type="button" class="desk-mio-iv__btn" data-mio-copy="zh">复制中文对照</button>
              ${origImg ? `<button type="button" class="desk-mio-iv__btn is-canvas" data-mio-item-action="send-canvas">发送到画布</button>` : ''}
              ${item.prompt ? `<button type="button" class="desk-mio-iv__btn is-canvas" data-mio-item-action="apply-prompt">套用提示词</button>` : ''}
            </div>
          </div>
          <div class="desk-mio-iv__block">
            <div class="desk-mio-iv__label">NEGATIVE</div>
            <pre class="desk-mio-iv__negative">${esc(negative)}</pre>
            <div class="desk-mio-iv__actions">
              <button type="button" class="desk-mio-iv__btn" data-mio-copy="negative">复制负向</button>
            </div>
          </div>
          <div class="desk-mio-iv__note">
            前缀（可选）：${esc(prefix)}。写实模型可改用 photorealistic, 35mm photo。<br>
            提示词只描述姿势/服装/发型，人物与画风请自行替换。
          </div>
          ${safeHttpUrl(vol.url) ? `
            <div class="desk-mio-iv__block">
              <a class="desk-mio-iv__xlink" href="${esc(safeHttpUrl(vol.url))}" target="_blank" rel="noopener noreferrer">在 X 查看原帖 ↗</a>
            </div>
          ` : ''}
        </div>
      `;
      itemModalEl.hidden = false;
      itemModalEl.setAttribute('aria-hidden', 'false');
    }

    function stepItemModal(delta) {
      if (!activeItem || activeItemContext.length <= 1) return;
      const idx = activeItemContext.findIndex(
        entry => entry.item.id === activeItem.item.id && entry.vol.slug === activeItem.vol.slug
      );
      if (idx < 0) return;
      const nextIdx = (idx + delta + activeItemContext.length) % activeItemContext.length;
      activeItem = activeItemContext[nextIdx];
      renderItemModal();
    }

    function closeItemModal() {
      activeItem = null;
      if (!itemModalEl) return;
      itemModalEl.hidden = true;
      itemModalEl.setAttribute('aria-hidden', 'true');
    }

    function openLightbox(src, alt) {
      if (!src) return;
      ensureModalHost();
      lightboxState = { src, alt: alt || '' };
      const img = lightboxEl.querySelector('img');
      img.src = src;
      img.alt = alt || '';
      lightboxEl.hidden = false;
      lightboxEl.setAttribute('aria-hidden', 'false');
    }

    function closeLightbox() {
      lightboxState = null;
      if (!lightboxEl) return;
      const img = lightboxEl.querySelector('img');
      if (img) img.removeAttribute('src');
      lightboxEl.hidden = true;
      lightboxEl.setAttribute('aria-hidden', 'true');
    }

    function closeModals() {
      closeLightbox();
      closeItemModal();
      closeVolumeModal();
    }

    function hasOpenModal() {
      return Boolean(
        (lightboxEl && !lightboxEl.hidden)
        || (itemModalEl && !itemModalEl.hidden)
        || (volModalEl && !volModalEl.hidden)
      );
    }

    function handleEscape() {
      if (lightboxEl && !lightboxEl.hidden) {
        closeLightbox();
        return true;
      }
      if (itemModalEl && !itemModalEl.hidden) {
        closeItemModal();
        return true;
      }
      if (volModalEl && !volModalEl.hidden) {
        closeVolumeModal();
        return true;
      }
      return false;
    }

    function handleKeydown(event) {
      if (!itemModalEl || itemModalEl.hidden) return false;
      if (lightboxEl && !lightboxEl.hidden) return false;
      if (event.key === 'ArrowLeft') {
        event.preventDefault();
        stepItemModal(-1);
        return true;
      }
      if (event.key === 'ArrowRight') {
        event.preventDefault();
        stepItemModal(1);
        return true;
      }
      return false;
    }

    async function flashButtonCopy(button, text, originalLabel) {
      if (!text) return;
      try {
        await copyText(text);
        if (button) {
          button.textContent = '已复制';
          window.setTimeout(() => {
            if (button.isConnected) button.textContent = originalLabel;
          }, 1200);
        }
      } catch (err) {
        showError?.(err);
      }
    }

    function handleDragStartFromElement(event) {
      const tile = event.target?.closest?.('[data-mio-open-item][data-mio-vol]');
      if (!tile) return;
      const { vol, item } = findVolumeAndItem(tile.dataset.mioVol || '', tile.dataset.mioOpenItem || '');
      if (!vol || !item || !item.tileUrl) {
        event.preventDefault();
        return;
      }
      const payload = buildCanvasPayloadForItem(vol, item);
      event.dataTransfer.effectAllowed = 'copy';
      event.dataTransfer.setData('application/x-desktop-history-image', JSON.stringify(payload));
      event.dataTransfer.setData('application/x-desktop-gallery-images', JSON.stringify([payload]));
      try {
        event.dataTransfer.setData('text/uri-list', new URL(payload.imageUrl, window.location.origin).href);
      } catch (e) {}
    }

    function handleImageFallback(event) {
      const img = event.target;
      if (!img || img.tagName !== 'IMG') return;
      const fallback = img.dataset.fallback || '';
      if (fallback && img.src !== fallback) {
        img.removeAttribute('data-fallback');
        img.src = fallback;
      }
    }

    function bindGridEvents() {
      if (!root || !gridController) return;
      const signal = gridController.signal;
      root.addEventListener('error', handleImageFallback, { capture: true, signal });
      root.addEventListener('dragstart', handleDragStartFromElement, { signal });
      root.addEventListener('click', event => {
        const seriesBtn = event.target?.closest?.('[data-mio-series]');
        if (seriesBtn) {
          series = seriesBtn.dataset.mioSeries || 'all';
          paintWorkspace();
          return;
        }
        const actionBtn = event.target?.closest?.('[data-mio-action]');
        if (actionBtn) {
          const action = actionBtn.dataset.mioAction;
          if (action === 'toggle-mode') {
            mode = mode === 'volumes' ? 'flat' : 'volumes';
            paintWorkspace();
          } else if (action === 'sync') {
            startSync().catch(showError);
          } else if (action === 'stop-sync') {
            stopSync().catch(showError);
          } else if (action === 'check-updates') {
            runUpdateCheck({ silent: false }).catch(showError);
          } else if (action === 'reload') {
            loadLibrary({ checkUpdates: false }).catch(showError);
          }
          return;
        }
        const itemBtn = event.target?.closest?.('[data-mio-open-item]');
        if (itemBtn) {
          openItemModal(
            itemBtn.dataset.mioVol || '',
            itemBtn.dataset.mioOpenItem || '',
            buildFlatNavigationContext(getFilteredList())
          );
          return;
        }
        const volCard = event.target?.closest?.('[data-mio-open-vol]');
        if (volCard) {
          openVolumeModal(volCard.dataset.mioOpenVol || '');
        }
      }, { signal });
      root.addEventListener('keydown', event => {
        const volCard = event.target?.closest?.('.desk-mio-vol-card[data-mio-open-vol]');
        if (!volCard) return;
        if (event.key === 'Enter' || event.key === ' ') {
          event.preventDefault();
          openVolumeModal(volCard.dataset.mioOpenVol || '');
        }
      }, { signal });
    }

    function bindModalEvents() {
      if (!modalHost) return;
      modalController?.abort();
      modalController = new AbortController();
      const signal = modalController.signal;

      modalHost.addEventListener('error', handleImageFallback, { capture: true, signal });
      modalHost.addEventListener('dragstart', handleDragStartFromElement, { signal });
      modalHost.addEventListener('click', event => {
        if (event.target?.closest?.('[data-mio-close-lightbox]') || event.target === lightboxEl) {
          closeLightbox();
          return;
        }
        if (event.target?.closest?.('[data-mio-close-item]')) {
          closeItemModal();
          return;
        }
        if (event.target?.closest?.('[data-mio-close-vol]')) {
          closeVolumeModal();
          return;
        }
        const lbTrigger = event.target?.closest?.('[data-mio-lightbox-src]');
        if (lbTrigger) {
          openLightbox(lbTrigger.dataset.mioLightboxSrc || '', lbTrigger.dataset.mioLightboxAlt || '');
          return;
        }
        const stepBtn = event.target?.closest?.('[data-mio-step-item]');
        if (stepBtn) {
          stepItemModal(Number(stepBtn.dataset.mioStepItem || 0));
          return;
        }
        const openItemBtn = event.target?.closest?.('[data-mio-open-item]');
        if (openItemBtn) {
          openItemModal(openItemBtn.dataset.mioVol || '', openItemBtn.dataset.mioOpenItem || '');
          return;
        }
        const sendSheetBtn = event.target?.closest?.('[data-mio-send-sheet]');
        if (sendSheetBtn) {
          const { vol } = findVolumeAndItem(sendSheetBtn.dataset.mioSendSheet || '');
          if (vol && vol.sheetUrl) {
            closeModals();
            Promise.resolve(sendToCanvas?.([buildCanvasPayloadForSheet(vol)], { closeGallery: true }))
              .catch(showError);
          }
          return;
        }
        const tokenBtn = event.target?.closest?.('[data-mio-copy-token]');
        if (tokenBtn) {
          const token = tokenBtn.dataset.mioCopyToken || '';
          if (token) {
            copyText(token)
              .then(() => notify?.(`已复制标签：${token}`))
              .catch(showError);
          }
          return;
        }
        const copyBtn = event.target?.closest?.('[data-mio-copy]');
        if (copyBtn && activeItem) {
          const kind = copyBtn.dataset.mioCopy;
          const prefix = library?.prefix || DEFAULT_PREFIX;
          const negative = library?.negative || DEFAULT_NEGATIVE;
          const zhSentence = resolvePromptZh(activeItem.item, library?.tagdict || {});
          const origText = copyBtn.textContent;
          if (kind === 'prompt') {
            flashButtonCopy(copyBtn, activeItem.item.prompt || '', origText);
          } else if (kind === 'full') {
            const text = activeItem.item.prompt ? `${prefix}, ${activeItem.item.prompt}` : prefix;
            flashButtonCopy(copyBtn, text, origText);
          } else if (kind === 'zh') {
            flashButtonCopy(copyBtn, zhSentence, origText);
          } else if (kind === 'negative') {
            flashButtonCopy(copyBtn, negative, origText);
          }
          return;
        }
        const itemActionBtn = event.target?.closest?.('[data-mio-item-action]');
        if (itemActionBtn && activeItem) {
          const action = itemActionBtn.dataset.mioItemAction;
          const payload = buildCanvasPayloadForItem(activeItem.vol, activeItem.item);
          if (action === 'send-canvas') {
            closeModals();
            Promise.resolve(sendToCanvas?.([payload], { closeGallery: true })).catch(showError);
          } else if (action === 'apply-prompt') {
            try {
              applyPrompt?.(payload);
              closeModals();
              closeGallery?.();
              notify?.(`已套用提示词：${activeItem.item.name}`);
            } catch (err) {
              showError?.(err);
            }
          }
        }
      }, { signal });

      window.addEventListener('keydown', handleKeydown, { signal });
    }

    function mount(container, options = {}) {
      unmount();
      root = container;
      if (options.query !== undefined) query = String(options.query || '');
      root.classList.add('desk-gallery-mio');
      gridController = new AbortController();
      bindGridEvents();
      paintWorkspace();
      return loadLibrary({ checkUpdates: Boolean(options.checkUpdates) });
    }

    function unmount() {
      loadRequestId += 1;
      stopSyncPolling();
      gridController?.abort();
      gridController = null;
      closeModals();
      modalController?.abort();
      modalController = null;
      modalHost?.remove?.();
      modalHost = null;
      volModalEl = null;
      itemModalEl = null;
      lightboxEl = null;
      root?.classList.remove('desk-gallery-mio');
      root = null;
    }

    function setQuery(nextQuery) {
      const clean = String(nextQuery || '');
      if (query === clean) return;
      query = clean;
      paintWorkspace();
    }

    return Object.freeze({
      mount,
      unmount,
      mounted: () => Boolean(root?.isConnected),
      refresh: options => loadLibrary(options),
      setQuery,
      closeModals,
      hasOpenModal,
      handleEscape
    });
  }

  window.DesktopGalleryMio = Object.freeze({
    create,
    normalizeLibrary,
    normalizeUpdateInfo,
    filterVolumes,
    buildPromptTokens,
    resolvePromptZh,
    safeHttpUrl
  });
})();
