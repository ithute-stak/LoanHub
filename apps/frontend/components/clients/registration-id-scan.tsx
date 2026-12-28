"use client";

import {useEffect, useLayoutEffect, useRef, useState} from "react";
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

type ScanTiming = {
  start: number;
  sent: number;
  uploaded?: number;
  received: number;
  bytes: number;
  original: number;
};

function PreviewTiming({timing}: {timing: ScanTiming}) {
  const [paint, setPaint] = useState<number>();
  useLayoutEffect(() => {
    // A frame after commit allows the browser to paint the preview first.
    let frame = requestAnimationFrame(() => {
      frame = requestAnimationFrame(() => setPaint(performance.now()));
    });
    return () => cancelAnimationFrame(frame);
  }, [timing]);
  if (paint === undefined) return <div aria-hidden="true" className="h-4" />;
  const {start, sent, uploaded, received, bytes, original} = timing;
  const ms = (n: number) => Math.round(n) + " ms";
  return <details className="text-xs text-muted-foreground">
    <summary className="cursor-pointer">Scan timing · {ms(paint - start)}</summary>
    <p>Preparation {ms(sent - start)} · {uploaded === undefined
      ? "Request " + ms(received - sent)
      : "Upload " + ms(uploaded - sent) + " · Response wait " + ms(received - uploaded)}
      {" · "}Preview {ms(paint - received)}</p>
    <p>Sent {bytes} of {original} bytes. Upload includes connection setup. Response wait includes recognition.</p>
  </details>;
}

// Sending immediately avoids reading and packing the file on fast or unknown links.
function slowUploadLink() {
  const {connection} = navigator as Navigator & {connection?: {effectiveType?: string}};
  return ["slow-2g", "2g", "3g"].includes(connection?.effectiveType ?? "");
}

// Limit CPU and memory on large photos. The original stays in the preview.
async function previewPayload(file: File) {
  if (file.size < 256 * 1024 || file.size > 2 * 1024 * 1024 ||
      file.type !== "image/jpeg" || typeof CompressionStream === "undefined") return file;
  try {
    const stream = file.stream().pipeThrough(new CompressionStream("gzip"));
    const packed = await new Response(stream).blob();
    if (packed.size > 0 && packed.size <= file.size * 0.85) {
      return new File([packed], file.name, {type: file.type});
    }
  } catch {
    // Browsers without streaming compression still use the regular upload.
  }
  return file;
}

type Details = {
  national_id: string;
  first_name?: string;
  last_name?: string;
  date_of_birth?: string;
  gender?: "male" | "female";
  nationality?: string;
};

export function RegistrationIdScan({onApply, attached, currentId, onPendingChange}: {
  onPendingChange?: (pending: boolean) => void;
  onApply: (details: Details, file: File) => void;
  attached?: File;
  currentId: string;
}) {
  const request = useRef<AbortController | null>(null);
  const [busy, setBusy] = useState(false);
  const [preview, setPreview] = useState<{details: Details; file: File; timing: ScanTiming} | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    onPendingChange?.(busy || preview !== null);
    return () => onPendingChange?.(false);
  }, [busy, preview, onPendingChange]);
  useEffect(() => {
    const timer = window.setTimeout(prepareScanConnection, 0);
    return () => {
      window.clearTimeout(timer);
      request.current?.abort();
    };
  }, []);

  async function read(file: File) {
    const start = performance.now();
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
      const payload = slowUploadLink() ? await previewPayload(file) : file;
      if (controller.signal.aborted) return;
      if (payload !== file) body.append("preview_encoding", "gzip");
      body.append("identity", payload);
      const sent = performance.now();
      let uploaded: number | undefined;
      const {data} = await api.post<Details>("/company-clients/registration-id-scan", body, {
        signal: controller.signal, timeout: 45000,
        onUploadProgress(progress) {
          if (progress.total && progress.loaded === progress.total) {
            const stamp = progress.event?.timeStamp;
            const now = performance.now();
            uploaded = typeof stamp === "number" && stamp >= sent && stamp <= now ? stamp : now;
          }
        },
      });
      if (!controller.signal.aborted) setPreview({details: data, file, timing: {
        start, sent, uploaded, received: performance.now(), bytes: payload.size, original: file.size,
      }});
    } catch (err) {
      if (!controller.signal.aborted) setError(getErrorMessage(err, "Unable to read this ID. Enter details manually."));
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  const conflict = currentId.trim() && currentId.trim() !== preview?.details.national_id;
  return (
    <div data-id-preview="" className="space-y-3 rounded-xl border border-primary/30 bg-primary/5 p-4">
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
      {busy && <div aria-hidden="true" className="min-h-80 rounded-lg bg-muted/50 sm:min-h-56" />}
      {preview && <div className="min-h-80 space-y-3 sm:min-h-56">
        <p className="text-sm font-medium">Compare these details with the original before applying them.</p>
        <dl className="grid gap-2 text-sm sm:grid-cols-3">
          {[
            ["National ID", preview.details.national_id], ["First name", preview.details.first_name],
            ["Last name", preview.details.last_name], ["Date of birth", preview.details.date_of_birth],
            ["Gender", preview.details.gender], ["Nationality", preview.details.nationality],
          ].map(([label, value]) => <div key={label}><dt className="text-xs text-muted-foreground">{label}</dt>
            <dd className="break-words font-semibold">{value || "Check manually"}</dd></div>)}
        </dl>
        <PreviewTiming timing={preview.timing}/>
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
