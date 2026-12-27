// Bound the entire read, including interceptor waits before/after the HTTP call.
export function startDirectoryRequest<T>(
  read: (signal: AbortSignal) => Promise<T>,
  timeoutMs = 15_000,
) {
  const controller = new AbortController();
  const { signal } = controller;
  const timer = setTimeout(() => controller.abort(new Error("Client register timed out.")), timeoutMs);
  const result = new Promise<T>((resolve, reject) => {
    signal.addEventListener("abort", () => reject(signal.reason), { once: true });
    read(signal).then(resolve, reject);
  }).finally(() => clearTimeout(timer));
  return { result, cancel: () => controller.abort() };
}
