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
