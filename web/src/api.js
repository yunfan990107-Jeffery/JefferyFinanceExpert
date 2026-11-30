export async function apiFetch(path, opts = {}) {
  try {
    const resp = await fetch(path, opts);
    if (!resp.ok) throw new Error(resp.statusText);
    const json = await resp.json();
    return json.data ?? json;
  } catch (e) {
    console.warn('[API]', path, e.message);
    return null;
  }
}

export async function apiRequest(path, { preserveEnvelope = false, ...options } = {}) {
  const response = await fetch(path, options);
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(payload.error || payload.detail || response.statusText || '请求失败');
  }
  return preserveEnvelope ? payload : (payload.data ?? payload);
}
