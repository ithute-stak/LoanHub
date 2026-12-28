import test from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {stripTypeScriptTypes} from "node:module";
import {runInNewContext} from "node:vm";

const page = readFileSync(new URL("../app/(dashboard)/company/clients/page.tsx", import.meta.url), "utf8");
function block(start, end) {
  const i = page.indexOf(start);
  const j = page.indexOf(end, i + start.length);
  assert.ok(i >= 0 && j > i, start);
  return page.slice(i, j);
}

// Exercise the actual registration handlers with synchronous state setters and a
// delayed synthetic lookup. No network, real identities, uploads or submit action.
function draft(initial = {}) {
  const state = {
    clientDialog: true,
    registrationAttempt:{current:null}, setRecovery(){},
    editingIdentity: {current: null}, lookupRequest: {current: null},
    cdasVerificationSequence: {current: 7}, scanGeneration: 0, existingLoanCheckNonce: 0,
    registrationFiles: {identity: "old", payslip: "old", bank_statement: "old"},
    identityChoice: "passport", existingLoanCheck: {borrower_found: true},
    useCallback: fn => fn, toast: {warning() {}}, AbortController,
    window: {setTimeout: fn => fn(), clearTimeout() {}},
    getErrorMessage: err => err.message,
    checkCompanyClientExistingLoans: () => new Promise(resolve => {state.resolve = resolve;}),
  };
  for (const k of ["clientDialog","clientForm","identityChoice","registrationFiles","scanGeneration",
    "cdasVerification","existingLoanCheck","existingLoanCheckStatus","existingLoanCheckError",
    "existingLoanCheckNonce","clientStep","clientStepErrors"]) {
    state["set" + k[0].toUpperCase() + k.slice(1)] = value => {
      state[k] = typeof value === "function" ? value(state[k]) : value;
    };
  }
  const code = [
    block("const emptyClient:", "const emptyLoan:"),
    block("const clearBorrowerDraft =", "useEffect(() => {"),
    block("function updateClient<", "function updateExternalDebts"),
    "function lookup() {",
    block('const nationalId = String(clientForm.national_id', '}, [clientDialog, clientForm.national_id'),
    "}",
    "function apply(details, file) {",
    block("onApply={(details, file) => {", "}}").split("=> {")[1],
    "}",
    "({emptyClient, updateClient, resetClientDialog, applyGlobalBorrowerLookup, lookup, apply})",
  ].join("\n");
  Object.assign(state, runInNewContext(stripTypeScriptTypes(code), state));
  state.clientForm = {...state.emptyClient, ...initial};
  return state;
}

const old = {
  first_name:"Prior", national_id:"11111111", phone:"11111111", email:"old@example.invalid",
  district:"Old", next_of_kin:{name:"Other"}, monthly_income:700, employer_name:"Previous",
  cdas_employee_number:"example", bank_account:{bank_name:"old"}, external_debts:[{creditor:"old"}],
  temporary_password:"discard", consent_to_share_profile:true, consent_to_credit_checks:true,
};

test("changing or clearing a bound identifier resets the full draft and stale verification", () => {
  for (const [key, from, to] of [["national_id","11111111","22222222"], ["national_id","11111111",""],
    ["passport_number","PA","PB"], ["passport_number","PA",""]]) {
    const s = draft({...old,national_id:null,[key]:from});
    s.updateClient(key,to);
    assert.deepEqual({...s.clientForm}, {...s.emptyClient,[key]:to});
    assert.equal(s.existingLoanCheck,null);
    assert.equal(s.identityChoice,null);
    assert.equal(Object.keys(s.registrationFiles).length,0);
    assert.equal(s.cdasVerificationSequence.current,8);
    assert.equal(s.scanGeneration,1);
  }
});

test("first passport typing keeps Step 1, switching to an ID clears it", () => {
  const s = draft({first_name:"Demo"});
  for (const part of ["P","PA","PA1"]) s.updateClient("passport_number",part);
  assert.equal(s.clientForm.first_name,"Demo");
  s.updateClient("national_id","22222222");
  assert.deepEqual({...s.clientForm},{...s.emptyClient,national_id:"22222222"});
});

test("cancel, global selection and a replacement scan invalidate old data", () => {
  const s = draft(old);
  s.apply({national_id:"22222222", first_name:"New"},"fresh");
  assert.deepEqual({...s.clientForm},{...s.emptyClient,national_id:"22222222",first_name:"New"});
  assert.deepEqual({...s.registrationFiles},{identity:"fresh"});
  s.applyGlobalBorrowerLookup({action:"link",nationalId:"33333333"});
  assert.deepEqual({...s.clientForm},{...s.emptyClient,national_id:"33333333"});
  assert.equal(Object.keys(s.registrationFiles).length,0);
  s.resetClientDialog();
  assert.equal(s.clientForm,s.emptyClient);
});

test("late, even same-ID, responses cannot repopulate a replacement draft", async () => {
  const s = draft(old);
  s.lookup();
  const signal = s.lookupRequest.current.signal;
  s.applyGlobalBorrowerLookup({action:"link", nationalId:old.national_id});
  assert.ok(signal.aborted);
  s.resolve({national_id:old.national_id,borrower_found:true,external_debts:old.external_debts});
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(s.existingLoanCheck,null);
  assert.equal(s.clientForm.external_debts.length,0);
});

test("lookup results stay separate from editable financial fields", async () => {
  const s = draft({national_id:old.national_id,temporary_password:"discard"});
  s.lookup();
  s.resolve({national_id:old.national_id,borrower_found:true,external_debts:old.external_debts});
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(s.existingLoanCheck.borrower_found,true);
  assert.equal(s.clientForm.external_debts.length,0);
  assert.equal(s.clientForm.temporary_password,null);
});
