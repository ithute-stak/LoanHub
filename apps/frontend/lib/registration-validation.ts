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

export function incomeErrors(status: string, amount?: number | null, day?: number | null) {
  const errors: string[] = [];
  const required = needsRegularIncome(status);
  if (required && (amount == null || amount === 0)) {
    errors.push("Enter a positive monthly income.");
  } else if (amount != null && (!Number.isFinite(amount) || amount < 0 || amount >= 1e13 || Number(amount.toFixed(2)) !== amount)) {
    errors.push("Enter a non-negative monthly income with up to 13 whole digits and two decimal places.");
  }
  if (day == null ? required : !Number.isInteger(day) || day < 1 || day > 31) {
    errors.push("Enter an income day as a whole number from 1 to 31.");
  }
  return errors;
}
