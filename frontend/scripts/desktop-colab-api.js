// Authenticated Google Colab runtime API client. OAuth tokens and management secrets stay server-side.
(function () {
  const CAMEL_TO_SNAKE = Object.freeze({
    idleTimeoutMinutes: 'idle_timeout_minutes',
    raceAccounts: 'race_accounts',
    retryInterval: 'retry_interval',
    sessionId: 'session_id',
    serverBundleDir: 'server_bundle_dir',
    persistentWake: 'persistent_wake',
    defaultGpu: 'default_gpu'
  });

  function toSnakePayload(payload) {
    if (!payload || typeof payload !== 'object' || Array.isArray(payload)) return {};
    const out = {};
    Object.entries(payload).forEach(([key, value]) => {
      if (value === undefined) return;
      const mapped = CAMEL_TO_SNAKE[key] || key.replace(/([A-Z])/g, ch => `_${ch.toLowerCase()}`);
      if (!(mapped in out) || key === mapped) {
        out[mapped] = value;
      }
    });
    return out;
  }

  const req = (path, options) => api.json('/api/colab/' + path, options);
  const post = (path, body) => req(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body === undefined ? {} : body)
  });

  window.DesktopColabAPI = Object.freeze({
    status: (refresh = false) => req(refresh ? 'status?refresh=1' : 'status'),
    oauthStart: () => post('oauth/start'),
    oauthFinish: (sessionId, code) => post('oauth/finish', toSnakePayload({
      session_id: String(sessionId || ''),
      code: String(code || '')
    })),
    switchAccount: email => post('accounts/switch', { email: String(email || '') }),
    deleteAccount: email => post('accounts/delete', { email: String(email || '') }),
    importLocalAccounts: () => post('accounts/import-local'),
    wake: body => post('runtime/wake', toSnakePayload(body)),
    cancelWake: () => post('runtime/wake/cancel'),
    recover: body => post('runtime/recover', toSnakePayload(body)),
    stop: body => post('runtime/stop', toSnakePayload(body))
  });
})();
