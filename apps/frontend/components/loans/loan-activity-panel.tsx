"use client";

import {useEffect, useState} from "react";
import {api} from "@/lib/api";
import {Button} from "@/components/ui/button";

type LoanEvent = {
  id: string;
  action: string;
  actor_name: string | null;
  actor_role: string | null;
  occurred_at: string | null;
  description: string | null;
  source: "audit" | "loan_record" | "settlement_record";
  device_user_agent?: string | null;
  ip_address?: string | null;
  request_id?: string | null;
  entity_type?: string | null;
  changed_fields?: string[];
  changes?: {field: string; before: string | number | boolean | null; after: string | number | boolean | null}[];
  session_fingerprint?: string | null;
  impersonated_by?: string | null;
  status: string;
};
type History = {items: LoanEvent[]; count: number; history_limit: number};

export function LoanActivityPanel({loanId}: {loanId: string}) {
  const [open, setOpen] = useState(false);
  const [result, setResult] = useState<History | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  useEffect(() => { setOpen(false); setResult(null); setError(""); }, [loanId]);

  async function acknowledge() {
    setLoading(true);
    setError("");
    try {
      await api.post(`/loans/${encodeURIComponent(loanId)}/processing-acknowledgement`);
      await load();
    } catch {
      setError("Unable to record processing acknowledgement. Only authorized lending staff can record it.");
      setOpen(true);
    } finally { setLoading(false); }
  }

  async function load() {
    setOpen(true);
    setLoading(true);
    setError("");
    try {
      const response = await api.get<History>(`/loans/${encodeURIComponent(loanId)}/activity`);
      setResult(response.data);
    } catch {
      setError("The activity history could not be loaded. Please check your permissions or try again.");
    } finally {
      setLoading(false);
    }
  }

  return <section className="rounded-xl border p-4 space-y-3">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <div>
        <h3 className="font-semibold">Loan Activity Log</h3>
        <p className="text-xs text-muted-foreground">Recorded actions, staff, payment events and device evidence. Browser details are self-reported, not a hardware identity.</p>
      </div>
      <div className="flex flex-wrap gap-2"><Button type="button" variant="outline" disabled={loading} onClick={() => void acknowledge()}>Acknowledge processing</Button>
      <Button type="button" variant="outline" onClick={() => open ? setOpen(false) : void load()}>
        {open ? "Hide history" : "View activity"}
      </Button></div>
    </div>
    {open && (loading ? <p className="text-sm">Loading loan activity…</p> : error ?
      <p role="alert" className="text-sm text-destructive">{error}</p> : result?.items.length ?
      <ol className="space-y-3">
        {result.items.map((entry) => <li key={entry.id} className="border-l-2 pl-3 text-sm">
          <p className="font-medium">{entry.entity_type ? `${entry.entity_type.replace(/_/g, " ")} · ` : ""}{entry.action.replace(/_/g, " ")}</p>
          <p>{entry.actor_name || "Actor not recorded"}{entry.actor_role ? ` · ${entry.actor_role}` : ""}</p>
          <p className="text-xs text-muted-foreground">{entry.occurred_at ? new Date(entry.occurred_at).toLocaleString() : "Time not recorded"} · {entry.source === "audit" ? "Audit event" : entry.source === "settlement_record" ? "Settlement record" : "Loan record"}</p>
          {entry.description ? <p className="text-xs text-muted-foreground">{entry.description}</p> : null}
          <p className="text-xs">Status: {entry.status}{entry.entity_type ? ` · ${entry.entity_type.replace(/_/g, " ")}` : ""}</p>
          {entry.changed_fields?.length ? <p className="text-xs">Changed: {entry.changed_fields.join(", ")}</p> : null}
          {entry.changes?.map(change => <p key={change.field} className="text-xs break-words">{change.field.replace(/_/g, " ")}: {String(change.before ?? "—")} → {String(change.after ?? "—")}</p>)}
          <p className="text-xs break-all">Device/browser: {entry.device_user_agent || "Not recorded"}</p>
          {entry.ip_address && <p className="text-xs break-all">Network address: {entry.ip_address}</p>}
          {entry.session_fingerprint && <p className="text-xs break-all">Session fingerprint: {entry.session_fingerprint}</p>}
          {entry.impersonated_by && <p className="text-xs break-all">Impersonating administrator ID: {entry.impersonated_by}</p>}
          {entry.request_id && <p className="text-xs break-all">Request: {entry.request_id}</p>}
        </li>)}
      </ol> :
      <p className="text-sm text-muted-foreground">No recorded processing actions were found for this loan. Historical activity cannot be reconstructed without evidence.</p>)}
  </section>;
}
