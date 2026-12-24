"use client";

import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { uploadCompanyClientDocument } from "@/api/companyClients";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { getErrorMessage } from "@/utils/apiError";
import { toast } from "@/utils/toast";
import type { NewLoanDocuments } from "@/types/companyClient";

const labels = { payslip: "Payslip", bank_statement: "Bank statement", identity: "National ID or passport" };
type Kind = keyof NewLoanDocuments;
type Evidence = {
  kind: Kind; name: string; id: string; uploaded_at: string; evaluation: boolean;
  state: "ready" | "review" | "expired"; expires_on: string | null; non_expiring: boolean | null;
};
type Checklist = { account_id: string; files: Evidence[] };
export type LoanSelection = { borrowerId: string; documents: NewLoanDocuments };

export function NewLoanDocumentPanel({ borrowerId, disabled, onChange }: {
  borrowerId: string; disabled: boolean; onChange: (value: LoanSelection | null) => void;
}) {
  const url = `/company-clients/borrowers/${encodeURIComponent(borrowerId)}/loan-documents`;
  const [data, setData] = useState<Checklist>();
  const [choices, setChoices] = useState<Partial<NewLoanDocuments>>({});
  const [revision, setRevision] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [identityType, setIdentityType] = useState("national_id");
  const [expiry, setExpiry] = useState("");
  const [permanent, setPermanent] = useState(false);
  const [checked, setChecked] = useState(false);

  useEffect(() => {
    let active = true;
    setData(undefined);
    setError("");
    onChange(null);
    void api.get<Checklist>(url, { loanHubCache: { mode: "refresh" } }).then(({ data }) => {
      if (active) setData(data);
    }).catch((e) => { if (active) setError(getErrorMessage(e, "Could not check loan documents.")); });
    return () => { active = false; };
  }, [url, revision, onChange]);

  function selected(kind: Kind) {
    const files = data?.files.filter((f) => f.kind === kind) ?? [];
    if (choices[kind]) return files.find((f) => f.id === choices[kind]);
    return files.find((f) => f.state === "ready") ?? files.find((f) => f.state === "review") ?? files[0];
  }
  const identity = selected("identity");
  const validId = identity?.state === "ready" ? identity.id : undefined;
  const payslip = selected("payslip")?.id;
  const statement = selected("bank_statement")?.id;
  useEffect(() => {
    onChange(!busy && validId && payslip && statement
      ? { borrowerId, documents: { identity: validId, payslip, bank_statement: statement } } : null);
    return () => onChange(null);
  }, [borrowerId, validId, payslip, statement, busy, onChange]);

  function choose(kind: Kind, id: string) {
    if (kind === "identity") { setChecked(false); setExpiry(""); setPermanent(false); }
    setChoices((old) => ({ ...old, [kind]: id }));
  }
  function refresh() {
    setData(undefined);
    setChecked(false);
    setExpiry("");
    setPermanent(false);
    setRevision((n) => n + 1);
  }
  async function upload(kind: Kind, file: File) {
    if (!data) return;
    if (!/\.(pdf|png|jpe?g)$/i.test(file.name) || !file.size || file.size > 25 * 1024 * 1024) {
      toast.error("Choose a non-empty PDF, JPG or PNG up to 25 MB.");
      return;
    }
    setBusy(true);
    try {
      const result = await uploadCompanyClientDocument(data.account_id, {
        documentType: kind === "identity" ? identityType : kind, file, isConfidential: true,
      });
      choose(kind, result.id);
      refresh();
    } catch (e) { toast.error(getErrorMessage(e, "Could not save the file.")); }
    finally { setBusy(false); }
  }
  async function review() {
    if (!identity || !checked || (!permanent && !expiry)) return;
    setBusy(true);
    try {
      await api.post(url + "/identity", { file_id: identity.id, expires_on: permanent ? null : expiry, non_expiring: permanent });
      setChoices((old) => ({ ...old, identity: undefined }));
      refresh();
    } catch (e) { toast.error(getErrorMessage(e, "Could not save the expiry.")); }
    finally { setBusy(false); }
  }
  async function download(file: Evidence) {
    if (!data) return;
    try {
      const path = file.evaluation ? `/files/${file.id}/download`
        : `/company-clients/${data.account_id}/files/${file.id}/content?download=true`;
      const response = await api.get<Blob>(path, { responseType: "blob" });
      const link = document.createElement("a");
      link.href = URL.createObjectURL(response.data);
      link.download = file.name;
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(link.href), 30000);
    } catch (e) { toast.error(getErrorMessage(e, "Could not download this file.")); }
  }

  return <fieldset disabled={disabled || busy} className="min-w-0 space-y-3 rounded-2xl border p-4">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h3 className="font-bold">Required loan documents</h3>
      <Button type="button" size="sm" variant="outline" onClick={() => { setChoices({}); refresh(); }}>Refresh documents</Button>
    </div>
    <p className="text-sm text-muted-foreground">Each loan needs a fresh payslip and bank statement. Unused registration files can count once. Uploads save immediately to the confidential client profile, even if you cancel this request. PDF, JPG or PNG up to 25 MB each.</p>
    {error ? <p role="alert" className="text-sm text-destructive">{error}</p> : !data ? <p role="status">Checking documents…</p> :
      (["payslip", "bank_statement", "identity"] as const).map((kind) => {
        const file = selected(kind);
        const files = data.files.filter((item) => item.kind === kind);
        const isId = kind === "identity";
        return <div key={kind} className="space-y-2 rounded-xl border bg-muted/20 p-3 text-sm">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="font-semibold">{labels[kind]}</span>
            <span className={file?.state === "ready" ? "text-emerald-700 dark:text-emerald-400" : "font-semibold text-amber-700 dark:text-amber-300"}>
              {file?.state === "ready" ? (file.non_expiring ? "Non-expiring" : file.expires_on ? "Valid through " + file.expires_on : "Ready")
                : file?.state === "expired" ? "Expired " + file.expires_on + " · Replace file"
                : file?.state === "review" ? "Check expiry" : "Upload required"}
            </span>
          </div>
          {choices[kind] && !file && <p role="alert">This upload is unavailable or already used. Choose a different file.</p>}
          {files.length > 1 && <select className="w-full rounded-lg border bg-background p-2" value={file?.id ?? ""}
            aria-label={`Select ${labels[kind]}`} onChange={(e) => choose(kind, e.target.value)}>
            {!file && <option value="">Select file</option>}
            {files.map((item) => <option key={item.id} value={item.id}>{item.name} · {item.uploaded_at.slice(0, 10)} · {item.state}</option>)}
          </select>}
          {file && <button type="button" className="break-all text-left font-medium text-primary underline" onClick={() => void download(file)}>Download {file.name}</button>}
          {file?.state === "review" && <div className="space-y-3 rounded-lg bg-background p-3">
            <label className="block">Expiry date
              <Input type="date" disabled={permanent} value={expiry} onChange={(e) => setExpiry(e.target.value)} />
            </label>
            <label className="flex items-center gap-2"><input type="checkbox" checked={permanent} onChange={(e) => setPermanent(e.target.checked)} /> This document has no expiry date</label>
            <label className="flex items-center gap-2"><input type="checkbox" checked={checked} onChange={(e) => setChecked(e.target.checked)} /> I checked this client’s ID or passport and its expiry.</label>
            <Button type="button" size="sm" disabled={!checked || (!expiry && !permanent)} onClick={() => void review()}>Save identity check</Button>
          </div>}
          {(!isId || file?.state !== "ready") && <div className="flex flex-wrap items-center gap-2">
            {isId && <select className="rounded-lg border bg-background p-2" aria-label="Identity upload type" value={identityType} onChange={(e) => setIdentityType(e.target.value)}>
              <option value="national_id">National ID</option><option value="passport">Passport</option>
            </select>}
            <label className="cursor-pointer rounded-lg border border-dashed border-primary/50 bg-background px-3 py-2 font-semibold text-primary focus-within:ring-2">
              {file ? "Upload replacement" : "Upload file"}
              <input className="sr-only" type="file" aria-label={`Upload ${labels[kind]}`} accept=".pdf,.jpg,.jpeg,.png"
                onChange={(e) => { const picked = e.target.files?.[0]; e.target.value = ""; if (picked) void upload(kind, picked); }} />
            </label>
          </div>}
        </div>;
      })}
    {busy && <p role="status">Saving document details…</p>}
  </fieldset>;
}
