"use client";

import { useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";

type Payroll = {
  staff?: string | null; reference?: string | null; period?: string | null;
  gross?: string; deductions?: string; net?: string;
};
type Budget = { disposable: string; estimate: string };

export function RegistrationIncome({ file, government, verified, checking, commitment, employee, verify, applyGross }: {
  file?: File;
  government: boolean;
  verified: boolean;
  checking: boolean;
  commitment: number;
  employee: string;
  verify: (number: string) => void;
  applyGross: (amount: number) => void;
}) {
  const pending = useRef<AbortController | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [pay, setPay] = useState<Payroll>();
  const [budget, setBudget] = useState<Budget>();
  const [inputs, setInputs] = useState({ net: "", living: "", debt: "", dependants: "" });

  useEffect(() => () => pending.current?.abort(), []);

  async function preview(scan: boolean) {
    if (pending.current) return;
    const request = new AbortController();
    pending.current = request;
    setBusy(true);
    setBudget(undefined);
    setError("");
    try {
      const config = { signal: request.signal, timeout: 45000 };
      if (scan && file) {
        const body = new FormData();
        body.append("payslip", file);
        const { data } = await api.post<Payroll>("/company-clients/registration-payslip-preview", body, config);
        if (!request.signal.aborted) setPay(data);
      } else {
        const { data } = await api.post<Budget>("/company-clients/registration-budget", inputs, config);
        if (!request.signal.aborted) setBudget(data);
      }
    } catch {
      if (!request.signal.aborted) setError(scan
        ? "Unable to read this payslip. Check the original and enter details manually."
        : "Check the budget amounts and company lending policy. No estimate available.");
    } finally {
      pending.current = null;
      if (!request.signal.aborted) setBusy(false);
    }
  }

  return <fieldset disabled={busy} className="space-y-3 rounded-xl border p-4 text-sm">
    {government && file && <>
      <Button type="button" variant="outline" onClick={() => void preview(true)}>Read government payslip</Button>
      {pay && <div className="space-y-2">
        <p>Pay period · {pay.period || "Check original"}. Confirm the borrower, period and numbers before using them.</p>
        {([["Staff No.", pay.staff], ["Employee reference", pay.reference]] as const).map(([label, value]) =>
          <div key={label} className="flex flex-wrap items-center gap-2">
            {label} · {value || "Check original"}
            {value && <Button type="button" size="sm" variant="outline" disabled={checking} onClick={() => verify(value)}>Use and check in CDAS</Button>}
          </div>)}
        {employee && (pay.staff || pay.reference) && employee !== pay.staff && employee !== pay.reference &&
          <p role="alert">The entered employee number differs from the numbers read. Check the original before continuing.</p>}
        {pay.gross && pay.net ? <>
          <p>Gross M{pay.gross} · Deductions M{pay.deductions} · Take-home M{pay.net}</p>
          <Button type="button" variant="outline" disabled={!verified} onClick={() => {
            applyGross(Number(pay.gross));
            setInputs({ ...inputs, net: pay.net || "" });
            setBudget(undefined);
          }}>Use gross income and take-home pay</Button>
        </> : <p>Totals could not be reconciled. Check the original and enter income manually.</p>}
      </div>}
    </>}
    <h4 className="font-semibold">Monthly affordability estimate</h4>
    <p>Tracked external instalments · M{commitment.toFixed(2)}. Include all loan instalments paid outside payroll.
      Exclude deductions already reflected in take-home pay. Enter zero where applicable.</p>
    <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
      {([["net", "Take-home pay (M)"], ["living", "Living expenses (M)"], ["debt", "Non-payroll instalments (M)"],
        ["dependants", "Dependants"]] as const).map(([key, label]) => <label key={key}>{label}
        <Input type="number" min="0" step={key === "dependants" ? "1" : "0.01"} value={inputs[key]}
          onChange={event => { setInputs({ ...inputs, [key]: event.target.value }); setBudget(undefined); setError(""); }} />
      </label>)}
    </div>
    <Button type="button" variant="outline" disabled={Object.values(inputs).some(v => !v)}
      onClick={() => void preview(false)}>Estimate monthly capacity</Button>
    <div role="status">
      {busy ? "Checking…" : error || (budget && <p>Disposable income M{budget.disposable} · Estimated monthly instalment limit M{budget.estimate}</p>)}
    </div>
    <p className="text-xs text-muted-foreground">Indicative only, based on entered amounts and company policy. No CDAS affordability enquiry or loan approval. Budget inputs clear when you leave this step.</p>
  </fieldset>;
}
