"use client";

import {useEffect, useState} from "react";
import Link from "next/link";
import {api} from "@/lib/api";
import {Button} from "@/components/ui/button";
import {ResultsPanel} from "./results-panel";
import {ConsentPanel} from "./consent-panel";
import {getErrorMessage} from "@/utils/apiError";

type Preview = {
  total: number; unique_candidates: number; duplicate_candidates: number;
  page: number; page_size: number; estimated_capacity: number; environment: string;
  request_reserve: number; requests_per_report: number;
  budget: {remaining: number; limit: number; request_date: string};
  items: {account_id: string; account_reference: string; employee_number: string; verified: boolean; status: string}[];
};

type Draft = {id: string; created_at: string; environment: string; count: number; items?: Preview["items"]};

export default function BulkAffordabilityPage() {
  const [consentAccount, setConsentAccount] = useState("");
  const [selected, setSelected] = useState<string[]>([]);
  const [drafts, setDrafts] = useState<Draft[]>([]);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [saving, setSaving] = useState(false);
  const [draftPage, setDraftPage] = useState(1);
  useEffect(() => {
    let active = true;
    api.get<{items: Draft[]}>("/cdas/bulk-affordability/drafts", {params: {page: draftPage}})
      .then(r => {if (active) setDrafts(r.data.items);})
      .catch(e => {if (active) setError(getErrorMessage(e, "Could not load drafts."));});
    return () => {active = false;};
  }, [draftPage]);
  async function saveDraft(all: boolean) {
    setSaving(true); setError("");
    try {
      const r = await api.post<Draft>("/cdas/bulk-affordability/drafts", {account_ids: all ? [] : selected, all_eligible: all});
      setDraft(r.data); setConsentAccount(""); setSelected([]);
      const list = await api.get<{items: Draft[]}>("/cdas/bulk-affordability/drafts", {params: {page: 1}});
      setDraftPage(1); setDrafts(list.data.items);
    } catch(e) {setError(getErrorMessage(e, "Could not save or refresh draft."));}
    finally {setSaving(false);}
  }
  async function openDraft(id: string) {
    try {setConsentAccount("");setDraft((await api.get<Draft>("/cdas/bulk-affordability/drafts/"+id)).data);}
    catch(e) {setError(getErrorMessage(e, "Could not open draft."));}
  }
  const [page, setPage] = useState(1);
  const [data, setData] = useState<Preview | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    let active = true;
    setLoading(true); setError(""); setData(null);
    api.get<Preview>("/cdas/bulk-affordability/preview", {params: {page, page_size: 50}})
      .then(r => {if (active) setData(r.data);})
      .catch(e => {if (active) setError(getErrorMessage(e, "Could not load candidate preview."));})
      .finally(() => {if (active) setLoading(false);});
    return () => {active = false;};
  }, [page]);
  return <main className="loanhub-page space-y-4">
    <Link href="/company/cdas" className="text-sm text-primary">← CDAS workspace</Link>
    <section className="rounded-2xl border bg-card p-5">
      <h1 className="text-2xl font-bold">Bulk CDAS affordability</h1>
      <p className="mt-2 text-sm text-muted-foreground">Select clients and save a draft for consent review. No CDAS requests, charges, assessments or PDF results have been generated. Consent review is required before execution.</p>
    </section>
    {loading && <p role="status">Loading candidates…</p>}
    {error && <p role="alert" className="text-destructive">{error}</p>}
    {data && <>
      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        {[[ "Candidate accounts", data.total], ["Unique payroll numbers", data.unique_candidates], ["Duplicate candidates", data.duplicate_candidates], ["Estimated daily report capacity", data.estimated_capacity]].map(([label,value]) => <div key={label} className="rounded-xl border bg-card p-4"><p className="text-sm text-muted-foreground">{label}</p><p className="mt-1 text-2xl font-bold">{value}</p></div>)}
      </div>
      <p className="text-sm text-muted-foreground">{data.environment.toUpperCase()} · {data.budget.remaining}/{data.budget.limit} requests remaining on {data.budget.request_date}. Estimate reserves {data.request_reserve} requests and assumes {data.requests_per_report} reads per report; authentication and retries may lower capacity.</p>
      <div className="flex flex-wrap gap-2 items-center">
        <Button disabled={saving || !selected.length} onClick={() => saveDraft(false)}>Save selected ({selected.length})</Button>
        <Button variant="outline" disabled={saving || !data.unique_candidates || data.unique_candidates > 500} onClick={() => saveDraft(true)}>Save all eligible ({data.unique_candidates})</Button>
        <Button variant="outline" disabled={saving} onClick={() => setSelected([])}>Clear selection</Button>
      </div>
      <div className="overflow-x-auto rounded-xl border bg-card">
        <table className="w-full text-left text-sm"><thead><tr className="border-b"><th className="p-3">Select</th><th className="p-3">Client reference</th><th className="p-3">Employee number</th><th className="p-3">Payroll profile</th><th className="p-3">Review status</th></tr></thead>
        <tbody>{data.items.map(row => <tr key={row.account_id} className="border-b"><td className="p-3"><input type="checkbox" aria-label={"Select "+row.account_reference} disabled={saving || row.status === "duplicate_employee_number" || (!selected.includes(row.account_id) && selected.length >= 500)} checked={selected.includes(row.account_id)} onChange={e => setSelected(prev => e.target.checked ? [...prev, row.account_id] : prev.filter(id => id !== row.account_id))}/></td><td className="p-3">{row.account_reference}</td><td className="p-3">{row.employee_number}</td><td className="p-3">{row.verified ? "Previously verified" : "Unverified"}</td><td className="p-3">{row.status === "duplicate_employee_number" ? "Duplicate — blocked" : "Consent review required"}</td></tr>)}</tbody></table>
        {!data.items.length && <p className="p-4 text-sm text-muted-foreground">No matching active payroll accounts in this scope.</p>}
      </div>
      <div className="flex flex-wrap items-center gap-3"><Button variant="outline" disabled={page <= 1} onClick={() => setPage(p => p-1)}>Previous</Button><span className="text-sm">Page {page} of {Math.max(1, Math.ceil(data.total/data.page_size))}</span><Button variant="outline" disabled={page*data.page_size >= data.total} onClick={() => setPage(p => p+1)}>Next</Button></div>
    </>}
    <section className="rounded-xl border bg-card p-4 space-y-3">
      <h2 className="text-lg font-semibold">Saved drafts</h2>
      {drafts.map(d => <div key={d.id} className="flex flex-wrap items-center justify-between gap-2 border-b pb-2"><span>{new Date(d.created_at).toLocaleString()} · {d.count} clients · {d.environment.toUpperCase()}</span><Button variant="outline" onClick={() => openDraft(d.id)}>Open draft</Button></div>)}
      <div className="flex gap-2"><Button variant="outline" disabled={draftPage<=1} onClick={() => setDraftPage(p=>p-1)}>Previous drafts</Button><Button variant="outline" disabled={drafts.length<25} onClick={() => setDraftPage(p=>p+1)}>Next drafts</Button></div>
      {draft && <div className="space-y-2"><h3 className="font-semibold">Draft {draft.id} · {draft.count} clients</h3><p>Consent review required for every client. Test execution only.</p><ul className="max-h-64 overflow-auto">{draft.items?.map(i => <li key={i.account_id} className="flex flex-wrap items-center justify-between gap-2 p-2">{i.account_reference} · {i.employee_number}<Button variant="outline" onClick={()=>setConsentAccount(i.account_id)}>Review consent</Button></li>)}</ul>{consentAccount && <ConsentPanel key={draft.id+consentAccount} draftId={draft.id} accountId={consentAccount}/>}<ResultsPanel key={draft.id} draftId={draft.id} environment={draft.environment}/></div>}
    </section>
  </main>;
}
