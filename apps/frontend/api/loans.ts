import { api } from "@/lib/api";
import { simpleInterestBrowserPreview } from "@/lib/wasm-loan-compute";
import {
  markDocumentGenerationFailed,
  markDocumentGenerationReady,
  prepareDocumentGenerationWindow,
} from "@/lib/document-generation-overlay";
import type { PaymentMethod } from "@/types/expenseManagement";
import type {
  CashPaymentResult,
  CashRepaymentPreview,
  EarlySettlement,
  EarlySettlementPaymentResult,
  Loan,
  LoanDocumentKind,
  LoanPaymentSlip,
  InterestMethod,
  LoanCalculation,
  MicroLoanCalculation,
  OverpaymentAction,
} from "@/types/loan";

/** Current delinquency is based on outstanding scheduled installments, not stale status flags. */
function normalizeLoanCurrentState(loan: Loan): Loan {
  const status = String(loan.status ?? "").toLowerCase();
  const balance = Number(loan.balance ?? 0);
  const hasOutstandingBalance = Number.isFinite(balance) && balance > 0;
  const canBeCurrentlyOverdue = hasOutstandingBalance &&
    (status === "active" || status === "defaulted");
  const localToday = [
    new Date().getFullYear(),
    String(new Date().getMonth() + 1).padStart(2, "0"),
    String(new Date().getDate()).padStart(2, "0"),
  ].join("-");

  // An older renewal cycle must not make a currently renewed loan look overdue.
  const activeInstallments = Array.isArray(loan.installments)
    ? loan.installments.filter((item) => !item.is_superseded && !item.superseded_by_cycle_id)
    : [];
  const hasSchedule = activeInstallments.length > 0;
  const overdueFromSchedule = activeInstallments.some((item) => {
    const remaining = Number(item.total_due) - Number(item.paid_amount);
    return Number.isFinite(remaining) && remaining > 0.005 &&
      item.status !== "waived" && Boolean(item.due_date) &&
      item.due_date.slice(0, 10) < localToday;
  });

  return {
    ...loan,
    is_overdue: canBeCurrentlyOverdue &&
      (hasSchedule ? overdueFromSchedule : Boolean(loan.is_overdue)),
  };
}

/** Load every tenant-authorised loan rather than silently truncating the company portfolio. */
export async function listLoans(options?: { refresh?: boolean }): Promise<Loan[]> {
  const pageSize = 500;
  const loans: Loan[] = [];
  const seen = new Set<string>();
  for (let skip = 0; ; skip += pageSize) {
    const {data} = await api.get<Loan[]>("/loans/", {
      params: {skip, limit: pageSize},
      loanHubCache: options?.refresh ? { mode: "refresh" } : undefined,
    });
    if (!Array.isArray(data) || data.length > pageSize) {
      throw new Error("Loan portfolio returned an invalid page.");
    }
    for (const loan of data) {
      if (!loan.id) throw new Error("Loan portfolio returned a loan without an identifier.");
      if (!seen.has(loan.id)) {
        seen.add(loan.id);
        loans.push(normalizeLoanCurrentState(loan));
      }
    }
    if (data.length < pageSize) return loans;
  }
}

/** Retrieve the full tenant-authorised history for one borrower, not just page one. */
export async function listBorrowerLoans(borrowerId: string): Promise<Loan[]> {
  const pageSize = 500;
  const loans: Loan[] = [];
  const seen = new Set<string>();
  for (let skip = 0; ; skip += pageSize) {
    const {data} = await api.get<Loan[]>("/loans/", {
      params: {borrower_id: borrowerId, skip, limit: pageSize},
    });
    for (const loan of data) {
      if (loan.borrower_id !== borrowerId) {
        throw new Error("Borrower loan history returned an inconsistent borrower identifier.");
      }
      if (!seen.has(loan.id)) {
        seen.add(loan.id);
        loans.push(normalizeLoanCurrentState(loan));
      }
    }
    if (data.length < pageSize) return loans;
  }
}

export async function getLoan(loanId: string): Promise<Loan> {
  return normalizeLoanCurrentState((await api.get<Loan>(`/loans/${loanId}`)).data);
}

export async function cancelApprovedUndisbursedLoan(
  loanId: string,
  payload: {
    reason: string;
    signed_termination_reference: string;
    confirm_no_disbursement: boolean;
  },
): Promise<Loan> {
  return normalizeLoanCurrentState(
    (await api.post<Loan>(`/loans/${loanId}/cancel-before-disbursement`, payload)).data,
  );
}

export async function getLoanByReference(loanReference: string): Promise<Loan> {
  return normalizeLoanCurrentState(
    (await api.get<Loan>(`/loans/by-reference/${encodeURIComponent(loanReference.trim().toUpperCase())}`)).data,
  );
}

export type InstallmentDueDateAdjustmentPayload = {
  new_due_date: string;
  agreement_note: string;
  agreement_reference?: string | null;
};

export async function adjustInstallmentDueDate(
  loanId: string,
  installmentId: string,
  payload: InstallmentDueDateAdjustmentPayload,
): Promise<Loan> {
  return normalizeLoanCurrentState(
    (
      await api.patch<Loan>(`/loans/${loanId}/installments/${installmentId}/due-date`, payload)
    ).data,
  );
}

export type LoanCalculationPayload = {
  principal: number;
  rate_percent: number;
  months: number;
  processing_fee?: number;
  interest_method: InterestMethod;
  interest_start_date?: string | null;
  due_dates: string[];
};

export async function calculateLoan(payload: LoanCalculationPayload): Promise<LoanCalculation> {
  const wasmSupported = payload.interest_method === "simple_interest" || payload.interest_method === "flat_rate";
  const wasmPreview = wasmSupported
    ? simpleInterestBrowserPreview({
        principal: payload.principal,
        ratePercent: payload.rate_percent,
        months: payload.months,
        processingFee: payload.processing_fee ?? 0,
      })
    : Promise.resolve<number | null>(null);

  const [response, previewTotal] = await Promise.all([
    api.post<LoanCalculation>("/loans/calculator", payload),
    wasmPreview,
  ]);
  const result = response.data;

  if (!wasmSupported) {
    return {
      ...result,
      browser_compute: {
        wasm_used: false,
        wasm_parity: "method_not_migrated",
        preview_total_repayable: null,
      },
    };
  }
  if (previewTotal === null) {
    return {
      ...result,
      browser_compute: {
        wasm_used: false,
        wasm_parity: "unavailable",
        preview_total_repayable: null,
      },
    };
  }

  const parityPassed = Math.abs(previewTotal - Number(result.total_repayable)) < 0.005;
  return {
    ...result,
    browser_compute: {
      wasm_used: parityPassed,
      wasm_parity: parityPassed ? "passed" : "mismatch",
      preview_total_repayable: previewTotal,
    },
  };
}

export async function calculateMicroLoan(
  payload: Omit<LoanCalculationPayload, "interest_method">,
): Promise<MicroLoanCalculation> {
  return calculateLoan({ ...payload, interest_method: "micro_loan" });
}

export type PaymentEvidencePayload = {
  payment_method: PaymentMethod;
  proof_reference?: string | null;
  proof_url?: string | null;
  proof_notes?: string | null;
  notes?: string | null;
  idempotency_key?: string;
};

export type DisbursementIntegrityPreview = {
  loan_id: string;
  loan_reference: string;
  status: string;
  applicable: boolean;
  passed: boolean;
  committee_clearance?: boolean;
  open_conditions?: string[];
  selected_structure_present?: boolean;
  selected_structure?: {
    principal?: number | null;
    term_months?: number | null;
    minimum_viable_rate_percent?: number | null;
    status?: string | null;
  };
  underwriting_revision?: number | null;
  contract_number?: string | null;
  contract_hash?: string | null;
  contract_status?: string | null;
  contract_required?: boolean;
  affordability?: {
    assessment_id: string;
    decision: string;
    maximum_affordable_installment: string;
    loan_installment: string;
  };
  liquidity?: {
    baseline_30d_minimum_cash: string;
    disbursement_amount: string;
    removed_new_loan_collection_credit: string;
    post_disbursement_30d_minimum_cash: string;
    minimum_liquidity_buffer: string;
  };
  drift: string[];
  reason?: string;
  owner_override_available?: boolean;
  owner_override_policy?: string | null;
  policy_note: string;
};

export async function getDisbursementIntegrityPreview(
  loanId: string,
): Promise<DisbursementIntegrityPreview> {
  return (await api.get<DisbursementIntegrityPreview>(`/loans/${loanId}/disbursement-integrity`)).data;
}

export async function disburseLoan(
  loanId: string,
  payload: PaymentEvidencePayload,
): Promise<CashPaymentResult> {
  return (await api.post<CashPaymentResult>(`/loans/${loanId}/disburse`, payload)).data;
}

export async function previewRepayment(payload: {
  loan_reference: string;
  amount_tendered: number;
  overpayment_action: OverpaymentAction;
  installment_number?: number;
  payment_method?: PaymentMethod;
  payment_date?: string | null;
}): Promise<CashRepaymentPreview> {
  return (await api.post<CashRepaymentPreview>("/loans/repayments/preview", payload)).data;
}

export async function collectRepayment(payload: {
  loan_reference: string;
  amount_tendered: number;
  overpayment_action: OverpaymentAction;
  installment_number?: number;
  payment_method: PaymentMethod;
  gateway_provider?: string | null;
  gateway_customer_phone?: string | null;
  proof_reference?: string | null;
  proof_url?: string | null;
  proof_notes?: string | null;
  notes?: string;
  idempotency_key?: string;
  payment_date?: string | null;
}): Promise<CashPaymentResult> {
  return (await api.post<CashPaymentResult>("/loans/repayments", payload)).data;
}

export type InstallmentPaymentPayload = {
  amount_tendered: number;
  payment_method: PaymentMethod;
  gateway_provider?: string | null;
  gateway_customer_phone?: string | null;
  proof_reference?: string | null;
  proof_url?: string | null;
  proof_notes?: string | null;
  notes?: string | null;
  idempotency_key?: string;
  payment_date?: string | null;
};

export async function payLoanInstallment(
  loanId: string,
  installmentId: string,
  payload: InstallmentPaymentPayload,
): Promise<CashPaymentResult> {
  return (
    await api.post<CashPaymentResult>(
      `/loans/${loanId}/installments/${installmentId}/payments`,
      payload,
    )
  ).data;
}

// Backward-compatible aliases for older imports. New UI uses the generic names.
export const disburseCashLoan = disburseLoan;
export const previewCashRepayment = previewRepayment;
export const collectCashRepayment = collectRepayment;



export async function listEarlySettlements(loanId: string): Promise<EarlySettlement[]> {
  return (await api.get<EarlySettlement[]>(`/loans/${loanId}/early-settlements`)).data;
}

export async function createEarlySettlementQuote(
  loanId: string,
  payload: { settlement_date: string; valid_for_days?: number },
): Promise<EarlySettlement> {
  return (
    await api.post<EarlySettlement>(`/loans/${loanId}/early-settlements/quote`, payload)
  ).data;
}

export type PendingCashReview = {
  approval_id: string;
  own_request: boolean;
  can_confirm: boolean;
  can_reject: boolean;
  amount: string;
  rebate: string;
  settlement_date: string;
  agreement: string;
  receipt_suffix: string;
};

export async function getCashReview(loanId: string) {
  return (await api.get<PendingCashReview | null>(`/loans/${loanId}/early-settlements/review`)).data;
}

export async function decideCashReview(loanId: string, requestId: string, approve: boolean, reason: string, receipt: string) {
  await api.post(`/loans/${loanId}/early-settlements/review/${requestId}`, {
    approve, reason, receipt: approve ? receipt.trim() : null,
  });
}

export async function payEarlySettlement(
  loanId: string,
  settlementId: string,
  payload: {
    payment_method: PaymentMethod;
    gateway_provider?: string | null;
    gateway_customer_phone?: string | null;
    borrower_acknowledged: boolean;
    cash_received_confirmed?: boolean;
    cash_received_amount?: string;
    cash_evidence_reference?: string;
    agreement_note: string;
    agreement_reference?: string | null;
    notes?: string | null;
    idempotency_key?: string;
  },
): Promise<EarlySettlementPaymentResult | PendingCashReview> {
  return (
    await api.post<EarlySettlementPaymentResult | PendingCashReview>(
      `/loans/${loanId}/early-settlements/${settlementId}/pay`,
      payload,
    )
  ).data;
}

export async function listLoanPaymentSlips(loanId: string): Promise<LoanPaymentSlip[]> {
  return (await api.get<LoanPaymentSlip[]>(`/loans/${loanId}/payment-slips`)).data;
}

async function openFastApiPdf(
  url: string,
  title: string,
  targetWindow?: Window | null,
  companyId?: string | null,
): Promise<void> {
  const popup = targetWindow ?? window.open("", "_blank", "width=1100,height=850");
  if (!popup) {
    throw new Error("The PDF window was blocked. Allow pop-ups for LoanHub and try again.");
  }

  prepareDocumentGenerationWindow(popup, {
    title: `Preparing ${title}`,
    description: `Please wait while LoanHub generates the latest ${title} PDF.`,
    companyId,
  });

  try {
    const response = await api.get<Blob>(url, { responseType: "blob" });
    const objectUrl = URL.createObjectURL(response.data);
    markDocumentGenerationReady(popup);
    popup.location.replace(objectUrl);
    window.setTimeout(() => URL.revokeObjectURL(objectUrl), 120_000);
  } catch (error) {
    markDocumentGenerationFailed(popup);
    throw error;
  }
}

export async function openLoanDocumentPdf(
  loanId: string,
  loanReference: string,
  kind: LoanDocumentKind,
  targetWindow?: Window | null,
  companyId?: string | null,
): Promise<void> {
  const label: Record<LoanDocumentKind, string> = {
    "loan-information": "loan information",
    "repayment-schedule": "repayment schedule",
    "payment-history": "payment history",
  };
  await openFastApiPdf(
    `/loans/${loanId}/documents/${kind}.pdf`,
    `${loanReference} ${label[kind]}`,
    targetWindow,
    companyId,
  );
}

export async function openLoanPaymentSlipPdf(
  loanId: string,
  slip: LoanPaymentSlip,
  targetWindow?: Window | null,
  companyId?: string | null,
): Promise<void> {
  // Print by payment ID, not receipt file/receipt ID. The backend renders the
  // PDF directly from the authoritative ledger and therefore does not depend
  // on an old ManagedFile that may have disappeared after deployment.
  await openFastApiPdf(
    `/loans/${loanId}/payment-slips/by-payment/${slip.payment_id}.pdf`,
    slip.receipt_number,
    targetWindow,
    companyId,
  );
}

export async function downloadBankSubmissionsZip(): Promise<Blob> {
  const response = await api.get<Blob>("/loans/bank-submissions.zip", {
    responseType: "blob",
  });
  return response.data;
}

/** Produce a branded report for the precise overdue selection (all filtered pages). */
export async function downloadOverduePortfolioPdf(loanIds: string[]): Promise<Blob> {
  if (loanIds.length === 0) throw new Error("Select overdue loans before exporting.");
  const result = await api.post<Blob>(
    "/folio-book/overdue-export.pdf",
    { loan_ids: loanIds },
    { responseType: "blob" },
  );
  return result.data;
}

export type LastLoanRepayment = {
  payment_id: string;
  loan_id: string;
  reference: string | null;
  amount: string;
  completed_at: string | null;
  payment_method: string;
  reversible: boolean;
  restriction: string | null;
};

export async function getLastLoanRepayment(loanId: string): Promise<LastLoanRepayment | null> {
  return (await api.get<LastLoanRepayment | null>(`/loans/${loanId}/repayments/last`)).data;
}

export async function reverseLastLoanRepayment(
  loanId: string,
  payload: { payment_id: string; reason: string },
): Promise<{ payment_id: string; status: string; loan_balance: string }> {
  return (await api.post<{ payment_id: string; status: string; loan_balance: string }>(
    `/loans/${loanId}/repayments/last/reverse`, payload,
  )).data;
}

/** Company/branch-scoped PDF of confirmed borrower repayments in a calendar month. */
export async function downloadMonthlyLoanPaymentsPdf(month: string): Promise<Blob> {
  if (!/^\d{4}-(0[1-9]|1[0-2])$/.test(month)) {
    throw new Error("Select a valid reporting month.");
  }
  const response = await api.get<Blob>(
    `/loans/reports/monthly-payments.pdf?month=${encodeURIComponent(month)}`,
    { responseType: "blob" },
  );
  return response.data;
}

/** Scoped, auditable loan cash movement for a week or month. */
export async function downloadLoanCashStatementPdf(period: "weekly" | "monthly", start: string): Promise<Blob> {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(start)) throw new Error("Invalid statement date.");
  return (await api.get<Blob>(
    `/loans/reports/loan-cash-statement.pdf?period=${period}&start=${encodeURIComponent(start)}`,
    {responseType: "blob"},
  )).data;
}
