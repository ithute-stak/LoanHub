"use client";

import {useCallback, useEffect, useRef, useState} from "react";
import {api} from "@/lib/api";
import {SettlementReversalPreview} from "./settlement-reversal-preview";
import {formatMoney} from "@/lib/format";
import {Button} from "@/components/ui/button";
import {Input} from "@/components/ui/input";
import {Textarea} from "@/components/ui/textarea";
import {CustomDialog} from "@/components/ui/custom-dialog";
import {getErrorMessage} from "@/utils/apiError";
import {toast} from "@/utils/toast";

const base = "/loans/settlement-history";
const labels = {
  investigating: "Pending investigation",
  verified: "Genuine cash repayment",
  reborrowed: "Cash repayment followed by a new loan",
  top_up: "Loan top-up",
  unpaid: "No repayment received",
  incorrect_entry: "Incorrect settlement entry",
};
type Classification = keyof typeof labels;
// Preserve the meaning of archived findings without offering the retired choice.
const historyLabels = {
  ...labels,
  different_date: "Genuine cash repayment · different receipt date",
  replacement: "Replacement loan or informal top-up (legacy finding)",
};
type HistoricalClassification = keyof typeof historyLabels;
type Review = {
  can_self_review: boolean;
  requester_decision?: {outcome: HistoricalClassification | null; received_on: string | null} | null;
  id: string; status: string; own: boolean; requester: string; checker: string | null;
  created: string; decided: string | null; decision: string | null;
  finding: {classification: HistoricalClassification; received_on: string | null; notes: string; evidence: string};
};
type Case = {
  later_application: boolean; reused: boolean; premature: boolean; proof: string | null; proof_uses: number;
  next_reference: string | null; next_status: string | null; next_principal: number | null;
  applied_at: string | null; approved_at: string | null; paid_out_at: string | null;
  delay_seconds: number | null; same_operator: boolean | null; cash_out: number | null;
  quote_id: string; reference: string; folio: string | null; amount: string; posted: string;
  disbursed: string | null; effective: string; quote_status: string; later_open: number;
  balance_before: number; current_balance: number; principal: number; interest: number; rebate: number;
  receipt: string | null; receipt_principal: number | null; journal: string | null;
  has_reference: boolean; history: Review[]; adjustment: string | null; can_check: boolean; can_request: boolean;
};
function latestFinding(row: Case) {
  const last = row.history[0];
  if (!last || last.status === "rejected") return undefined;
  const kind = last.requester_decision?.outcome ?? last.finding.classification;
  return kind === "different_date" ? "verified" : kind;
}
function status(row: Case) {
  if (row.quote_status === "reversed") return "Reversed";
  if (row.adjustment && row.adjustment !== "rejected") return "Adjustment " + row.adjustment.replaceAll("_", " ");
  const last = row.history[0];
  if (!last) return "Unreviewed";
  if (last.status === "pending") return "Awaiting review";
  if (last.requester_decision) return last.status === "approved" ? "Requester confirmed" : "Requester rejected";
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
  const [signal, setSignal] = useState("");
  const [findingFilter, setFindingFilter] = useState("");
  const [proof, setProof] = useState("");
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
  const groups = Array.from(new Set(rows.flatMap(r => r.reused && r.proof ? [r.proof.toLowerCase()] : []))).sort();
  const list = rows.filter(r => (!signal || r[signal as "later_application" | "reused" | "premature"]) &&
    (!findingFilter || latestFinding(r) === findingFilter) &&
    (!proof || r.proof?.toLowerCase() === proof) && (!filter || status(r) === filter) &&
    [r.reference, r.folio, r.receipt, r.journal, r.proof, r.next_reference].some(v => v?.toLowerCase().includes(search.trim().toLowerCase())));
  const funded = list.filter(r => r.cash_out != null);
  const row = list.find(r => r.quote_id === selected) ?? list[0];
  async function save(path: string, data: object, message: string) {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      await api.post(base + path, data);
      toast.success(message);
      setFilter("");
      setFindingFilter("");
      await load();
    } catch (e) {
      setError(getErrorMessage(e, "Unable to confirm this change. Refresh before retrying."));
      setBusy(false);
    }
  }
  return <>
    <Button variant="outline" onClick={() => setOpen(true)}>Settlement and Reborrowing Verification</Button>
    <CustomDialog open={open} onOpenChange={value => {
      if (!busy) { setOpen(value); setRows([]); setSelected(""); setSearch(""); setFilter(""); setSignal(""); setProof(""); setFindingFilter(""); }
    }} title="Settlement and Reborrowing Verification"
      description="Review early postings and reused receipts. A new loan after repayment can be routine. Findings do not change balances."
      contentClassName="sm:max-w-6xl">
      <div className="space-y-4 p-4 sm:p-6">
        <div className="flex flex-wrap items-center gap-2">
          <Input aria-label="Search cases" className="min-w-40 flex-1" placeholder="Either loan, folio, receipt, proof or journal"
            disabled={busy} value={search} onChange={e => {setSearch(e.target.value);setSelected("");}} />
          <select aria-label="Verification filter" className="rounded-lg border bg-background p-2 text-sm"
            disabled={busy} value={signal} onChange={e=>{setSignal(e.target.value);setSelected("");}}>
            <option value="">All cases</option>
            <option value="later_application">Later applications</option>
            <option value="reused">Reused references</option>
            <option value="premature">Before quote date</option>
          </select>
          <select aria-label="Reused supporting reference" className="max-w-48 rounded-lg border bg-background p-2 text-sm"
            disabled={busy} value={proof} onChange={e=>{setProof(e.target.value);setSelected("");}}>
            <option value="">All references</option>
            {groups.map(g=><option key={g} value={g}>{g} · {rows.filter(r=>r.proof?.toLowerCase()===g).length} cases</option>)}
          </select>
          <select aria-label="Latest finding" className="max-w-56 rounded-lg border bg-background p-2 text-sm"
            disabled={busy} value={findingFilter} onChange={e=>{setFindingFilter(e.target.value);setSelected("");}}>
            <option value="">All findings</option>
            {Object.entries(labels).map(([key,value])=><option key={key} value={key}>{value}</option>)}
          </select>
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
        {!busy && list.some(r=>r.later_application) && <p className="text-sm">
          {list.filter(r=>r.later_application).length} later applications · {funded.length} recorded cash payouts
          {" ("}{formatMoney(funded.reduce((sum,r)=>sum+Math.round(Number(r.cash_out)*100),0)/100)}{") · "}
          {list.filter(r=>r.later_application && !r.paid_out_at).length} awaiting disbursement
        </p>}
        <div className="grid gap-4 lg:grid-cols-[17rem_1fr]">
          <div className="max-h-44 space-y-2 overflow-y-auto lg:max-h-[60vh]">
            {list.map(r => <button key={r.quote_id} disabled={busy} type="button" aria-pressed={r===row}
              className="block w-full rounded-xl border p-3 text-left text-sm aria-pressed:border-primary aria-pressed:bg-primary/10"
              onClick={() => {setSelected(r.quote_id);setError("");}}>
              <strong>{r.reference}</strong> · {formatMoney(Number(r.amount))}
              <span className="block text-xs">{status(r)} · {r.posted.slice(0,10)}</span>
              {r.later_application && <span className="block text-xs font-medium">Later application · {r.next_reference}</span>}
              {r.reused && <span className="block break-all text-xs">Reused proof · {r.proof}</span>}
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
  const selfReview = pending && last.own && last.can_self_review;
  const needsDate = kind === "verified" || kind === "reborrowed";
  const classification = kind === "verified" && received && received !== r.posted.slice(0,10) ? "different_date" : kind;
  const choices = Object.entries(labels).filter(([key]) =>
    key !== "reborrowed" || (r.later_application && r.paid_out_at && r.paid_out_at >= r.posted));
  const path = "/" + r.quote_id + "/findings";
  const disabled = busy || notes.trim().length<10 || evidence.trim().length<5;
  const locked = r.quote_status !== "settled" || (r.adjustment && r.adjustment !== "rejected");
  function decide(approve:boolean) {
    const outcome = selfReview && approve ? {outcome:classification,received_on:needsDate ? received : null} : {};
    void save(path+"/"+last.id+"/decision",{approve,reason:notes,evidence,...outcome},
      approve ? "Review confirmed. No money moved." : "Finding returned for revision.");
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
    {r.premature && <p>Posted before the effective quote date.</p>}
    {r.proof && <p>Supporting reference <strong>{r.proof}</strong>{r.reused && ` · Used for ${r.proof_uses} cash repayments in scope`}</p>}
    {r.later_application && <section className="space-y-2 rounded-xl border p-3">
      <h4 className="font-bold">Later application · {r.next_reference}</h4>
      <p>First qualifying new application for this borrower within 24 hours. No formal top-up or rollover link found.</p>
      <div className="grid gap-2 sm:grid-cols-2">
        <div>Applied {r.applied_at && stamp(r.applied_at)} (Maseru)</div>
        <div>After settlement {Math.floor(Number(r.delay_seconds)/60)}m {Number(r.delay_seconds)%60}s</div>
        <div>Approved {r.approved_at && stamp(r.approved_at)}</div>
        <div>New principal {formatMoney(Number(r.next_principal))} · {r.next_status}</div>
        <div>{r.paid_out_at ? "Disbursed " + stamp(r.paid_out_at) : "Awaiting disbursement"}</div>
        <div>{r.same_operator == null ? "Operator unknown" : r.same_operator ? "Same staff member captured both" : "Different staff captured each"}</div>
      </div>
      {r.cash_out != null && <p>Recorded cash payout {formatMoney(Number(r.cash_out))}</p>}
      <p>Check the signed receipt and payout voucher separately. Timing alone does not establish a top-up.</p>
    </section>}
    <p>{r.has_reference ? "Verify the supporting reference against the original cash book." : "No supporting payment reference recorded."}
      {r.receipt_principal != null && Number(r.receipt_principal)!==Number(r.principal) && " Receipt principal differs from the quote."}</p>
    {r.history.map(h => <div key={h.id} className="space-y-1 rounded-lg border p-3">
      <strong>{historyLabels[h.finding.classification]} · {h.requester_decision ? "Original submission" : h.status}</strong>
      <p>{h.finding.evidence} · {h.finding.notes}</p>
      {h.finding.received_on && <p>Cash date {h.finding.received_on}</p>}
      <p className="text-xs text-muted-foreground">Submitted {stamp(h.created)} UTC · {h.requester}</p>
      {h.requester_decision && <p className="font-semibold">
        {h.requester_decision.outcome ? "Requester confirmed · " + historyLabels[h.requester_decision.outcome] : "Requester rejected · revision needed"}
        {h.requester_decision.received_on && " · " + h.requester_decision.received_on}
      </p>}
      {h.decision && <p>Decision recorded {h.decided && stamp(h.decided)} UTC · {h.checker} · {h.decision}</p>}
    </div>)}
    {!busy && !locked && r.can_request && last?.status === "approved" && latestFinding(r) === "unpaid" && (
      <SettlementReversalPreview url={base + path + "/" + last.id + "/reversal-preview"}
        execute={payload => save(path + "/" + last.id + "/execute-single-reversal", payload,
          "Payment reversed. Previous cash book lock restored.")} />
    )}
    {locked ? <p>This case is read-only while adjusted or reversed.</p> :
      pending && !selfReview && (last.own || !r.can_check) ? <p>An independent finance user uninvolved in these transactions must review the finding.</p> :
      <>
        {!pending && last?.status==="approved" && last.finding.classification==="unpaid" && !last.requester_decision && r.can_request &&
          <div className="space-y-2 rounded-xl border border-amber-500 p-3">
            <p>Review later loans and the original ledger first. A full reversal requires separate payment adjustment approval.</p>
            <label className="block"><input type="checkbox" checked={confirmed} onChange={e=>setConfirmed(e.target.checked)}/> I reviewed the linked loans and cash evidence.</label>
            <Button disabled={busy || !confirmed} onClick={()=>void save(path+"/"+last.id+"/request-reversal",{},
              "Reversal requested. Awaiting separate approval.")}>Request reversal of {formatMoney(Number(r.amount))}</Button>
          </div>}
        <h4 className="font-bold">{selfReview ? "Review your submission" : pending ? "Independent decision" : last ? "Submit a revised finding" : "Record a finding"}</h4>
        {selfReview && <div className="space-y-2 rounded-xl border border-amber-500 p-3">
          <p>This decision will be logged under your account. It cannot reverse a payment or change the loan balance.</p>
          <label className="block">Outcome to confirm
            <select className="w-full rounded-lg border bg-background p-2" value={kind} disabled={busy}
              onChange={e=>{setKind(e.target.value as Classification);setReceived("");}}>
              <option value="investigating">Select an outcome to confirm</option>
              {choices.filter(([key])=>key!=="investigating").map(([key,value])=><option key={key} value={key}>{value}</option>)}
            </select>
          </label>
          <p className="text-xs">To reject the submission, enter the evidence reference and reason below. Rejection returns it for revision.</p>
        </div>}
        {!pending && <select aria-label="Finding" className="w-full rounded-lg border bg-background p-2" value={kind}
          onChange={e=>{setKind(e.target.value as Classification);setReceived("");}}>
          {choices.map(([key,value])=><option key={key} value={key}>{value}</option>)}
        </select>}
        {(!pending || selfReview) && kind === "top_up" &&
          <p>Identify the top-up agreement, amount applied to the old loan and net payout in your evidence and notes.</p>}
        {(!pending || selfReview) && kind === "reborrowed" &&
          <p>Verify the cash receipt and separate disbursement for {r.next_reference}. Record both references below.</p>}
        {(!pending || selfReview) && kind === "incorrect_entry" &&
          <p>Describe the incorrect entry and the supporting record. This finding does not correct the ledger.</p>}
        {(!pending || selfReview) && needsDate && <label className="block">Actual receipt date<Input type="date" value={received} onChange={e=>setReceived(e.target.value)}/></label>}
        <label className="block">{pending && !selfReview ? "Independent evidence reference" : "Evidence or report reference"}
          <Input maxLength={180} placeholder="Cash book page or signed report number" value={evidence} onChange={e=>setEvidence(e.target.value)}/></label>
        <label className="block">{pending ? "Decision reason" : "Findings and outstanding checks"}
          <Textarea value={notes} maxLength={pending?600:1000} onChange={e=>setNotes(e.target.value)}/></label>
        <p className="text-xs">Enter at least 5 characters for the reference and 10 for the notes. Exclude personal identifiers.</p>
        {pending ? <div className="flex flex-wrap gap-2"><Button variant="outline" disabled={disabled} onClick={()=>decide(false)}>{selfReview ? "Reject case" : "Reject"}</Button>
          <Button disabled={disabled || (selfReview && (kind==="investigating" || (needsDate && !received)))} onClick={()=>decide(true)}>
            {selfReview ? "Confirm outcome" : "Approve finding only"}
          </Button></div> :
          <Button disabled={disabled || (needsDate && !received)} onClick={()=>void save(path,{
            classification,evidence,notes,received_on:needsDate?received:null,expected_amount:r.amount,previous_id:last?.id??null,
          },"Finding sent for independent review.")}>Submit for review</Button>}
      </>}
  </section>;
}
