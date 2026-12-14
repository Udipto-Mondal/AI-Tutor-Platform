/**
 * The free server forgets everything when it restarts. The browser keeps a copy of
 * its own Mastery profile and gives it back to the server when the server has none.
 */
export const MASTERY_COPY_KEY = 'leo_mastery_copy';

export function saveMasteryCopy(profile) {
  try {
    if (profile?.topic_breakdown?.length) localStorage.setItem(MASTERY_COPY_KEY, JSON.stringify(profile));
  } catch { /* storage full */ }
}

export function readMasteryCopy() {
  try { return JSON.parse(localStorage.getItem(MASTERY_COPY_KEY) || 'null'); } catch { return null; }
}

/** Fetch this browser's Mastery; restore it on the server first if the server lost it. */
export async function loadMastery() {
  const res = await fetch('/api/analytics/mastery/default_student');
  if (!res.ok) throw new Error(`mastery ${res.status}`);
  let data = await res.json();
  if (!data?.topic_breakdown?.length) {
    const copy = readMasteryCopy();
    if (copy?.topic_breakdown?.length) {
      const r = await fetch('/api/analytics/mastery/restore', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(copy)
      });
      if (r.ok) data = await r.json();
    }
  }
  saveMasteryCopy(data);
  return data;
}
