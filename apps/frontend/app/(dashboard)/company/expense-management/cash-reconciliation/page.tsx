"use client";

import { useEffect, useState, type FormEvent } from "react";
import { AlertTriangle, RefreshCw } from "lucide-react";
import { api } from "@/lib/api";
import { formatMoney } from "@/lib/format";
import { useTenant } from "@/provider/tenantProvider";
import { getErrorMessage } from "@/utils/apiError";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";

const root = "/expense-management/cash-reconciliation";
const kinds = {
  bank_withdrawal: "Bank withdrawal", owner_capital: "Owner capital",
  branch_transfer: "Branch transfer", other_funding: "Other funding", cash_count: "Physical count",
};
type Day = {
  day: string; status: string; opening: number; added: number; incoming: number; outgoing: number;
  closing: number; declared: number | null; archived: number | null; pending: number;
  gap: number; mixed: boolean; carry_error: boolean; totals_error: boolean;
};
type RecordItem = {
  id: string; day: string; kind: keyof typeof kinds; amount: string; expected_close: string;
  reference: string; notes: string; status: string; own: boolean; reason: string | null; created: string;
};
type Report = {
  branch: string; today: string; controls: boolean; journal: number; days: Day[];
  can_capture: boolean; can_review: boolean; evidence: RecordItem[];
  exceptions: { day: string; journal: string | null; issue: string; difference: number }[];
};
const money = (value: number | string) => formatMoney(Number(value), "LSL");
const cents = (value: number | string) => Math.round(Number(value) * 100);
const delta = (a: number | string, b: number | string) => money((cents(a) - cents(b)) / 100);
const changed = (d: Day) => d.archived != null && cents(d.archived) !== cents(d.closing);
const panel = "rounded-2xl border bg-card p-4 shadow-sm space-y-3";
const select = "block w-full rounded-md border bg-background p-2 text-sm";
function flags(d: Day) {
  return [d.closing < 0 && "Negative", changed(d) && "Archive differs", d.carry_error && "Carry mismatch",
    d.totals_error && "Totals differ", d.mixed && "Mixed channels", d.gap > 0 && d.gap + " missing days",
    d.pending > 0 && "Pending entries", d.declared != null && cents(d.declared) !== cents(d.closing) && "Count differs"]
    .filter(Boolean).join(" · ");
}

export default function CashReconciliationPage() {
  const { activeCompanyId, activeBranchId, activeRole } = useTenant();
  if (!activeCompanyId) return <p>Select a company to review branch cash.</p>;
  return <Workspace key={[activeCompanyId,activeBranchId,activeRole].join("/")} branchId={activeBranchId} />;
}

function Workspace({ branchId }: { branchId: string | null }) {
  const [report, setReport] = useState<Report | null>(null);
  const [path, setPath] = useState("");
  const [selected, setSelected] = useState("");
  const [filter, setFilter] = useState("all");
  const [kind, setKind] = useState<keyof typeof kinds>("bank_withdrawal");
  const [amount, setAmount] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [version, setVersion] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    const signal = controller.signal;
    async function load() {
      const { data: branch } = await api.get<{ id: string } | null>(root, { signal });
      if (!branch || (branchId && branchId !== branch.id)) {
        if (!signal.aborted) setError("Cash review is unavailable for this branch.");
        return;
      }
      const url = root + "/" + branch.id;
      const { data } = await api.get<Report>(url, { signal });
      if (!signal.aborted) {
        setPath(url);
        setReport(data);
        setSelected(previous => data.days.some(d => d.day === previous) ? previous : data.days.at(-1)?.day ?? "");
      }
    }
    void load().catch(e => { if (!signal.aborted) setError(getErrorMessage(e, "Could not load branch cash.")); });
    return () => controller.abort();
  }, [branchId, version]);

  function refresh() {
    setError(""); setReport(null); setAmount(""); setVersion(v => v + 1);
  }
  async function save(suffix: string, payload: object) {
    if (busy || !path) return;
    setBusy(true); setError(""); setNotice("");
    try {
      await api.post(path + "/evidence" + suffix, payload);
      setNotice("Saved to the evidence register. No financial entry was posted.");
      refresh();
    } catch (e) {
      setError(getErrorMessage(e, "Check the evidence register before retrying."));
    } finally { setBusy(false); }
  }
  const days = report?.days ?? [];
  const latest = days.at(-1);
  const first = days.find(d => d.closing < 0);
  const day = days.find(d => d.day === selected);
  const visible = [...days].reverse().filter(d => filter === "all" || (filter === "negative" && d.closing < 0)
    || (filter === "archive" && changed(d)) || (filter === "issues" && (d.gap || d.totals_error || d.carry_error)));
  const funding = (report?.evidence ?? []).filter(r => r.kind !== "cash_count");
  const byStatus = (status: string) => money(funding.filter(r => r.status === status)
    .reduce((sum, r) => sum + cents(r.amount), 0) / 100);
  function capture(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!day) return;
    const fields = new FormData(event.currentTarget);
    void save("", { day: day.day, kind, amount, expected_close: day.closing,
      reference: fields.get("reference"), notes: fields.get("notes") });
  }
  return <main className="space-y-4 text-sm">
    <header className="flex flex-wrap items-center justify-between gap-3">
      <div><p className="font-semibold text-muted-foreground">{report?.branch} · Evidence only</p>
        <h1 className="text-2xl font-bold">Branch Cash Funding and Reconciliation</h1></div>
      <Button variant="outline" disabled={busy} onClick={refresh}><RefreshCw className="size-4" /> Refresh</Button>
    </header>
    {notice && <p role="status">{notice}</p>}
    {error && <p className="text-destructive" role="alert">{error}</p>}
    {!report && !error && <p role="status">Checking branch ledgers…</p>}
    {report && !latest && <p>No branch days recorded. Opening this screen creates no entries.</p>}
    {report && latest && <>
      <section className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        {[
          ["Expected close · " + latest.day, money(latest.closing)],
          ["Cash on Hand journal · " + report.today, money(report.journal)],
          ["Book less journal", delta(latest.closing, report.journal)],
          ["Latest submissions that differ", String(days.filter(changed).length)],
        ].map(([label,value]) => <div className={panel} key={label}><p className="text-muted-foreground">{label}</p>
          <strong className="text-xl tabular-nums">{value}</strong></div>)}
      </section>
      <section className="rounded-xl border border-amber-500/50 bg-amber-500/10 p-4 space-y-1">
        <h2 className="flex items-center gap-2 font-semibold"><AlertTriangle className="size-4" />
          {days.length} recorded days · {days.filter(d => d.closing < 0).length} negative closes ·
          Cash controls {report.controls ? "enabled" : "disabled"}</h2>
        {first && <p>First negative close on {first.day}. Opening {money(first.opening)}, receipts {money(first.incoming)},
          payouts {money(first.outgoing)}, closing {money(first.closing)}.</p>}
        <p>{days.filter(d => d.declared != null).length} declared closes. A negative balance alone does not prove missing cash.</p>
        {days.some(d => d.mixed) && <p>Mixed payment channels detected. The combined ledger is not a physical cash total.</p>}
        {latest.day !== report.today && <p>No ledger for today. The book and journal have different cutoffs.</p>}
      </section>
      <section className={panel}>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="font-semibold">Daily reconciliation</h2>
          <select aria-label="Filter days" className="rounded-md border bg-background p-2" value={filter} onChange={e=>setFilter(e.target.value)}>
            <option value="all">All days</option><option value="negative">Negative closes</option>
            <option value="archive">Archive differences</option><option value="issues">Gaps and calculation errors</option>
          </select>
        </div>
        <p className="text-muted-foreground">Opening includes additional funds. The archive shows the latest submitted close for each day.</p>
        <div className="max-h-80 overflow-auto"><table className="w-full whitespace-nowrap text-right tabular-nums">
          <thead className="sticky top-0 bg-card"><tr>{["Day","Opening","Added at opening","In","Out","Expected","Archived","Declared","Checks"].map(k=><th key={k} className="p-2">{k}</th>)}</tr></thead>
          <tbody>{visible.map(d=><tr key={d.day} className={d.day===selected ? "bg-primary/10" : "border-t"}>
            <td className="p-2">{d.day}</td>
            {[d.opening,d.added,d.incoming,d.outgoing,d.closing,d.archived,d.declared].map((v,i)=>
              <td className="p-2" key={i}>{v == null ? "—" : money(v)}</td>)}
            <td className="p-2">{flags(d) || "No variance flagged"}</td>
          </tr>)}</tbody></table>{!visible.length && <p>No matching days.</p>}</div>
      </section>
      <section className={panel}>
        <h2 className="font-semibold">Payment and legacy receipt checks</h2>
        {report.exceptions.map((x,i)=><p key={i}>{x.day} · {x.journal ?? "No matching journal"} · {x.issue} · {money(x.difference)}</p>)}
        {!report.exceptions.length && <p>No payment differences or legacy receipts flagged.</p>}
        <p className="text-muted-foreground">Check source documents before drawing conclusions. Manual entries and timing differences may also affect the journal.</p>
      </section>
      <div className="grid gap-4 lg:grid-cols-2">
        {report.can_capture && day && <form className={panel} onSubmit={capture}>
          <h2 className="font-semibold">Record evidence</h2>
          <p>Keep the original document. Saving here never posts funding, declares a closing balance or unlocks a day.</p>
          <label className="block">Business date
            <select className={select} value={selected} onChange={e=>setSelected(e.target.value)}>
              {[...days].reverse().map(d=><option key={d.day} value={d.day}>{d.day} · {d.status}</option>)}
            </select></label>
          <label className="block">Evidence type
            <select className={select} value={kind} onChange={e=>setKind(e.target.value as keyof typeof kinds)}>
              {Object.entries(kinds).map(([k,v])=><option key={k} value={k}>{v}</option>)}
            </select></label>
          <label className="block">Amount in LSL
            <Input required type="number" step="0.01" min={kind==="cash_count" ? "0" : "0.01"} value={amount}
              onChange={e=>setAmount(e.target.value)} /></label>
          <p>Expected close {money(day.closing)}
            {kind==="cash_count" && amount && !day.mixed && <> · Count less expected {delta(amount,day.closing)}</>}</p>
          <label className="block">Document or count sheet reference
            <Input name="reference" required minLength={3} maxLength={90} placeholder="Reference from the original evidence" /></label>
          <label className="block">Source and verification notes
            <Textarea name="notes" required minLength={5} maxLength={500} placeholder="Where can a reviewer find the evidence? Exclude personal and banking details." /></label>
          <Button disabled={busy} type="submit">Save evidence only</Button>
        </form>}
        <section className={panel}>
          <h2 className="font-semibold">Evidence register · {report.evidence.length}</h2>
          <div className="grid gap-2 rounded-xl bg-muted p-3 tabular-nums">
            <strong>Funding evidence only · Excludes physical counts</strong>
            <p>Awaiting review · {byStatus("evidence_recorded")}</p>
            <p>Checked · {byStatus("evidence_checked")}</p>
            <p>Disputed · {byStatus("evidence_disputed")}</p>
          </div>
          <p>Checks require another authorised reviewer. Checked evidence stays separate from the cash book.</p>
          {!report.evidence.length && <p>No evidence recorded yet.</p>}
          <div className="max-h-[34rem] space-y-3 overflow-auto">
            {report.evidence.map(r=><article className="space-y-2 rounded-xl border p-3 break-words" key={r.id}>
              <strong>{r.day} · {kinds[r.kind]} · {money(r.amount)}</strong>
              <p>{r.reference} · {r.status.replace("evidence_", "")} {r.own && "· Your entry"}</p>
              <p>{r.notes}</p>
              <p className="text-xs text-muted-foreground">Captured {r.created.slice(0, 16).replace("T", " ")} UTC
                {" · "}Expected close at capture {money(r.expected_close)}</p>
              {r.kind==="cash_count" && !days.find(d=>d.day===r.day)?.mixed &&
                <p>Count less expected at capture {delta(r.amount,r.expected_close)}</p>}
              {r.reason && <p>Review notes · {r.reason}</p>}
              {report.can_review && !r.own && r.status==="evidence_recorded" &&
                <form className="space-y-2" onSubmit={event=>{
                  event.preventDefault();
                  const fields = new FormData(event.currentTarget);
                  void save("/" + r.id + "/review", { outcome: fields.get("outcome"), reason: fields.get("reason") });
                }}>
                  <select required aria-label="Review outcome" className={select} name="outcome" defaultValue="">
                    <option disabled value="">Choose an outcome</option><option value="checked">Checked against evidence</option>
                    <option value="disputed">Disputed</option>
                  </select>
                  <Textarea required name="reason" minLength={5} maxLength={500} aria-label="Review notes" placeholder="Record what you checked" />
                  <Button type="submit" variant="outline" disabled={busy}>Save review only</Button>
                </form>}
            </article>)}
          </div>
        </section>
      </div>
    </>}
  </main>;
}
