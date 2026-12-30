export function hasLetters(text?: string | null) {
  return /\p{L}/u.test(text ?? "");
}

export function registrationPhoneKey(raw: string) {
  const phone = raw.trim().replace(/[ ()-]/g, "");
  if (!/^\+?[0-9]{8,15}$/.test(phone)) return null;
  const key = phone.replace(/^\+/, "").replace(/^266(?=\d{8}$)/, "");
  return /^0+$/.test(key) ? null : key;
}

export function validDocumentNumber(number: string, kind: "passport" | "national_id") {
  return number.length >= (kind === "passport" ? 5 : 8) && number.length <= 100
    && /^[a-zA-Z0-9]+$/.test(number) && !/^0+$/.test(number);
}

export function pastBirthDate(value: string, now = new Date()) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value) || value.startsWith("0000")) return false;
  const date = new Date(value);
  const today = new Intl.DateTimeFormat("sv-SE", { timeZone: "Africa/Maseru" }).format(now);
  return Number.isFinite(date.valueOf()) && date.toISOString().slice(0, 10) === value && value < today;
}

export function validRegistrationEmail(raw?: string | null) {
  const email = raw?.trim();
  return !email || (!email.includes("..") && /^[^\s@.][^\s@]*@(?:[\p{L}\d](?:[\p{L}\d-]*[\p{L}\d])?\.)+[\p{L}]{2,}$/u.test(email)
    && !email.includes(".@"));
}

export function needsRegularIncome(status: string) {
  return ["employed", "self_employed", "pensioner"].includes(status);
}

export function incomeIssues(status: string, amount?: number | null, day?: number | null) {
  const errors: { target: "income_day" | "monthly_income"; message: string }[] = [];
  const required = needsRegularIncome(status);
  if (required && (amount == null || amount === 0)) {
    errors.push({ target: "monthly_income", message: "Enter a positive monthly income." });
  } else if (amount != null && (!Number.isFinite(amount) || amount < 0 || amount >= 1e13 || Number(amount.toFixed(2)) !== amount)) {
    errors.push({ target: "monthly_income", message: "Enter a non-negative monthly income with up to 13 whole digits and two decimal places." });
  }
  if (day == null ? required : !Number.isInteger(day) || day < 1 || day > 31) {
    errors.push({ target: "income_day", message: "Enter an income day as a whole number from 1 to 31." });
  }
  return errors;
}

export function incomeErrors(status: string, amount?: number | null, day?: number | null) {
  return incomeIssues(status, amount, day).map(issue => issue.message);
}

type RegistrationDebt = import("@/types/companyClient").CompanyClientExternalDebtInput;

function validAmount(value: number) {
  return Number.isFinite(value) && value >= 0 && value < 1e13 && Number(value.toFixed(2)) === value;
}

// Invalid amounts must not disappear into the tracker's zero fallback during preview.
export function registrationTrackerError(debts: RegistrationDebt[]) {
  for (const [index, debt] of debts.entries()) {
    if (debt.status === "settled" || debt.status === "written_off") continue;
    const field = !validAmount(debt.current_balance) ? "balance"
      : !validAmount(debt.installment_amount) ? "instalment" : null;
    if (field) return `Existing loan ${index + 1} — Enter a non-negative ${field} with up to 13 whole digits and two decimal places.`;
    // Open rows with no balance are excluded from the monthly total. Require
    // a balance before estimating, just as the registration step does.
    if (debt.current_balance === 0) return `Existing loan ${index + 1} — Enter a positive balance for an open loan.`;
  }
}

// Match normalized_monthly_debt_installment: six-decimal factors, then
// round each obligation to the nearest cent (ties to even) before summing.
const monthlyMillionths = {
  weekly: 4333333, fortnightly: 2166667, monthly: 1000000, quarterly: 333333, custom: 1000000,
};

export function monthlyInstalmentCents(amount: number, frequency: RegistrationDebt["installment_frequency"] = "monthly") {
  if (!validAmount(amount)) return 0;
  const scale = BigInt(1000000);
  const product = BigInt(Math.round(amount * 100)) * BigInt(monthlyMillionths[frequency]);
  const cents = Number(product / scale);
  const remainder = Number(product % scale);
  return cents + Number(remainder > 500000 || (remainder === 500000 && cents % 2 === 1));
}

export function registrationDebtErrors(debts: RegistrationDebt[], today = new Date().toISOString().slice(0, 10)) {
  const errors: string[] = [];
  const references = new Set<string>();
  let totalCents = 0;
  if (debts.length > 50) errors.push("Enter no more than 50 existing loans.");
  debts.forEach((debt, index) => {
    const report = (message: string) => errors.push(`Existing loan ${index + 1} — ${message}`);
    const lender = debt.creditor.trim().toLowerCase().replace(/\s+/g, " ");
    const ref = debt.account_reference?.trim().toLowerCase();
    if (lender.length < 2) report("Enter the lender or creditor.");
    if (ref) {
      const key = JSON.stringify([lender, ref]);
      if (references.has(key)) report("This lender and account reference appear twice.");
      references.add(key);
    }
    if (!debt.started_on || debt.started_on > today) report("Enter a start date on or before today.");
    if (debt.next_due_date && debt.started_on && debt.next_due_date < debt.started_on) report("The next due date cannot precede the start.");
    if (![debt.original_amount, debt.current_balance, debt.installment_amount].every(validAmount)) {
      report("Use non-negative amounts with up to 13 whole digits and two decimal places.");
    }
    if (monthlyInstalmentCents(debt.installment_amount, debt.installment_frequency) >= 1e15) report("The monthly instalment exceeds the supported amount.");
    if (debt.original_amount <= 0) report("Enter a positive original loan amount.");
    const total = debt.total_installments;
    const paid = debt.installments_paid ?? 0;
    const remaining = debt.remaining_installments ?? (total == null ? null : total - paid);
    if (total === 0 || [paid, remaining, total].some(n => n != null && (!Number.isInteger(n) || n < 0 || n > 5000))) {
      report("Use whole instalment counts from 0 to 5,000. Leave an unknown total blank.");
    }
    if (total != null && (paid > total || paid + (remaining ?? 0) > total)) report("Instalment counts exceed the total.");
    if (debt.status === "settled") {
      if (debt.current_balance || remaining || debt.next_due_date) report("Clear the balance, remaining instalments and next due date for a settled loan.");
    } else if (debt.status !== "written_off") {
      totalCents += Math.round(debt.current_balance * 100);
      if (debt.current_balance <= 0 || debt.installment_amount <= 0 || !remaining) report("Enter a positive balance, instalment amount and remaining count for an open loan.");
      if (total != null && paid + (remaining ?? 0) < total) report("Paid and remaining instalments must add up to the total.");
    }
  });
  if (totalCents >= 1e15) errors.push("Combined outstanding balance exceeds the supported amount.");
  return errors;
}
