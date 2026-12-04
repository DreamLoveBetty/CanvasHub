// Independent Web account UI. Cookie input is transient; scheduling belongs to server.
(function () {
  const GEMINI_APP_URL = 'https://gemini.google.com/app';

  function create({request, escapeHtml, onRender}) {
    let status = null, busy = false, profiles = [], selectedProfile = '', jsonOpen = false;
    let browserFeedback = {text: '', error: false};
    let jsonFeedback = {text: '', error: false};
    let accountFeedback = {text: '', error: false};
    let reauthGuide = null;
    const esc = escapeHtml;
    const names = {available:'可用', unchecked:'待检查', busy:'使用中', cooldown:'冷却中', requires_relogin:'需更新登录态', disabled:'已停用'};
    const button = (action, label, attrs='') => `<button type="button" data-google-web-action="${action}" ${attrs}${busy?' disabled':''}>${label}</button>`;
    const renderFeedback = fb => fb?.text
      ? `<p class="desk-google-web-feedback${fb.error?' desk-google-web-error':''}" role="${fb.error?'alert':'status'}">${esc(fb.text)}</p>`
      : '';

    function targetProfile() {
      if (selectedProfile && (!profiles.length || profiles.some(p => p.id === selectedProfile))) {
        return selectedProfile;
      }
      if (profiles.length) return String(profiles[0].id || '');
      const fromAccount = (status?.items || []).find(item => item && item.source_profile);
      return fromAccount ? String(fromAccount.source_profile) : '';
    }

    function isExpiredAuthError(error) {
      return error?.errorCode === 'web_auth_expired'
        || /未找到已登录的 Gemini|Web 登录态已失效/.test(error?.message || '');
    }

    function guideCopy(reason, profile) {
      const target = profile ? `Chrome (${profile})` : '对应 Chrome 用户';
      if (reason === 'login_wall') {
        return `${target} 打开 Gemini 时跳转到了登录页，请先在浏览器完成 Google / Gemini 登录。`;
      }
      if (reason === 'missing_fields') {
        return `未检测到有效 Gemini 会话，请在 ${target} 中打开并刷新一次 Gemini 页面后再重试。`;
      }
      if (reason === 'slot_mismatch') {
        return `检测到浏览器 Google 账号顺序已变化，请刷新 ${target} 的 Gemini 页面后重新导入同步。`;
      }
      if (reason === 'requires_relogin') {
        return '已有 Web 账号的登录态已过期；重新导入会原地更新凭证并保留统计，无需删除旧账号。';
      }
      return `所选会话未找到已登录的 Gemini 账号，请先在 ${target} 确认已进入 Gemini 对话页后重试。`;
    }

    function renderGuide(canBrowserImport) {
      const items = status?.items || [];
      const staleAccount = items.find(item => item.state === 'requires_relogin');
      const activeGuide = reauthGuide || (staleAccount ? {
        reason: 'requires_relogin',
        profile: staleAccount.source_profile || targetProfile(),
        message: staleAccount.last_error || ''
      } : null);
      if (!activeGuide) return '';
      const profile = activeGuide.profile || targetProfile();
      const step1 = canBrowserImport && profile
        ? button('browser-open', `1. 在 Chrome (${esc(profile)}) 打开 Gemini 登录`, `class="is-primary" data-google-web-profile="${esc(profile)}" `)
        : `<a class="desk-google-web-guide__link" href="${GEMINI_APP_URL}" target="_blank" rel="noopener noreferrer">1. 打开 Gemini 登录页</a>`;
      const step2 = canBrowserImport && profile
        ? button('browser-reimport', '2. 我已登录，重新导入', `data-google-web-profile="${esc(profile)}" `)
        : canBrowserImport
          ? button('browser-profiles', '2. 选择 Chrome Profile 重试')
          : button('focus-json', '2. 粘贴新 Cookie JSON 导入');
      return `<div class="desk-google-web-guide" data-google-web-guide>
        <strong>恢复 Gemini 登录态</strong>
        <p>${esc(guideCopy(activeGuide.reason, profile))}</p>
        <div class="desk-google-web-actions desk-settings-form__actions desk-google-web-guide__steps">${step1}${step2}</div>
      </div>`;
    }

    function render() {
      const items = status?.items || [];
      const canBrowserImport = !!status?.capabilities?.browser_import;
      const activeProfile = targetProfile();
      const showJson = !canBrowserImport || jsonOpen || !!jsonFeedback.text;
      const accounts = items.map(account => {
        const attrs = `data-google-web-id="${esc(account.id)}"`;
        const cooldown = account.state === 'cooldown' ? ` · ${Math.max(0,Math.ceil((account.cooldown_until*1000-Date.now())/1000))} 秒` : '';
        const name=account.display_name||account.email||account.label||'Web 账号';
        const identity=[account.display_name&&account.email, (account.display_name||account.email)&&account.label].filter(Boolean);
        if(Number.isInteger(account.authuser))identity.push(`Google 账号 ${account.authuser+1}`);
        return `<div class="desk-google-web-account">
          <div class="desk-google-web-account__head"><strong>${esc(name)}</strong><span>${esc(names[account.state] || '未知')}${cooldown}</span></div>
          ${identity.length?`<p>${identity.map(esc).join(' · ')}</p>`:''}
          <div class="desk-google-web-account__actions desk-settings-form__actions"><small>成功 ${Number(account.success_count||0)} · 额度未知</small>
            ${button('account-check','检查登录态',attrs)}
            ${button('account-expand','识别同会话账号',attrs)}
            ${button('account-update',account.enabled?'停用':'启用',attrs+` data-google-web-enabled="${!account.enabled}"`)}
            ${button('account-delete','删除',attrs)}
          </div>
          ${account.last_error?`<p class="desk-google-web-error">${esc(account.last_error)}</p>`:''}
        </div>`;
      }).join('');
      const guideHtml = renderGuide(canBrowserImport);
      const browserSection = canBrowserImport ? `<div class="desk-google-web-browser">
          <div class="desk-google-web-actions desk-settings-form__actions">${button('browser-profiles','从服务端本机 Chrome 导入')}</div>
          ${profiles.length?`<select class="desk-select" data-google-web-profile aria-label="服务端 Chrome Profile">${profiles.map(p=>`<option value="${esc(p.id)}"${p.id===activeProfile?' selected':''}>${esc(p.label)}</option>`).join('')}</select><div class="desk-google-web-actions desk-settings-form__actions">${button('browser-import','导入所选 Profile','class="is-primary" ')}</div>`:''}
          ${renderFeedback(browserFeedback)}
          ${guideHtml}
          <p>Profile 是 Chrome 用户目录，不是 Google 账号。导入会分别识别该用户内已登录的 Google 账号；已有会话也可点击「识别同会话账号」，无需重读 Chrome。如出现系统授权，请在服务端本机完成。</p>
        </div>
        <div class="desk-google-web-actions desk-settings-form__actions desk-google-web-json-toggle">${button('toggle-json', showJson ? '收起手动 Cookie JSON 导入' : '手动导入 Cookie JSON（备选）')}</div>` : '';
      const importSection = `<section class="desk-google-web-import"${showJson?'':' hidden'}><strong>添加 Web 账号 · 导入 Cookie JSON</strong><div class="desk-google-web-import__body">
          <label>账号名称（可选）<input type="text" class="desk-input" maxlength="120" data-google-web-label autocomplete="off"></label>
          <textarea class="desk-settings-textarea" rows="4" data-google-web-cookies autocomplete="off" spellcheck="false" aria-label="Web Cookie JSON" placeholder="粘贴浏览器导出的 Cookie JSON，保存后不回显"></textarea>
          <div class="desk-google-web-actions desk-settings-form__actions">${button('file-pick','选择 JSON 文件')}${button('accounts-import','导入 Cookie','class="is-primary" ')}<input type="file" accept=".json,application/json" data-google-web-file hidden></div>
          ${renderFeedback(jsonFeedback)}
          <p>Cookie 仅保存在服务端；不写入浏览器设置或工作流。支持单账号 Cookie 导出，或 accounts 多账号列表。</p>
        </div></section>`;
      return `<section class="desk-google-web" data-google-web-panel aria-busy="${busy}">
        <div class="desk-google-web-toolbar"><div><p>${status?`${status.enabled?'已启用':'已关闭'} · ${items.length} 个账号 · 可用 ${Number(status.stats?.available||0)} · 使用中 ${Number(status.stats?.inflight||0)}`:'未连接'}</p></div>
          <div class="desk-google-web-actions desk-settings-form__actions">${button('config',status?.enabled?'关闭':'启用',status?'':'disabled ')}${button('status','刷新')}</div></div>
        <p>在模型节点的「线路」选择 Gemini Web。账号由服务端自动调度，不影响 Google OAuth。点击「检查登录态」可识别实际名称和邮箱，不消耗生图额度。</p>
        ${status?.capabilities?.backend_available===false?'<p class="desk-google-web-error">Web 运行依赖未安装，请在服务端安装 Web 依赖并重启账号服务。</p>':''}
        ${renderFeedback(accountFeedback)}
        ${canBrowserImport ? '' : guideHtml}
        ${browserSection}
        ${importSection}
        <div class="desk-google-web-accounts">${accounts||'<p>暂无 Web 账号，请先导入 Cookie。</p>'}</div>
      </section>`;
    }

    function actionZone(action) {
      if (action === 'browser-profiles' || action === 'browser-import' || action === 'browser-reimport' || action === 'browser-open') return 'browser';
      if (action === 'accounts-import') return 'json';
      return 'account';
    }

    function setZoneFeedback(zone, text, error = false) {
      const next = {text, error};
      if (zone === 'browser') browserFeedback = next;
      else if (zone === 'json') jsonFeedback = next;
      else accountFeedback = next;
    }

    async function run(action, body) {
      if (busy) return;
      const backendAction = action === 'browser-reimport' ? 'browser-import' : action;
      const zone = actionZone(action);
      busy = true;
      const pendingText = backendAction==='browser-profiles'?'正在读取服务端 Chrome Profile 列表…'
        :backendAction==='browser-import'?'正在读取 Chrome 并识别其中的 Google 账号，如出现 macOS 授权弹窗，请在服务端电脑完成。'
        :backendAction==='browser-open'?`正在拉起 Chrome (${body?.profile || ''}) 打开 Gemini 登录页…`
        :backendAction==='account-expand'?'正在识别该会话中的 Google 账号，不消耗生图额度…'
        :backendAction==='status'?'':'处理中…';
      if (pendingText) setZoneFeedback(zone, pendingText, false);
      else if (zone === 'account') accountFeedback = {text: '', error: false};
      if(backendAction==='browser-profiles')profiles=[];
      onRender();
      try {
        const result = await request(backendAction, body);
        if (backendAction==='browser-profiles') {
          profiles=result.items||[];
          if (profiles.length && !profiles.some(p => p.id === selectedProfile)) {
            selectedProfile = String(profiles[0].id || '');
          }
          setZoneFeedback('browser', profiles.length?`找到 ${profiles.length} 个 Chrome Profile，请选择一个 Profile，再点击「导入所选 Profile」。`:'服务端未找到可导入的 Chrome Profile。', false);
        } else if (backendAction==='browser-open') {
          const openedProfile = result?.profile || body?.profile || targetProfile();
          setZoneFeedback('browser', `已在 Chrome (${openedProfile}) 中打开 Gemini，请完成登录（或刷新页面）后点击下方「我已登录，重新导入」。`, false);
        } else {
          status=result;
          if (Number.isInteger(result.imported)) {
            reauthGuide = null;
            accountFeedback = {text: '', error: false};
            setZoneFeedback(zone, `已导入 ${result.imported} 个 Google 账号（已同步登录态）；可分别检查登录态。`, false);
          } else {
            if (backendAction === 'account-check' && !(status?.items || []).some(a => a.state === 'requires_relogin')) {
              reauthGuide = null;
            }
            setZoneFeedback(zone, backendAction==='status'?'':'已完成', false);
          }
        }
      } catch(error) {
        if (backendAction === 'browser-open') {
          const fallbackProfile = body?.profile || targetProfile();
          if (error?.errorCode !== 'invalid_profile') {
            if (typeof window !== 'undefined' && typeof window.open === 'function') {
              try { window.open(GEMINI_APP_URL, '_blank', 'noopener,noreferrer'); } catch (_) {}
            }
            setZoneFeedback('browser', `未能自动拉起本机 Chrome，请手动在 Chrome (${fallbackProfile || '当前用户'}) 打开 Gemini 完成登录后点击「我已登录，重新导入」。`, false);
          } else {
            setZoneFeedback('browser', error.message || '请选择服务端可用的 Chrome Profile', true);
          }
          return;
        }
        setZoneFeedback(zone, error.message||'Web 账号操作失败', true);
        if (isExpiredAuthError(error)) {
          reauthGuide = {
            reason: error?.details?.discovery?.primary_reason || '',
            profile: body?.profile || targetProfile(),
            message: error.message || ''
          };
        }
      } finally {
        busy=false;
        onRender();
      }
    }

    function importBody(raw, label) {
      return {accounts:Array.isArray(raw?.accounts)?raw.accounts:[{label,cookies:raw}]};
    }

    function handleClick(event) {
      const control=event.target.closest('[data-google-web-action]');
      if(!control)return false;
      event.preventDefault();if(busy||control.disabled)return true;
      const action=control.dataset.googleWebAction, panel=control.closest('[data-google-web-panel]');
      if(action==='file-pick'){panel.querySelector('[data-google-web-file]')?.click();return true;}
      if(action==='toggle-json'){jsonOpen=!jsonOpen;onRender();return true;}
      if(action==='focus-json'){
        jsonOpen=true;
        onRender();
        const box = (typeof document !== 'undefined' && document.querySelector?.('[data-google-web-cookies]')) || panel.querySelector?.('[data-google-web-cookies]');
        box?.focus?.();
        return true;
      }
      let body=action==='status'?undefined:{};
      if(action==='config')body.enabled=!status?.enabled;
      if(action==='accounts-import') {
        const input=panel.querySelector('[data-google-web-cookies]');
        const rawText=String(input?.value||'').trim();
        if(!rawText){jsonFeedback={text:'请先粘贴有效的 Cookie JSON 或选择 JSON 文件。',error:true};onRender();return true;}
        try {body=importBody(JSON.parse(rawText),panel.querySelector('[data-google-web-label]')?.value||'');}
        catch(_){jsonFeedback={text:'请输入有效的 Cookie JSON。',error:true};onRender();return true;}
        input.value='';
      }
      if(action==='browser-import'||action==='browser-reimport'||action==='browser-open'){
        const chosen=control.dataset.googleWebProfile||panel.querySelector?.('[data-google-web-profile]')?.value||targetProfile();
        if(chosen)selectedProfile=chosen;
        body.profile=chosen;
      }
      if(action.startsWith('account-')){
        body.account_id=control.dataset.googleWebId;
        if(action==='account-update')body.enabled=control.dataset.googleWebEnabled==='true';
        if(action==='account-delete'&&!window.confirm('仅删除此 Web 账号的本地 Cookie？不会删除 OAuth 或 GPT 授权。'))return true;
      }
      void run(action,body);return true;
    }

    function handleChange(event) {
      const profileSelect=event.target.closest('[data-google-web-profile]');
      if(profileSelect){
        selectedProfile=String(profileSelect.value||'');
        if(reauthGuide)reauthGuide={...reauthGuide, profile:selectedProfile};
        onRender();
        return true;
      }
      const input=event.target.closest('[data-google-web-file]');if(!input)return false;
      const file=input.files?.[0], panel=input.closest('[data-google-web-panel]');
      if(file&&!busy)void (async()=>{
        try {if(file.size>2*1024*1024)throw Error();const raw=JSON.parse(await file.text());
          await run('accounts-import',importBody(raw,panel.querySelector('[data-google-web-label]')?.value||''));
        }catch(_){jsonFeedback={text:'请选择不超过 2 MB 的有效 Cookie JSON。',error:true};onRender();}
        finally{input.value='';}
      })();
      return true;
    }

    return {render,handleClick,handleChange,refresh:()=>run('status'),isEnabled:()=>!!status?.enabled};
  }
  window.DesktopGoogleWeb={create};
})();
