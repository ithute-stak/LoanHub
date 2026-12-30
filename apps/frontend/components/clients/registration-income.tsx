"use client";

import { useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";

type Payroll = {
  staff?: string | null; reference?: string | null; period?: string | null;
  gross?: string; deductions?: string; net?: string;
};
export type MatchedIncome = {
  gross: string; deductions: string; net: string; receipt: string; signature: string;
};
export type Budget = {
  payroll_debt?: string;
  limiting_factors?: string[];
  disposable: string; estimate: string; monthly_commitments: string; outside_payroll: string;
  allowances: string; minimum_remaining: string; remaining: string; source: "manual" | "matched_payslip";
};
export type BudgetInputs = Record<"net" | "living" | "debt" | "dependants" | "loanhub" | "payroll_debt", string>;

function budgetRequest(inputs: BudgetInputs, government: boolean, matched: MatchedIncome | null | undefined,
                       commitment: number, hasLoanHubPayments: boolean, missingInstalments: boolean,
                       errors = budgetErrors(inputs, government, matched, commitment, hasLoanHubPayments, missingInstalments)) {
  if (Object.keys(errors).length || (government && (!matched || !(Number(matched.net) > 0)))) return null;
  const { net, living, debt, dependants, loanhub, payroll_debt } = inputs;
  return {
    ...(government ? {payroll: matched} : {net}),
    living, debt, dependants, payroll_debt, tracked: commitment.toFixed(2),
    loanhub: hasLoanHubPayments ? loanhub : "0",
  };
}

function budgetErrors(inputs: BudgetInputs, government: boolean, matched: MatchedIncome | null | undefined,
                      commitment: number, hasLoanHubPayments: boolean, missingInstalments: boolean, trackerError?: string) {
  const errors: Partial<Record<keyof BudgetInputs | "tracked", string>> = {};
  // The API accepts twelve whole digits and two decimal places. Compare totals in cents.
  function cents(key: Exclude<keyof BudgetInputs, "dependants">) {
    const value = inputs[key];
    if (!value) errors[key] = "Enter an amount.";
    else if (!/^(?:\d+(?:\.\d{0,2})?|\.\d{1,2})$/.test(value) || Number(value) >= 1e12)
      errors[key] = "Use a non-negative amount with up to 12 whole digits and 2 decimal places.";
    return Math.round(Number(value) * 100);
  }

  if (!government && cents("net") === 0 && !errors.net) errors.net = "Enter positive take-home pay.";
  cents("living");
  if (!/^\d+$/.test(inputs.dependants) || Number(inputs.dependants) > 999)
    errors.dependants = "Enter a whole number from 0 to 999.";
  const additional = cents("debt");
  const internal = hasLoanHubPayments ? cents("loanhub") : 0;
  if (missingInstalments && !errors.debt && !additional) errors.debt = "Include the missing monthly instalments.";
  if (hasLoanHubPayments && !errors.loanhub && !internal) errors.loanhub = "Enter the monthly payment for open LoanHub loans.";
  const deducted = cents("payroll_debt");
  const tracked = Math.round(commitment * 100);
  if (trackerError) errors.tracked = trackerError;
  else if (!Number.isSafeInteger(tracked) || tracked < 0 || tracked >= 1e14)
    errors.tracked = "Check the tracked instalments in the external loan tracker.";
  if (!errors.payroll_debt) {
    if (government && matched && deducted > Math.round(Number(matched.deductions) * 100))
      errors.payroll_debt = "Payroll loan payments exceed total payslip deductions.";
    else if (!errors.debt && !errors.loanhub && !errors.tracked && deducted > tracked + additional + internal)
      errors.payroll_debt = "Payroll loan payments exceed all listed monthly loan payments.";
  }
  return errors;
}

// Retain only the calculated amounts and source for the current registration.
function reviewSummary(data: Budget): Budget {
  const { source, disposable, estimate, monthly_commitments, outside_payroll, allowances,
    minimum_remaining, remaining, payroll_debt, limiting_factors } = data;
  return { source, disposable, estimate, monthly_commitments, outside_payroll, allowances,
    minimum_remaining, remaining, payroll_debt, limiting_factors };
}

function budgetExplanation(budget: Budget) {
  const zero = Number(budget.estimate) === 0;
  const reasons = (budget.limiting_factors ?? []).map(factor => {
    switch (factor) {
      case "minimum_income": return "Take-home pay is below the lender’s minimum income.";
      case "debt_ratio": return zero
        ? "Existing loan payments leave no room under the debt-to-income limit."
        : "The debt-to-income limit includes loans already deducted from pay.";
      case "minimum_remaining": return zero
        ? "No extra payment fits while keeping the required minimum income."
        : "The borrower must retain the required minimum after the instalment.";
      case "disposable_share": return zero
        ? "The lender’s disposable income rule leaves no payment capacity."
        : "The lender limits the share of disposable income available for repayment.";
      case "instalment_share": return "The lender caps each instalment at a share of take-home pay.";
      default: return "";
    }
  }).filter(Boolean);
  return reasons.join(" ");
}

function incomeDiscrepancy(declared: number | null | undefined, matched?: MatchedIncome | null) {
  if (!matched || declared == null || !Number.isFinite(declared) || declared <= 0 || Number(declared.toFixed(2)) !== declared) return null;
  const gross = Number(matched.gross);
  const net = Number(matched.net);
  const difference = Math.round(declared * 100) - Math.round(gross * 100);
  if (!Number.isSafeInteger(difference) || !difference || gross <= 0) return null;

  const reason = declared === net
    ? "Monthly income matches take-home pay."
    : `Monthly income is M${(Math.abs(difference) / 100).toFixed(2)} ${difference > 0 ? "above" : "below"} payslip gross pay.`;
  return `${reason} Check the gross amount of M${gross.toFixed(2)} against the original payslip in Step 3.`;
}

const emptyInputs: BudgetInputs = { net: "", living: "", debt: "", dependants: "", loanhub: "", payroll_debt: "" };

export function RegistrationIncome({ budget, inputs = emptyInputs, setBudget, file, government, verified, payrollExpiresAt, checking, commitment, employee, verify, applyGross, matched, incomeWarning, hasLoanHubPayments, missingInstalments, trackerError }: {
  budget?: Budget;
  inputs?: BudgetInputs;
  setBudget: (inputs: BudgetInputs, value?: Budget) => void;
  file?: File;
  government: boolean;
  verified: boolean;
  payrollExpiresAt?: number;
  checking: boolean;
  commitment: number;
  employee: string;
  verify: (number: string) => void;
  matched?: MatchedIncome | null;
  incomeWarning?: string | null;
  hasLoanHubPayments: boolean;
  missingInstalments: boolean;
  trackerError?: string;
  applyGross?: (amount: number) => void;
}) {
  const pending = useRef<AbortController | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [pay, setPay] = useState<Payroll>();
  const errors = budgetErrors(inputs, government, matched, commitment, hasLoanHubPayments, missingInstalments, trackerError);
  const requestBody = budgetRequest(inputs, government, matched, commitment, hasLoanHubPayments, missingInstalments, errors);
  const [visited, setVisited] = useState<Partial<Record<keyof BudgetInputs, boolean>>>({});

  useEffect(() => () => pending.current?.abort(), []);

  async function preview(scan: boolean) {
    if (pending.current || (!scan && !requestBody)) return;
    // A sleeping tab can delay the parent's expiry timer. Check the clock
    // at both ends of the read-only request, not just on registration review.
    const payrollCurrent = () => !government || (payrollExpiresAt !== undefined && payrollExpiresAt > Date.now());
    const expiredMessage = "CDAS confirmation expired. Verify the payslip again.";
    if (!scan && !payrollCurrent()) {
      setBudget(inputs);
      setError(expiredMessage);
      return;
    }
    const request = new AbortController();
    pending.current = request;
    setBusy(true);
    setBudget(inputs);
    setError("");
    try {
      const config = { signal: request.signal, timeout: 45000 };
      if (scan && file) {
        const body = new FormData();
        body.append("payslip", file);
        const { data } = await api.post<Payroll>("/company-clients/registration-payslip-preview", body, config);
        if (!request.signal.aborted) setPay(data);
      } else {
        const { data } = await api.post<Budget>("/company-clients/registration-budget", requestBody, config);
        if (!request.signal.aborted) {
          if (payrollCurrent()) setBudget(inputs, reviewSummary(data));
          else setError(expiredMessage);
        }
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
        {!matched && pay.gross && pay.net && <p>Preview only · Gross M{pay.gross} · Deductions M{pay.deductions} · Take-home M{pay.net}</p>}
      </div>}
    </>}
    <h4 className="font-semibold">Monthly affordability estimate</h4>
    {government && !matched && <p role="status">{verified
      ? "The payslip totals did not balance or could not be read. Attach a clearer copy to estimate affordability."
      : "Check the payslip against the ID and CDAS to use its income."}</p>}
    {matched && <>
      <dl className="grid gap-2 sm:grid-cols-3">
        {([["Gross pay", matched.gross], ["Payroll deductions", matched.deductions], ["Take-home pay", matched.net]] as const)
          .map(([label, amount]) => <div key={label} className="rounded-lg border p-3">
            <dt className="text-muted-foreground">{label}</dt><dd className="font-semibold tabular-nums">M{amount}</dd>
          </div>)}
      </dl>
      <p>Check these amounts against the original payslip. CDAS matched the employee’s identity. The estimate uses take-home pay.</p>
      {incomeWarning && <p role="status" className="font-medium text-amber-800 dark:text-amber-300">{incomeWarning}</p>}
      {applyGross && <Button type="button" variant="outline" onClick={() => applyGross(Number(matched.gross))}>
        Use gross pay as monthly income</Button>}
      {Number(matched.net) <= 0 && <p role="alert">No positive take-home pay available.</p>}
    </>}
    {(!government || matched) && <>
      {errors.tracked ? <p role="alert">{errors.tracked}</p> : <p>Tracked external instalments of <strong>M{commitment.toFixed(2)}</strong> are included automatically.
        Enter only additional payments below. Enter zero where none apply.</p>}
      {missingInstalments && <p role="alert">Some balances have no monthly payment. Include their instalments under additional loans.</p>}
      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
        {([["net", "Take-home pay (M)"], ["living", "Living expenses (M)"], ["dependants", "Dependants"],
          ["loanhub", "Open LoanHub loans per month (M)"], ["debt", "Additional monthly loan payments (M)"],
          ["payroll_debt", "Of all loan payments, already deducted from pay (M)"]] as const).map(([key, label]) =>
          (key === "net" && government) || (key === "loanhub" && !hasLoanHubPayments) ? null :
            <label key={key}>{label}
              <Input aria-invalid={Boolean((visited[key] || inputs[key]) && errors[key])} type="number" min="0" step={key === "dependants" ? "1" : "0.01"} value={inputs[key]}
                onBlur={() => setVisited(current => ({...current, [key]: true}))}
                onChange={event => { setBudget({ ...inputs, [key]: event.target.value }); setError(""); }} />
              {(visited[key] || inputs[key]) && errors[key] && <span role="status" className="block text-sm text-destructive">{errors[key]}</span>}
            </label>)}
      </div>
      <p className="text-xs text-muted-foreground">Include payroll loans in the loan totals. Only enter the loan portion of payroll deductions in the last field. Exclude tax, pension and insurance.</p>
      <Button type="button" variant="outline" disabled={!requestBody || checking}
        onClick={() => void preview(false)}>Estimate monthly capacity</Button>
    </>}
    <div role="status">
      {busy ? "Checking…" : error || (budget && <div className="space-y-1 rounded-lg bg-muted/50 p-3 tabular-nums">
        <p>{budget.source === "matched_payslip" ? "Matched payslip" : "Manually entered income"} · Monthly loan payments M{budget.monthly_commitments}</p>
        <p>{budget.payroll_debt != null && <>Already deducted from pay M{budget.payroll_debt} · </>}Payments outside payroll M{budget.outside_payroll}</p>
        <p>Dependant allowance and policy buffer M{budget.allowances}</p>
        <p>Disposable income M{budget.disposable} · Required minimum M{budget.minimum_remaining}</p>
        <p className="font-semibold">Estimated monthly instalment limit M{budget.estimate}</p>
        {budgetExplanation(budget) && <p className="text-muted-foreground">{budgetExplanation(budget)}</p>}
        <p>Remaining after that instalment M{budget.remaining}</p>
      </div>)}
    </div>
    <p className="text-xs text-muted-foreground">Indicative only, based on the amounts above and company policy. No CDAS affordability enquiry or loan approval. Inputs and estimates stay in this draft for review. Cancelling registration clears them.</p>
  </fieldset>;
}

export { budgetExplanation, incomeDiscrepancy };
