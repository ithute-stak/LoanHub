"use client";

import { useState } from "react";
import { api } from "@/lib/api";
import Link from "next/link";

export default function GroupLoanReportPage() {
    const [start, setStart] = useState("");
    const [end, setEnd] = useState("");
    const [group, setGroup] = useState("");
    const [bank, setBank] = useState("");
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState("");
    async function download(format: "pdf" | "xlsx") {
        setBusy(true);
        setError("");
        try {
            const response = await api.get<Blob>(`/reports/group-loans.${format}`, {
                params: { period_start: start, period_end: end, group: group.trim(), bank: bank.trim() },
                responseType: "blob",
            });
            const url = URL.createObjectURL(response.data);
            const anchor = document.createElement("a");
            anchor.href = url;
            anchor.download = `group-loans.${format}`;
            document.body.appendChild(anchor);
            anchor.click();
            anchor.remove();
            URL.revokeObjectURL(url);
        } catch {
            setError("Unable to export. Verify the filters and company administrator permissions.");
        } finally {
            setBusy(false);
        }
    }
    const disabled = busy || !start || !end || start > end;
    return <main className="space-y-6">
        <Link href="/company/documents?tab=reports" className="text-sm text-primary">← Reports</Link>
        <section className="rounded-2xl border bg-card p-6 space-y-5">
            <h1 className="text-2xl font-bold">Group Loan Report</h1>
            <p className="text-sm text-muted-foreground">Filter loans by actual borrowing date, current employer group and bank. Paid and owed are current recorded amounts, not balances at the end of the selected period.</p>
            <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
                <label className="grid gap-2 text-sm">From<input type="date" value={start} onChange={e => setStart(e.target.value)} className="rounded-lg border bg-background p-3" /></label>
                <label className="grid gap-2 text-sm">To<input type="date" value={end} onChange={e => setEnd(e.target.value)} className="rounded-lg border bg-background p-3" /></label>
                <label className="grid gap-2 text-sm">Employer group<input value={group} onChange={e => setGroup(e.target.value)} placeholder="All groups (or exact name/code)" className="rounded-lg border bg-background p-3" /></label>
                <label className="grid gap-2 text-sm">Bank<input value={bank} onChange={e => setBank(e.target.value)} placeholder="All banks (or exact name)" className="rounded-lg border bg-background p-3" /></label>
            </div>
            <p className="text-sm text-muted-foreground">Confidential exports contain full account numbers where available. Company owners and administrators only.</p>
            <div className="flex flex-wrap gap-3">
                <button disabled={disabled} onClick={() => void download("pdf")} className="rounded-lg bg-primary px-5 py-3 text-primary-foreground disabled:opacity-50">Download PDF</button>
                <button disabled={disabled} onClick={() => void download("xlsx")} className="rounded-lg border px-5 py-3 disabled:opacity-50">Download Excel</button>
            </div>
            {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
        </section>
    </main>;
}
