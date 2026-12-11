// Authenticated API adapter for Ideogram 4.6 MLX BF16 (/api/ideogram46/*).
(function () {
  const get = path => api.json('/api/ideogram46/' + path);
  const post = (path, body) => api.json('/api/ideogram46/' + path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body || {}),
  });

  const submit = body => post('generate', body);

  async function uploadImage(blob, filename) {
    if (!(blob instanceof Blob) || !blob.size || blob.size > 32 * 1024 ** 2) {
      throw new Error('参考图须小于 32 MB');
    }
    const response = await api.request(
      '/api/ideogram46/upload?name=' + encodeURIComponent(filename || 'reference.png'),
      {
        method: 'POST',
        headers: { 'Content-Type': blob.type || 'application/octet-stream' },
        body: blob,
      }
    );
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || `HTTP ${response.status}`);
    return result;
  }

  async function sourceBlob(value) {
    const raw = String(value || '').trim();
    if (!raw) throw new Error('参考图地址为空');
    if (raw.startsWith('data:') || raw.startsWith('blob:')) return api.blob(raw);
    const url = new URL(raw, location.href);
    return url.origin === location.origin
      ? api.blob(url.pathname + url.search)
      : (await DesktopApi.importImageUrl(url.href)).blob;
  }

  let client;
  const getClient = () => client ||= DesktopTasks.createClient({
    domain: 'ideogram46',
    submit,
    progress: id => DesktopApi.getStatus(id),
    cancel: id => post('cancel', { task_id: id }),
  });

  const tasks = Object.freeze({
    submit: (...args) => getClient().submit(...args),
    progress: (...args) => getClient().progress(...args),
    cancel: (...args) => getClient().cancel(...args),
    result: (...args) => getClient().result(...args),
  });

  window.DesktopIdeogram46API = Object.freeze({
    status: (refresh = false) => get(refresh ? 'status?refresh=1' : 'status'),
    bindModels: body => post('bind-models', body),
    unload: () => post('unload', {}),
    previewMagicPrompt: body => post('magic-prompt', body),
    submit,
    cancel: taskId => post('cancel', { task_id: taskId }),
    job: id => DesktopApi.getStatus(id),
    uploadImage,
    sourceBlob,
    tasks,
  });
})();
