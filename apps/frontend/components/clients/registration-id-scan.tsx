"use client";

import {useEffect, useRef, useState} from "react";
import {api, resolveApiBaseUrl} from "@/lib/api";
import {Button} from "@/components/ui/button";
import {getErrorMessage} from "@/utils/apiError";

let lastProbe = -Infinity;

// Establish the credentialed API connection while the file picker is open.
// Never send a document or wait for this request before starting a scan.
function prepareScanConnection() {
  const now = performance.now();
  if (now - lastProbe < 30_000) return;
  const base = resolveApiBaseUrl();
  if (!URL.canParse?.(base, window.location.href)) return;
  const origin = new URL(base, window.location.href).origin;
  if (origin === window.location.origin) return;
  lastProbe = now;
  const probe = new AbortController();
  const timeout = window.setTimeout(() => probe.abort(), 2500);
  void fetch(new URL("/health", origin), {
    method: "GET", credentials: "include", cache: "no-store",
    redirect: "error", referrerPolicy: "no-referrer", signal: probe.signal,
  }).catch(() => undefined).finally(() => window.clearTimeout(timeout));
}

type Details = {
  national_id: string;
  first_name?: string;
  last_name?: string;
  date_of_birth?: string;
  gender?: "male" | "female";
  nationality?: string;
};

export function RegistrationIdScan({onApply, attached, currentId}: {
  onApply: (details: Details, file: File) => void;
  attached?: File;
  currentId: string;
}) {
  const request = useRef<AbortController | null>(null);
  const [busy, setBusy] = useState(false);
  const [preview, setPreview] = useState<{details: Details; file: File} | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    const timer = window.setTimeout(prepareScanConnection, 0);
    return () => {
      window.clearTimeout(timer);
      request.current?.abort();
    };
  }, []);

  async function read(file: File) {
    request.current?.abort();
    setPreview(null);
    setError("");
    if (!/\.(pdf|jpe?g|png)$/i.test(file.name) || !file.size || file.size > 10 * 1024 * 1024) {
      setError("Choose a non-empty PDF, JPG or PNG up to 10 MB.");
      return;
    }
    const controller = new AbortController();
    request.current = controller;
    setBusy(true);
    try {
      const body = new FormData();
      body.append("identity", file);
      const {data} = await api.post<Details>("/company-clients/registration-id-scan", body, {
        signal: controller.signal, timeout: 45000,
      });
      if (!controller.signal.aborted) setPreview({details: data, file});
    } catch (err) {
      if (!controller.signal.aborted) setError(getErrorMessage(err, "Unable to read this ID. Enter details manually."));
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  const conflict = currentId.trim() && currentId.trim() !== preview?.details.national_id;
  return (
    <div className="space-y-3 rounded-xl border border-primary/30 bg-primary/5 p-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="min-w-0 flex-1">
          <p className="text-sm font-semibold">Fill from a Lesotho national ID</p>
          <p className="text-xs text-muted-foreground">Use the front of the card on page one. PDF, JPG or PNG up to 10 MB.</p>
          {attached && <p className="break-all text-xs">Attached for registration · {attached.name}</p>}
        </div>
        <label className="cursor-pointer rounded-lg bg-primary px-4 py-2 text-sm font-semibold text-primary-foreground focus-within:ring-2">
          <span role="status">{busy ? "Reading ID…" : "Choose ID"}</span>
          <input className="sr-only" type="file" onClick={prepareScanConnection} accept=".pdf,.jpg,.jpeg,.png" disabled={busy}
            onChange={e => {
              const file = e.currentTarget.files?.[0];
              e.currentTarget.value = "";
              if (file) void read(file);
            }}/>
        </label>
      </div>
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      {preview && <div className="space-y-3">
        <p className="text-sm font-medium">Compare these details with the original before applying them.</p>
        <dl className="grid gap-2 text-sm sm:grid-cols-3">
          {[
            ["National ID", preview.details.national_id], ["First name", preview.details.first_name],
            ["Last name", preview.details.last_name], ["Date of birth", preview.details.date_of_birth],
            ["Gender", preview.details.gender], ["Nationality", preview.details.nationality],
          ].map(([label, value]) => <div key={label}><dt className="text-xs text-muted-foreground">{label}</dt>
            <dd className="break-words font-semibold">{value || "Check manually"}</dd></div>)}
        </dl>
        {conflict ? <p role="alert">The ID number differs from the form. Check the card and start a fresh registration for a different person.</p>
          : <p className="text-xs">Applying replaces the fields read above and attaches this file as the ID. You can edit the form before saving.</p>}
        <div className="flex flex-wrap gap-2">
          <Button type="button" disabled={Boolean(conflict)} onClick={() => {
            onApply(preview.details, preview.file);
            setPreview(null);
          }}>Apply and attach ID</Button>
          <Button type="button" variant="outline" onClick={() => setPreview(null)}>Discard scan</Button>
        </div>
      </div>}
    </div>
  );
}
