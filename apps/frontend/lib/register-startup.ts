// Defer only the first background reads on a hard register navigation.
// Socket messages, manual refreshes and subsequent navigation are unaffected.
let painted = false;
const ready = "loanhub:register-rendered";

export function registerPainted() {
  if (painted) return;
  painted = true;
  window.dispatchEvent(new Event(ready));
}

export function afterRegisterPaint(task: () => void) {
  if (painted || window.location.pathname !== "/company/clients") {
    const timer = window.setTimeout(task, 0);
    return () => window.clearTimeout(timer);
  }
  // Never depend on a successful directory read to start chat or notifications.
  const release = () => {
    cancel();
    task();
  };
  const timer = window.setTimeout(release, 1800);
  const cancel = () => {
    window.clearTimeout(timer);
    window.removeEventListener(ready, release);
  };
  window.addEventListener(ready, release, { once: true });
  return cancel;
}
