// Store only a request UUID and its expiry. The key partitions the tab by
// staff, company, branch and role. The API independently enforces access.
const prefix = "loanhub:registration-status:v1:";
const lifetime = 30 * 60 * 1000;
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

export function rememberSubmission(scope: string, id: string) {
  if (!uuid.test(id)) return false;
  try {
    sessionStorage.setItem(prefix + scope + ":" + id, String(Date.now() + lifetime));
    return true;
  } catch {
    // Storage may be disabled. In-memory recovery still works.
    return false;
  }
}

export function forgetSubmission(scope: string, id: string) {
  try {
    sessionStorage.removeItem(prefix + scope + ":" + id);
  } catch {
    // A storage restriction must never change a successful save into an error.
  }
}

export function pendingSubmissions(scope: string) {
  const result: {id: string; expires: number}[] = [];
  const keyPrefix = prefix + scope + ":";
  try {
    const now = Date.now();
    for (let index = sessionStorage.length - 1; index >= 0; index--) {
      const key = sessionStorage.key(index);
      if (!key?.startsWith(prefix)) continue;
      const expires = Number(sessionStorage.getItem(key));
      const id = key.slice(key.lastIndexOf(":") + 1);
      if (!uuid.test(id) || !Number.isSafeInteger(expires) || expires <= now || expires > now + lifetime) {
        sessionStorage.removeItem(key);
      } else if (key.startsWith(keyPrefix) && key === keyPrefix + id) {
        result.push({id, expires});
      }
    }
  } catch {
    return [];
  }
  return result.sort((a, b) => a.expires - b.expires);
}
