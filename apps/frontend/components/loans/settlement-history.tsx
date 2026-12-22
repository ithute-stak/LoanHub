"use client";

import {useCallback, useEffect, useRef, useState} from "react";
import {api} from "@/lib/api";
import {formatMoney} from "@/lib/format";
import {Button} from "@/components/ui/button";
import {Input} from "@/components/ui/input";
import {Textarea} from "@/components/ui/textarea";
import {CustomDialog} from "@/components/ui/custom-dialog";
import {getErrorMessage} from "@/utils/apiError";
import {toast} from "@/utils/toast";

const base = "/loans/settlement-history";
const labels = {
  investigating: "Investigation pending",
  unpaid: "No repayment received",
  verified: "Cash verified on posting date",
  different_date: "Cash received on a different date",
  replacement: "Replacement loan or informal top-up",
};
type Classification = keyof typeof labels;
type Review = {
  id: string; status: string; own: boolean; requester: string; checker: string | null;
  created: string; decided: string | null; decision: string | null;
  finding: {classification: Classification; received_on: string | null; notes: string; evidence: string};
};
type Case = {
  quote_id: string; reference: string; folio: string | null; amount: string; posted: string;
  disbursed: string | null; effective: string; quote_status: string; later_open: number;
  balance_before: number; current_balance: number; principal: number; interest: number; rebate: number;
  receipt: string | null; receipt_principal: number | null; journal: string | null;
  has_reference: boolean; history: Review[]; adjustment: string | null; can_check: boolean; can_request: boolean;
};
function status(row: Case) {
  if (row.quote_status === "reversed") return "Reversed";
  if (row.adjustment && row.adjustment !== "rejected") return "Adjustment " + row.adjustment.replaceAll("_", " ");
  const last = row.history[0];
  if (!last) return "Unreviewed";
  if (last.status === "pending") return "Awaiting review";
  if (last.status === "rejected") return "Needs revision";
  return last.finding.classification === "investigating" ? "Investigating" : "Finding approved";
}
function stamp(value: string) {
  return value.slice(0, 19).replace("T", " ");
}

export function SettlementHistory() {
  const [open, setOpen] = useState(false);
  const [rows, setRows] = useState<Case[]>([]);
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState("");
  const [selected, setSelected] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const generation = useRef(0);
  const load = useCallback(async () => {
    const version = ++generation.current;
    setBusy(true);
    setError("");
    try {
      const response = await api.get<Case[]>(base);
      if (version === generation.current) setRows(response.data);
    } catch (e) {
      if (version === generation.current) {
        setRows([]);
        setError(getErrorMessage(e, "Could not refresh the reconciliation list."));
      }
    } finally {
      if (version === generation.current) setBusy(false);
    }
  }, []);
  useEffect(() => {
    if (open) void load();
    return () => { generation.current++; };
  }, [open, load]);
  const list = rows.filter(r => (!filter || status(r) === filter) &&
    [r.reference, r.folio, r.receipt, r.journal].some(v => v?.toLowerCase().includes(search.trim().toLowerCase())));
  const row = list.find(r => r.quote_id === selected) ?? list[0];
  async function save(path: string, data: object, message: string) {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      await api.post(base + path, data);
      toast.success(message);
      setFilter("");
      await load();
    } catch (e) {
      setError(getErrorMessage(e, "Unable to confirm this change. Refresh before retrying."));
      setBusy(false);
    }
  }
  return <>
    <Button variant="outline" onClick={() => setOpen(true)}>Settlement reconciliation</Button>
    <CustomDialog open={open} onOpenChange={value => {
      if (!busy) { setOpen(value); setRows([]); setSelected(""); setSearch(""); setFilter(""); }
    }} title="Historical settlement reconciliation"
      description="Cash posted before the quote date. Reviewing a finding does not change the loan balance."
      contentClassName="sm:max-w-6xl">
      <div className="space-y-4 p-4 sm:p-6">
        <div className="flex flex-wrap items-center gap-2">
          <Input aria-label="Search cases" className="min-w-40 flex-1" placeholder="Loan, folio, receipt or journal"
            disabled={busy} value={search} onChange={e => {setSearch(e.target.value);setSelected("");}} />
          <select aria-label="Review status" className="rounded-lg border bg-background p-2 text-sm"
            disabled={busy} value={filter} onChange={e => {setFilter(e.target.value);setSelected("");}}>
            <option value="">All statuses</option>
            {Array.from(new Set(rows.map(status))).map(v => <option key={v}>{v}</option>)}
          </select>
          <Button disabled={busy} variant="outline" onClick={() => void load()}>Refresh</Button>
        </div>
        {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
        <p role="status" className="text-sm font-semibold">{busy ? "Working…" :
          list.length + " of " + rows.length + " cases · " + formatMoney(list.reduce((sum,r) => sum + Math.round(Number(r.amount)*100),0)/100) + " recorded"}</p>
        <div className="grid gap-4 lg:grid-cols-[17rem_1fr]">
          <div className="max-h-44 space-y-2 overflow-y-auto lg:max-h-[60vh]">
            {list.map(r => <button key={r.quote_id} disabled={busy} type="button" aria-pressed={r===row}
              className="block w-full rounded-xl border p-3 text-left text-sm aria-pressed:border-primary aria-pressed:bg-primary/10"
              onClick={() => {setSelected(r.quote_id);setError("");}}>
              <strong>{r.reference}</strong> · {formatMoney(Number(r.amount))}
              <span className="block text-xs">{status(r)} · {r.posted.slice(0,10)}</span>
            </button>)}
          </div>
          {row && <CaseDetails key={row.quote_id + (row.history[0]?.id ?? "") + status(row)} row={row} busy={busy} save={save}/>}
        </div>
      </div>
    </CustomDialog>
  </>;
}

function CaseDetails({row:r,busy,save}:{row: Case;busy:boolean;save:(path:string,data:object,message:string)=>Promise<void>}) {
  const [kind,setKind] = useState<Classification>("investigating");
  const [evidence,setEvidence] = useState("");
  const [notes,setNotes] = useState("");
  const [received,setReceived] = useState("");
  const [confirmed,setConfirmed] = useState(false);
  const last = r.history[0];
  const pending = last?.status === "pending";
  const needsDate = kind === "different_date" || kind === "verified";
  const path = "/" + r.quote_id + "/findings";
  const disabled = busy || notes.trim().length<10 || evidence.trim().length<5;
  const locked = r.quote_status !== "settled" || (r.adjustment && r.adjustment !== "rejected");
  function decide(approve:boolean) {
    void save(path+"/"+last.id+"/decision",{approve,reason:notes,evidence},
      approve ? "Finding approved. No money moved." : "Finding returned for revision.");
  }
  return <section className="min-w-0 space-y-3 break-words text-sm">
    <h3 className="text-lg font-bold">{r.reference} · {r.folio}</h3>
    <p>{status(r)} · {formatMoney(Number(r.amount))} posted {stamp(r.posted)} (Maseru)</p>
    <div className="grid gap-2 rounded-xl bg-muted/50 p-3 sm:grid-cols-2">
      <div>Disbursed {r.disbursed ? stamp(r.disbursed) : "unknown"}</div><div>Quote effective {r.effective}</div>
      <div>Before settlement {formatMoney(r.balance_before)}</div><div>Now {formatMoney(r.current_balance)}</div>
      <div>Principal {formatMoney(r.principal)}</div><div>Interest {formatMoney(r.interest)}</div>
      <div>Waived {formatMoney(r.rebate)}</div><div>Later open loans {r.later_open}</div>
      <div>{r.receipt || "Missing receipt"}</div><div>{r.journal || "Missing journal"}</div>
    </div>
    <p>{r.has_reference ? "Verify the supporting reference against the original cash book." : "No supporting payment reference recorded."}
      {r.receipt_principal != null && Number(r.receipt_principal)!==Number(r.principal) && " Receipt principal differs from the quote."}</p>
    {r.history.map(h => <div key={h.id} className="space-y-1 rounded-lg border p-3">
      <strong>{labels[h.finding.classification]} · {h.status}</strong>
      <p>{h.finding.evidence} · {h.finding.notes}</p>
      {h.finding.received_on && <p>Cash date {h.finding.received_on}</p>}
      <p className="text-xs text-muted-foreground">Submitted {stamp(h.created)} UTC · {h.requester}</p>
      {h.decision && <p>Decision recorded {h.decided && stamp(h.decided)} UTC · {h.checker} · {h.decision}</p>}
    </div>)}
    {locked ? <p>This case is read-only while adjusted or reversed.</p> :
      pending && (last.own || !r.can_check) ? <p>Another finance user who did not record this payment must review the finding.</p> :
      <>
        {!pending && last?.status==="approved" && last.finding.classification==="unpaid" && r.can_request &&
          <div className="space-y-2 rounded-xl border border-amber-500 p-3">
            <p>Review later loans and the original ledger first. A full reversal requires separate payment adjustment approval.</p>
            <label className="block"><input type="checkbox" checked={confirmed} onChange={e=>setConfirmed(e.target.checked)}/> I reviewed the linked loans and cash evidence.</label>
            <Button disabled={busy || !confirmed} onClick={()=>void save(path+"/"+last.id+"/request-reversal",{},
              "Reversal requested. Awaiting separate approval.")}>Request reversal of {formatMoney(Number(r.amount))}</Button>
          </div>}
        <h4 className="font-bold">{pending ? "Independent decision" : last ? "Submit a revised finding" : "Record a finding"}</h4>
        {!pending && <select aria-label="Finding" className="w-full rounded-lg border bg-background p-2" value={kind}
          onChange={e=>{setKind(e.target.value as Classification);setReceived("");}}>
          {Object.entries(labels).map(([key,value])=><option key={key} value={key}>{value}</option>)}
        </select>}
        {!pending && needsDate && <label className="block">Actual receipt date<Input type="date" value={received} onChange={e=>setReceived(e.target.value)}/></label>}
        <label className="block">{pending ? "Independent evidence reference" : "Evidence or report reference"}
          <Input maxLength={180} placeholder="Cash book page or signed report number" value={evidence} onChange={e=>setEvidence(e.target.value)}/></label>
        <label className="block">{pending ? "Decision reason" : "Findings and outstanding checks"}
          <Textarea value={notes} maxLength={pending?600:1000} onChange={e=>setNotes(e.target.value)}/></label>
        <p className="text-xs">Enter at least 5 characters for the reference and 10 for the notes. Exclude personal identifiers.</p>
        {pending ? <div className="flex flex-wrap gap-2"><Button variant="outline" disabled={disabled} onClick={()=>decide(false)}>Reject</Button>
          <Button disabled={disabled} onClick={()=>decide(true)}>Approve finding only</Button></div> :
          <Button disabled={disabled || (needsDate && !received)} onClick={()=>void save(path,{
            classification:kind,evidence,notes,received_on:needsDate?received:null,expected_amount:r.amount,previous_id:last?.id??null,
          },"Finding sent for independent review.")}>Submit for review</Button>}
      </>}
  </section>;
}
