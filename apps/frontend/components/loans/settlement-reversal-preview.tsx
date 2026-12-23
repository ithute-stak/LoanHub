"use client";

import {useState} from "react";
import {api} from "@/lib/api";
import {formatMoney} from "@/lib/format";
import {getErrorMessage} from "@/utils/apiError";
import {Button} from "@/components/ui/button";

type Amount = number | string;
type Day = {
  date: string; status: string; issues: string[];
  opening: Amount; new_opening: Amount | null; incoming: Amount; new_incoming: Amount;
  outgoing: Amount; closing: Amount; projected: Amount | null; declared: Amount | null;
};
type ApprovalRecord = {
  approved_at: string; approved_by: string; reference: string; amount: string;
  reason: string; evidence: string; projected_balance: string;
};
type Preview = {
  execution_version?: string;
  approval_version?: string;
  approval_record?: ApprovalRecord | null;
  as_of: string; warnings: string[]; journal: string; days: Day[];
  loan: {
    balance: Amount; overdue: Amount; status: string; maturity: string; paid: Amount;
    instalments: Array<{
      number: number; date: string; principal: Amount; interest: Amount; fees: Amount; due: Amount; late: number;
    }>;
  };
  lines: Array<{name: string; code: string; debit: Amount; credit: Amount}>;
};

const money = (value: Amount | null) => value === null ? "—" : formatMoney(Number(value));

function Grid({caption, headers, rows}: {caption: string; headers: string[]; rows: string[][]}) {
  return <div className="max-h-80 overflow-auto rounded-lg border" tabIndex={0} aria-label={caption}>
    <table className="w-full whitespace-nowrap text-right text-xs tabular-nums">
      <caption className="p-2 text-left text-sm font-semibold">{caption}</caption>
      <thead className="sticky top-0 bg-background">
        <tr>{headers.map(h => <th scope="col" key={h} className="p-2 first:text-left">{h}</th>)}</tr>
      </thead>
      <tbody>{rows.map((row, index) => <tr key={index} className="border-t even:bg-muted/40">
        {row.map((cell, i) => <td key={i} className="p-2 first:text-left">{cell}</td>)}
      </tr>)}</tbody>
    </table>
  </div>;
}

function Projection({data}: {data: Preview}) {
  const {loan, days} = data;
  const first = days[0];
  const last = days[days.length - 1];
  return <div className="space-y-3">
    <p>As of {data.as_of} (Maseru) · Original schedule only. No new fees or penalties included.</p>
    <div className="grid gap-2 sm:grid-cols-2">
      <div className="rounded-lg bg-muted p-3">Restored balance
        <strong className="block text-lg">{money(loan.balance)}</strong></div>
      <div className="rounded-lg bg-muted p-3">Past due
        <strong className="block text-lg">{money(loan.overdue)}</strong></div>
    </div>
    <p>Projected status {loan.status} · Paid {money(loan.paid)} · Matures {loan.maturity}</p>
    {data.warnings.length > 0 && <ul className="list-disc space-y-1 rounded-lg border border-amber-500 py-2 pl-6 pr-2">
      {data.warnings.map(w => <li key={w}>{w}</li>)}
    </ul>}
    <Grid caption="Restored repayment schedule" headers={["Due date","Principal","Interest","Fees","Outstanding","Days late"]}
      rows={loan.instalments.map(i => [i.date,money(i.principal),money(i.interest),money(i.fees),money(i.due),String(i.late)])}/>
    <Grid caption={"Proposed offset for " + data.journal} headers={["Account","Debit","Credit"]}
      rows={data.lines.map(l => [l.code + " · " + l.name,money(l.debit),money(l.credit)])}/>
    <h5 className="font-semibold">Branch cash book · {days.length} days checked</h5>
    <p>{first.date} receipts would change from {money(first.incoming)} to {money(first.new_incoming)}.</p>
    <p>{last.date} expected close · Recorded {money(last.closing)} · Projected {money(last.projected)}</p>
    <p>Declared counts stay fixed. A missing carry or inconsistent total stops the projection.</p>
    {days.filter(d => d.issues.length).map(d =>
      <p key={d.date} className="text-destructive">{d.date} · {d.issues.join(" · ")}</p>)}
    <details>
      <summary className="cursor-pointer font-medium">Compare daily balances</summary>
      <Grid caption="Daily cash book reconciliation"
        headers={["Day","Status","Opening","New opening","Receipts","New receipts","Out","Expected","New expected","Declared"]}
        rows={days.map(d => [d.date,d.status.replaceAll("_"," "),money(d.opening),money(d.new_opening),
          money(d.incoming),money(d.new_incoming),money(d.outgoing),money(d.closing),money(d.projected),money(d.declared)])}/>
    </details>
  </div>;
}

function ApprovalOnly({url, data}: {url: string; data: Preview}) {
  const [record, setRecord] = useState(data.approval_record);
  const [reason, setReason] = useState("");
  const [evidence, setEvidence] = useState("");
  const [checked, setChecked] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  if (record) return <div role="status" className="rounded-lg border p-3">
    <h5 className="font-bold">Approval recorded · No reversal posted</h5>
    <p>{record.reference} · {money(record.amount)} · Projected balance {money(record.projected_balance)}</p>
    <p>{record.approved_at} · {record.approved_by}</p>
    <p>{record.evidence} · {record.reason}</p>
  </div>;
  if (!data.approval_version) return null;
  async function save() {
    setSaving(true);
    try {
      const response = await api.post<ApprovalRecord>(url.replace(/reversal-preview$/, "reversal-approval-only"), {
        reason, evidence, reviewed: checked, version: data.approval_version,
      });
      setRecord(response.data);
    } catch (e) {
      setError(getErrorMessage(e, "Unable to confirm approval. Refresh the preview before retrying."));
    } finally {
      setSaving(false);
    }
  }
  return <fieldset disabled={saving} className="space-y-3 rounded-lg border border-amber-500 p-3">
    <legend className="font-bold">Requester approval only</legend>
    <p>This records your decision for this revision. Payment, loan balance, journal and cash book stay unchanged.</p>
    <label className="block">Evidence or report reference
      <input className="block w-full rounded border bg-background p-2" maxLength={180}
        value={evidence} onChange={e => setEvidence(e.target.value)}/></label>
    <label className="block">Approval reason
      <textarea className="block w-full rounded border bg-background p-2" maxLength={600}
        value={reason} onChange={e => setReason(e.target.value)}/></label>
    <label className="block"><input type="checkbox" checked={checked} onChange={e => setChecked(e.target.checked)}/> I reviewed this preview and the cash book warnings. Financial execution remains blocked.</label>
    <Button type="button" disabled={saving || !!error || !checked || reason.trim().length < 10 || evidence.trim().length < 5}
      onClick={() => void save()}>{saving ? "Recording…" : "Record approval only"}</Button>
    {error && <p role="alert" className="text-destructive">{error} Refresh the preview to check the decision.</p>}
  </fieldset>;
}

type Execute = (payload: object) => Promise<void>;

function ExecuteSingle({data, execute}: {data: Preview; execute: Execute}) {
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState("");
  const [confirmation, setConfirmation] = useState("");
  const [checked, setChecked] = useState(false);
  const [sent, setSent] = useState(false);
  const record = data.approval_record;
  if (!record || !data.execution_version) return null;
  const phrase = "REVERSE " + record.reference + " " + Number(record.amount).toFixed(2);
  if (!open) return <Button type="button" variant="outline" onClick={() => setOpen(true)}>
    Review one-time reversal
  </Button>;
  return <fieldset disabled={sent} className="space-y-3 rounded-lg border border-destructive p-3">
    <legend className="font-semibold">Financial action · {record.reference}</legend>
    <p>Execution will reopen {data.days[0].date} only for this correction, reverse {money(record.amount)},
      restore {money(data.loan.balance)} outstanding, update linked cash balances across {data.days.length} days
      and relock the original day. This changes the live loan and accounts.</p>
    <label className="block">Reason for execution
      <textarea className="block w-full rounded border bg-background p-2" maxLength={400} value={reason}
        onChange={e => setReason(e.target.value)}/></label>
    <label className="block">Type <strong>{phrase}</strong> to confirm
      <input autoComplete="off" className="block w-full rounded border bg-background p-2" value={confirmation}
        onChange={e => setConfirmation(e.target.value)}/></label>
    <label className="block"><input type="checkbox" checked={checked} onChange={e => setChecked(e.target.checked)}/> I have checked the evidence, the cash book warnings and the impact on the borrower.</label>
    <div className="flex flex-wrap gap-2">
      <Button type="button" variant="outline" onClick={() => {
        setOpen(false); setReason(""); setConfirmation(""); setChecked(false);
      }}>Cancel</Button>
      <Button type="button" className="bg-destructive text-destructive-foreground" disabled={sent || !checked || confirmation !== phrase || reason.trim().length < 10}
        onClick={() => {
          setSent(true);
          void execute({version: data.execution_version, confirmation, reason, acknowledge: checked});
        }}>Execute reversal of {money(record.amount)}</Button>
    </div>
  </fieldset>;
}

export function SettlementReversalPreview({url, execute}: {url: string; execute: Execute}) {
  const [data, setData] = useState<Preview | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  async function load() {
    setLoading(true);
    setError("");
    setData(null);
    try {
      const response = await api.get<Preview>(url, {headers: {"X-LoanHub-Cache": "bypass"}});
      setData(response.data);
    } catch (e) {
      setError(getErrorMessage(e, "Unable to reconcile this settlement. Refresh the case."));
    } finally {
      setLoading(false);
    }
  }
  return <section className="min-w-0 space-y-3 rounded-xl border p-3" aria-busy={loading}>
    <h4 className="font-bold">Historical Settlement Reversal</h4>
    <p>Opening or refreshing the preview leaves the receipt, loan, journals and cash book unchanged.</p>
    <div className="flex flex-wrap gap-2">
      <Button type="button" variant="outline" disabled={loading} onClick={() => void load()}>
        {loading ? "Reconciling…" : data ? "Refresh preview" : "Preview reversal"}
      </Button>
      {data && <Button type="button" variant="outline" onClick={() => setData(null)}>Hide preview</Button>}
    </div>
    {error && <p role="alert" className="text-destructive">{error}</p>}
    {data && <><Projection data={data}/><ApprovalOnly url={url} data={data}/><ExecuteSingle data={data} execute={execute}/></>}
  </section>;
}
