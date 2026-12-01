// Authenticated Google Colab runtime API client. OAuth tokens and management secrets stay server-side.
(function () {
  const req = (path, options) => api.json('/api/colab/' + path, options);
  const post = (path, body) => req(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body === undefined ? {} : body)
  });

  window.DesktopColabAPI = Object.freeze({
    status: (refresh = false) => req(refresh ? 'status?refresh=1' : 'status'),
    oauthStart: () => post('oauth/start'),
    oauthFinish: (sessionId, code) => post('oauth/finish', {
      session_id: String(sessionId || ''),
      code: String(code || '')
    }),
    switchAccount: email => post('accounts/switch', { email: String(email || '') }),
    deleteAccount: email => post('accounts/delete', { email: String(email || '') }),
    importLocalAccounts: () => post('accounts/import-local'),
    wake: body => post('runtime/wake', body || {}),
    cancelWake: () => post('runtime/wake/cancel'),
    recover: body => post('runtime/recover', body || {}),
    stop: body => post('runtime/stop', body || {})
  });
})();
