export const DEFAULT_BANK_BRANCH = "Maseru Central" as const;

export const BANKING_POLICY = {
  FNB: { code: "280061", prefixes: ["6"], length: 11 },
  PB: { code: "500100", prefixes: ["10"], length: 13 },
  STD: { code: "060667", prefixes: ["90"], length: 13 },
  NB: { code: "390161", prefixes: [], length: 11 },
} as const;

export type BankName = keyof typeof BANKING_POLICY;

export const BANK_NAMES = Object.keys(BANKING_POLICY) as BankName[];

export function isBankName(value: string | null | undefined): value is BankName {
  return Boolean(value && Object.prototype.hasOwnProperty.call(BANKING_POLICY, value));
}

export function bankDetails(bankName: string | null | undefined) {
  if (!isBankName(bankName)) return null;
  return {
    name: bankName,
    code: BANKING_POLICY[bankName].code,
    prefixes: BANKING_POLICY[bankName].prefixes as readonly string[],
    length: BANKING_POLICY[bankName].length,
    branch: DEFAULT_BANK_BRANCH,
  };
}

export function normalizeBankAccountNumber(value: string | null | undefined): string {
  return String(value ?? "").replace(/[\s/-]+/g, "");
}

export function bankAccountValidationMessage(
  bankName: string | null | undefined,
  accountNumber: string | null | undefined,
): string | null {
  const details = bankDetails(bankName);
  const normalized = normalizeBankAccountNumber(accountNumber);

  if (!details || !normalized) return null;
  if (!/^\d+$/.test(normalized)) return "Bank account number must contain digits only.";
  if (normalized.length !== details.length) return `${details.name} account number must contain exactly ${details.length} digits.`;
  const detected = normalized.startsWith("90") ? "STD" : normalized.startsWith("10") ? "PB" : normalized.startsWith("6") ? "FNB" : "NB";
  if (detected !== bankName) return `Account prefix belongs to ${detected}, not ${bankName}.`;
  if (details.prefixes.length && !details.prefixes.some((prefix) => normalized.startsWith(prefix))) {
    return `${details.name} account number must start with ${details.prefixes.join(" or ")}.`;
  }
  return null;
}

export function bankAccountPrefixHint(bankName: string | null | undefined): string {
  const details = bankDetails(bankName);
  if (!details) return "Select a bank to see the required account prefix.";
  return details.name === "NB"
    ? `Exactly ${details.length} digits; any prefix except 6, 90 or 10.`
    : `Exactly ${details.length} digits, starting with ${details.prefixes.join(" or ")}.`;
}

export function registrationBankErrors(bank?: import("@/types/origination").BankAccountInput | null) {
  if (!bank) return [];
  const errors: string[] = [];
  const number = normalizeBankAccountNumber(bank.account_number);
  const accountError = bankAccountValidationMessage(bank.bank_name, number);
  if (bank.account_holder.trim().length < 2 || !/\p{L}/u.test(bank.account_holder)) errors.push("Enter the bank account holder’s name.");
  if (!isBankName(bank.bank_name)) errors.push("Select a supported borrower bank.");
  if (!number || /^0+$/.test(number)) errors.push("Enter a valid bank account number.");
  else if (accountError) errors.push(accountError);
  if (!["savings", "current", "cheque"].includes(bank.account_type)) errors.push("Select an account type.");
  if (!["LSL", "ZAR"].includes(bank.currency)) errors.push("Select an account currency.");
  return errors;
}
