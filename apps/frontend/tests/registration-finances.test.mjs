import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { stripTypeScriptTypes } from "node:module";
import { runInNewContext } from "node:vm";
import { monthlyInstalmentCents, registrationDebtErrors } from "../lib/registration-validation.ts";
import { registrationBankErrors, normalizeBankAccountNumber } from "../lib/banking.ts";

const bank = { account_holder:"Test Borrower", account_type:"savings", currency:"LSL",
  bank_name:"FNB", account_number:"6123 4567 890" };
const debt = { creditor:"Test Lender", account_reference:"abc1", started_on:"2023-01-01",
  current_balance:600, original_amount:1000, installment_amount:100, installments_paid:4,
  remaining_installments:6, total_installments:10, status:"active" };

test("cash-only, all bank formats, and leading zeroes", () => {
  assert.deepEqual(registrationBankErrors(null), []);
  for (const [bank_name,account_number] of Object.entries({
    FNB:"6123 4567 890", NB:"01234567890", STD:"9012345678901", PB:"1012345678901",
  })) assert.deepEqual(registrationBankErrors({...bank, bank_name, account_number}), []);
  assert.equal(normalizeBankAccountNumber("012-3456/7890"), "01234567890");
});

test("invalid pasted characters are preserved and rejected", () => {
  assert.equal(normalizeBankAccountNumber("612a 34567890"), "612a34567890");
  for (const fields of [{account_number:"612a34567890"}, {account_number:null}, {bank_name:"NB"},
    {account_holder:"  "}, {account_holder:"123"}, {bank_name:"NB",account_number:"00000000000"},
    {account_type:"other"}, {currency:"USD"}]) {
    assert.ok(registrationBankErrors({...bank, ...fields}).length);
  }
});

test("incomplete amounts, dates, closed balances and inconsistent instalments", () => {
  assert.deepEqual(registrationDebtErrors([debt]), []);
  assert.deepEqual(registrationDebtErrors([{...debt, status:"settled", current_balance:0, remaining_installments:0}]), []);
  for (const fields of [{creditor:"  "},{started_on:null},{started_on:"2999-01-01"},{next_due_date:"2022-12-31"},
    {original_amount:0},{original_amount:0.001},{current_balance:NaN},{current_balance:-10},{installment_amount:0},
    {remaining_installments:0},{remaining_installments:5},{remaining_installments:7},{installments_paid:2.5},
    {status:"settled"},{status:"settled",current_balance:0}]) {
    assert.ok(registrationDebtErrors([{...debt, ...fields}]).length);
  }
});

test("only duplicate references at the same lender are blocked", () => {
  assert.ok(registrationDebtErrors([debt,{...debt,creditor:" TEST   LENDER ",account_reference:" ABC1 "}]).length);
  assert.deepEqual(registrationDebtErrors([debt,{...debt,creditor:"Other lender"}]),[]);
  assert.deepEqual(registrationDebtErrors([debt,{...debt,account_reference:null}]),[]);
});

test("review totals use cents and exclude closed loans", () => {
  const src = readFileSync(new URL("../components/clients/external-debt-registration-fields.tsx", import.meta.url),"utf8");
  const code = src.slice(src.indexOf("const ACTIVE_STATUSES"),src.indexOf("function setDebtField"));
  const [balance, commitment] = runInNewContext(stripTypeScriptTypes(code.replaceAll("export function","function")) + "\n[activeExternalDebtBalance, monthlyExternalDebtCommitment]", { monthlyInstalmentCents });
  const quarterly = {...debt, installment_frequency:"quarterly"};
  assert.equal(commitment([quarterly,quarterly]),66.66);
  assert.equal(monthlyInstalmentCents(5000,"quarterly"),166666);
  assert.equal(monthlyInstalmentCents(5000,"fortnightly"),1083334);
  assert.equal(balance([{...debt,current_balance:0.1},{...debt,current_balance:0.2},
    {...debt,status:"settled"},{...debt,status:"written_off"}]),0.3);
});
