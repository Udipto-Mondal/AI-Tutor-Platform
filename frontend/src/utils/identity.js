/**
 * Per-browser identity.
 *
 * Each browser gets its own anonymous id on first visit, kept in localStorage and
 * sent to the server as X-User-Id on every /api request. The server keeps each
 * id's documents, Mastery and study plan apart, so visitors never see or delete
 * each other's work. (Clearing site data starts a fresh, empty profile.)
 */

const KEY = 'leo_user_id';

function newId() {
  const bytes = new Uint8Array(12);
  (window.crypto || window.msCrypto).getRandomValues(bytes);
  return 'u_' + Array.from(bytes, b => b.toString(16).padStart(2, '0')).join('');
}

export function getUserId() {
  try {
    let id = localStorage.getItem(KEY);
    if (!id || !/^u_[A-Za-z0-9_-]{8,64}$/.test(id)) {
      id = newId();
      localStorage.setItem(KEY, id);
    }
    return id;
  } catch {
    return 'u_' + 'anonymous00';
  }
}

/** Add X-User-Id to every same-origin /api request, without touching each call site. */
export function installApiIdentity() {
  if (window.__leoFetchPatched) return;
  const original = window.fetch.bind(window);
  window.fetch = (input, init = {}) => {
    const url = typeof input === 'string' ? input : (input && input.url) || '';
    const isApi = url.startsWith('/api/') || url.startsWith(window.location.origin + '/api/');
    if (!isApi) return original(input, init);
    const headers = new Headers(init.headers || (typeof input !== 'string' ? input.headers : undefined) || {});
    headers.set('X-User-Id', getUserId());
    return original(input, { ...init, headers });
  };
  window.__leoFetchPatched = true;
}
