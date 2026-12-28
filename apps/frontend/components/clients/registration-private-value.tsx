"use client";

import { useEffect, useState } from "react";

export function maskedIdentifier(raw?: string | null) {
  const value = raw?.trim();
  if (!value) return "";
  // Avoid showing most of a short passport number or a partial entry.
  const tail = value.length >= 8 ? value.slice(-4) : value.length >= 5 ? value.slice(-2) : "";
  return "••••" + tail;
}

function expireReveal(hide: () => void) {
  const timer = window.setTimeout(hide, 15000);
  window.addEventListener("blur", hide);
  window.addEventListener("pagehide", hide);
  document.addEventListener("visibilitychange", hide);
  return () => {
    window.clearTimeout(timer);
    window.removeEventListener("blur", hide);
    window.removeEventListener("pagehide", hide);
    document.removeEventListener("visibilitychange", hide);
  };
}

type Props = {
  label: string;
  value?: string | null;
  filename?: boolean;
  locked?: boolean;
};

export function RegistrationPrivateValue({ label, value, filename, locked }: Props) {
  if (!value?.trim()) return <>Not supplied</>;
  const masked = filename ? "File attached" : maskedIdentifier(value);
  if (locked) return <>{masked}</>;
  // A replacement document or identifier must start hidden even in the same row.
  return <Reveal key={value} label={label} value={value} masked={masked} />;
}

function Reveal({ label, value, masked }: { label: string; value: string; masked: string }) {
  const [visible, setVisible] = useState(false);
  useEffect(() => {
    if (visible) return expireReveal(() => setVisible(false));
  }, [visible]);

  return (
    <span className="inline-flex max-w-full flex-wrap items-center gap-x-2">
      <span className="min-w-0 break-all print:hidden" aria-live="polite">{visible ? value : masked}</span>
      <span className="hidden print:inline">{masked}</span>
      <button type="button" className="py-1 text-xs font-semibold text-primary underline underline-offset-4 focus-visible:ring-2 print:hidden"
        aria-label={visible ? `Hide ${label}` : `Show ${label} for 15 seconds`}
        onBlur={() => setVisible(false)}
        onClick={event => {
          event.currentTarget.focus({ preventScroll: true });
          setVisible(current => !current);
        }}>
        {visible ? "Hide" : "Show"}
      </button>
    </span>
  );
}
