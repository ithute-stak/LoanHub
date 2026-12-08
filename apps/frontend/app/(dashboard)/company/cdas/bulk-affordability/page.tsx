"use client";

import {useEffect, useState} from "react";
import Link from "next/link";
import {api} from "@/lib/api";
import {Button} from "@/components/ui/button";
import {getErrorMessage} from "@/utils/apiError";

type Preview = {
  total: number; unique_candidates: number; duplicate_candidates: number;
  page: number; page_size: number; estimated_capacity: number; environment: string;
  request_reserve: number; requests_per_report: number;
  budget: {remaining: number; limit: number; request_date: string};
  items: {account_id: string; account_reference: string; employee_number: string; verified: boolean; status: string}[];
};

export default function BulkAffordabilityPage() {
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
      <p className="mt-2 text-sm text-muted-foreground">Candidate discovery only. No CDAS requests, charges, assessments or PDF results have been generated. Consent review is required before execution.</p>
    </section>
    {loading && <p role="status">Loading candidates…</p>}
    {error && <p role="alert" className="text-destructive">{error}</p>}
    {data && <>
      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        {[[ "Candidate accounts", data.total], ["Unique payroll numbers", data.unique_candidates], ["Duplicate candidates", data.duplicate_candidates], ["Estimated daily report capacity", data.estimated_capacity]].map(([label,value]) => <div key={label} className="rounded-xl border bg-card p-4"><p className="text-sm text-muted-foreground">{label}</p><p className="mt-1 text-2xl font-bold">{value}</p></div>)}
      </div>
      <p className="text-sm text-muted-foreground">{data.environment.toUpperCase()} · {data.budget.remaining}/{data.budget.limit} requests remaining on {data.budget.request_date}. Estimate reserves {data.request_reserve} requests and assumes {data.requests_per_report} reads per report; authentication and retries may lower capacity.</p>
      <div className="overflow-x-auto rounded-xl border bg-card">
        <table className="w-full text-left text-sm"><thead><tr className="border-b"><th className="p-3">Client reference</th><th className="p-3">Employee number</th><th className="p-3">Payroll profile</th><th className="p-3">Review status</th></tr></thead>
        <tbody>{data.items.map(row => <tr key={row.account_id} className="border-b"><td className="p-3">{row.account_reference}</td><td className="p-3">{row.employee_number}</td><td className="p-3">{row.verified ? "Previously verified" : "Unverified"}</td><td className="p-3">{row.status === "duplicate_employee_number" ? "Duplicate — blocked" : "Consent review required"}</td></tr>)}</tbody></table>
        {!data.items.length && <p className="p-4 text-sm text-muted-foreground">No matching active payroll accounts in this scope.</p>}
      </div>
      <div className="flex flex-wrap items-center gap-3"><Button variant="outline" disabled={page <= 1} onClick={() => setPage(p => p-1)}>Previous</Button><span className="text-sm">Page {page} of {Math.max(1, Math.ceil(data.total/data.page_size))}</span><Button variant="outline" disabled={page*data.page_size >= data.total} onClick={() => setPage(p => p+1)}>Next</Button></div>
    </>}
  </main>;
}
