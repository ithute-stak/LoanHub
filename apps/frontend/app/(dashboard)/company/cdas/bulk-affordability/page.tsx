"use client";

import {useEffect, useState} from "react";
import Link from "next/link";
import {api} from "@/lib/api";
import {Button} from "@/components/ui/button";
import {Tabs, TabsList, TabsTrigger, TabsContent} from "@/components/ui/tabs";
import {ResultsPanel} from "./results-panel";
import {RecordedAuthorizationPanel} from "./recorded-authorization-panel";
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
  const [tab, setTab] = useState("clients");
  const [running, setRunning] = useState(false);
  const [consentSearch, setConsentSearch] = useState("");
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
      setDraft(r.data); setConsentAccount(""); setSelected([]); setConsentSearch(""); setTab("consent");
      const list = await api.get<{items: Draft[]}>("/cdas/bulk-affordability/drafts", {params: {page: 1}});
      setDraftPage(1); setDrafts(list.data.items);
    } catch(e) {setError(getErrorMessage(e, "Could not save or refresh draft."));}
    finally {setSaving(false);}
  }
  async function openDraft(id: string) {
    setSaving(true);
    try {setError("");setConsentAccount("");setConsentSearch("");setDraft((await api.get<Draft>("/cdas/bulk-affordability/drafts/"+id)).data);setTab("consent");}
    catch(e) {setError(getErrorMessage(e, "Could not open draft."));}
    finally {setSaving(false);}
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
      <p className="mt-2 text-sm text-muted-foreground">Create a batch, verify borrower consent, run assessments and export results. Each stage has its own workspace.</p>
    </section>
    {error && <p role="alert" className="rounded-lg border border-destructive/40 p-3 text-destructive">{error}</p>}
    {draft && <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border bg-card px-4 py-3">
      <div><p className="text-xs font-medium uppercase tracking-wide text-muted-foreground">Active batch</p><p className="font-semibold">{draft.count} clients · {new Date(draft.created_at).toLocaleString()}</p></div>
      <span className="rounded-full border px-3 py-1 text-xs font-semibold">{draft.environment.toUpperCase()}</span>
    </div>}
    <Tabs value={tab} onValueChange={value => {if(!running && !saving){setError("");setTab(value);}}} className="gap-4">
      <div className="overflow-x-auto rounded-xl border bg-card p-2">
        <TabsList className="h-auto min-w-full justify-start gap-1 bg-transparent">
          {[[ "clients", "1. Select clients"], ["drafts", "2. Saved batches"], ["consent", "3. Consent review"], ["execute", "4. Run assessments"], ["reports", "5. Reports"]].map(([value,label]) => <TabsTrigger key={value} value={value} disabled={running||saving||(!draft && ["consent","execute","reports"].includes(value))} className="min-h-10 px-4 data-active:bg-primary data-active:text-primary-foreground">{label}</TabsTrigger>)}
        </TabsList>
      </div>
      <TabsContent value="clients" className="space-y-4">
        <div><h2 className="text-lg font-semibold">Select payroll clients</h2><p className="text-sm text-muted-foreground">Choose accounts to include in a new assessment batch.</p></div>
        {loading && <p role="status">Loading candidates…</p>}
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
      </TabsContent>
      <TabsContent value="drafts" className="space-y-4">
      <section className="rounded-xl border bg-card p-4 space-y-3">
      <h2 className="text-lg font-semibold">Saved batches</h2>
      <p className="text-sm text-muted-foreground">Open an existing batch to resume consent review or view results.</p>
      {!drafts.length && <p className="rounded-lg bg-muted p-4 text-sm text-muted-foreground">No saved batches on this page.</p>}
      {drafts.map(d => <div key={d.id} className="flex flex-wrap items-center justify-between gap-2 border-b pb-2"><span>{new Date(d.created_at).toLocaleString()} · {d.count} clients · {d.environment.toUpperCase()}</span><Button variant="outline" disabled={saving} onClick={() => openDraft(d.id)}>Open draft</Button></div>)}
      <div className="flex gap-2"><Button variant="outline" disabled={draftPage<=1} onClick={() => setDraftPage(p=>p-1)}>Previous drafts</Button><Button variant="outline" disabled={drafts.length<25} onClick={() => setDraftPage(p=>p+1)}>Next drafts</Button></div>
      </section>
      </TabsContent>
      <TabsContent value="consent" className="space-y-4">
        {draft && <>
          <div className="flex flex-wrap items-center justify-between gap-3"><div><h2 className="text-lg font-semibold">Borrower consent review</h2><p className="text-sm text-muted-foreground">Choose a client to review their evidence. Approval is required before assessment.</p></div><Button onClick={()=>setTab("execute")}>Continue to assessments</Button></div>
          <RecordedAuthorizationPanel key={draft.id} draftId={draft.id} items={draft.items || []}/>
          <div className="grid min-w-0 gap-4 xl:grid-cols-[minmax(260px,1fr)_minmax(0,2fr)]">
            <section className="min-w-0 rounded-xl border bg-card p-4 space-y-3">
              <label className="block text-sm font-medium">Find client<input className="mt-1 block w-full rounded-lg border bg-background px-3 py-2" placeholder="Client reference or employee number" value={consentSearch} onChange={e=>setConsentSearch(e.target.value)}/></label>
              <div className="max-h-[60vh] overflow-y-auto space-y-1">
                {draft.items?.filter(i=>(i.account_reference+" "+i.employee_number).toLowerCase().includes(consentSearch.toLowerCase())).map(i=><button type="button" key={i.account_id} aria-pressed={consentAccount===i.account_id} onClick={()=>setConsentAccount(i.account_id)} className={"block w-full rounded-lg border px-3 py-3 text-left transition-colors "+(consentAccount===i.account_id?"border-primary bg-primary/10":"border-transparent hover:bg-muted")}><span className="block font-medium">{i.account_reference}</span><span className="text-xs text-muted-foreground">Employee {i.employee_number}</span></button>)}
              </div>
            </section>
            {consentAccount ? <ConsentPanel key={draft.id+consentAccount} draftId={draft.id} accountId={consentAccount}/> : <div className="flex min-h-48 items-center justify-center rounded-xl border border-dashed p-6 text-center text-muted-foreground">Select a client to open consent evidence.</div>}
          </div>
        </>}
      </TabsContent>
      <TabsContent value="execute">
        {draft && <ResultsPanel key={draft.id} draftId={draft.id} environment={draft.environment} mode="execute" onBusyChange={setRunning}/>}
      </TabsContent>
      <TabsContent value="reports">
        {draft && <ResultsPanel key={draft.id} draftId={draft.id} environment={draft.environment} mode="reports"/>}
      </TabsContent>
    </Tabs>
  </main>;
}
