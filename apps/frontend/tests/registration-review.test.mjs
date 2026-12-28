import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { stripTypeScriptTypes } from "node:module";
import { runInNewContext } from "node:vm";

const page = readFileSync(new URL("../app/(dashboard)/company/clients/page.tsx", import.meta.url), "utf8");
function review(password = "Synthetic42!", confirmation = password, linked = false) {
  const state = {
    editingReview:false, setEditingReview:v=>state.editingReview=v,
    TextEncoder, existingBorrowerFound: linked, borrowerAlreadyLinked: false,
    clientForm: { temporary_password: password, consent_to_credit_checks: true,
      consent_to_share_profile: true, first_name: "Test" },
    confirmPassword: { current: linked ? null : { value: confirmation } },
    registrationFiles: {}, clientStep: 5, LAST_CLIENT_STEP: 5,
    recoveryLocked:false, submissionPending: {current:false}, contactRequest: {current:null}, documentRequest: {current:null},
    setClientStepErrors() {}, setClientStep: n => state.clientStep = n,
    setClientForm: fn => state.clientForm = fn(state.clientForm),
  };
  const source = page.slice(page.indexOf("function validateClientStep("), page.indexOf("function nextClientStep()"));
  return Object.assign(state, runInNewContext(stripTypeScriptTypes(source)
    + "\n({validateClientStep, moveToClientStep})", state));
}

test("Step 6 checks both consents for new registrations and links", () => {
  for (const linked of [false, true]) {
    for (const field of ["consent_to_share_profile", "consent_to_credit_checks"]) {
      const state = linked ? review(null, null, true) : review();
      assert.equal(state.validateClientStep(5).length, 0);
      state.clientForm[field] = false;
      assert.equal(state.validateClientStep(5).length, 1);
    }
  }
});

test("new passwords must match and fit bcrypt without truncation", () => {
  for (const value of ["short", "NoNumberHere", "1234567890", "lowercase1", "UPPERCASE2", " OuterSpace1", "Aa1"+"é".repeat(35)]) {
    assert.ok(review(value).validateClientStep(5).length);
  }
  assert.equal(review("Aa1"+"x".repeat(69)).validateClientStep(5).length, 0);
  assert.ok(review("Synthetic42!", "Synthetic43!").validateClientStep(5).length);
});

test("editing an earlier step requires fresh consent and a new password", async () => {
  for (const target of [0,1,2,3,4]) {
    const state = review();
    await state.moveToClientStep(target);
    assert.equal(state.clientStep, target);
    assert.equal(state.editingReview,true);
    assert.equal(state.clientForm.first_name, "Test");
    assert.equal(state.clientForm.temporary_password, "");
    assert.equal(state.clientForm.consent_to_credit_checks, false);
    assert.equal(state.clientForm.consent_to_share_profile, false);
  }
});

test("review covers identity and debts, without rendering credentials as text", () => {
  const cards = page.split('title="Review borrower information"')[1].split('title="Supporting documents"')[0];
  for (const field of ["Gender", "Marital status", "Nationality", "LoanHub balance", "Consent", "Login"]) {
    assert.ok(cards.includes('label="' + field + '"'));
  }
  assert.ok(cards.includes("clientForm.external_debts.map"));
  assert.ok(!cards.includes("temporary_password"));
  assert.ok(!page.slice(page.indexOf("await openCompanyClientAccount({"), page.indexOf("}, registrationFiles, identityType)")).includes("confirmPassword"));
});

test("pending file validation blocks navigation until the check completes", async () => {
  const state = review();
  state.documentRequest.current = new AbortController();
  await state.moveToClientStep(1);
  assert.equal(state.clientStep, 5);
  state.documentRequest.current = null;
  await state.moveToClientStep(1);
  assert.equal(state.clientStep, 1);
  assert.equal(state.clientForm.consent_to_share_profile, false);
});
