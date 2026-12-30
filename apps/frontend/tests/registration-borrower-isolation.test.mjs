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
    budgetReview:{summary:{estimate:"200.00"}}, setBudgetReview:value=>state.budgetReview=value,
    editingReview:false, setEditingReview:v=>state.editingReview=v,
    clientDialog: true, scopeKey:"staff-a", discardRequest:null, scanPending:false,
    submissionPending:{current:false}, documentRequest:{current:null}, contactRequest:{current:null}, useEffectEvent:fn=>fn,
    recoveryLocked:false, existingBorrowerFound:false, clientStep:0, LAST_CLIENT_STEP:5,
    validateClientStep:()=>[], optional:v=>v?.trim() || null,
    setDiscardRequest:value=>state.discardRequest=value, setScanPending:value=>state.scanPending=value,
    registrationAttempt:{current:null}, setRecovery(){}, fromPayslip:{current:{income:true, employee:true}},
    editingIdentity: {current: null}, lookupRequest: {current: null},
    invalidateCdasVerification:()=>{}, cdasVerificationSequence: {current: 7}, scanGeneration: 0, existingLoanCheckNonce: 0,
    registrationFiles: {identity: "old", payslip: "old", bank_statement: "old"},
    identityChoice: "passport", existingLoanCheck: {borrower_found: true},
    useCallback: fn => fn, toast: {warning() {}}, AbortController,
    window: {setTimeout: fn => fn(), clearTimeout() {}},
    getErrorMessage: err => err.message,
    checkCompanyClientExistingLoans: () => new Promise(resolve => {state.resolve = resolve;}),
  };
  for (const k of ["clientDialog","clientForm","identityChoice","registrationFiles","scanGeneration",
    "cdasVerification","existingLoanCheck","existingLoanCheckStatus","existingLoanCheckError",
    "existingLoanCheckNonce","clientStep","clientStepErrors","checkingDocument","checkingContacts"]) {
    state["set" + k[0].toUpperCase() + k.slice(1)] = value => {
      state[k] = typeof value === "function" ? value(state[k]) : value;
    };
  }
  const code = [
    block("const emptyClient:", "const emptyLoan:"),
    block("function changeAttachment(", "const cdasVerificationSequence"),
    block("async function moveToClientStep(", "function nextClientStep("),
    block("const clearBorrowerDraft =", "useEffect(() => {"),
    block("function updateClient<", "function updateExternalDebts"),
    "function lookup() {",
    block('const nationalId = String(clientForm.national_id', '}, [clientDialog, clientForm.national_id'),
    "}",
    "function apply(details, file) {",
    block("onApply={(details, file) => {", "}}").split("=> {")[1],
    "}",
    "({emptyClient, updateClient, selectAttachment, moveToClientStep, resetClientDialog, requestDraftExit, confirmDraftExit, applyGlobalBorrowerLookup, lookup, apply})",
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
    assert.equal(s.budgetReview,null);
    assert.equal(s.cdasVerificationSequence.current,8);
    assert.deepEqual({...s.fromPayslip.current},{income:false,employee:false});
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
  assert.equal(s.clientForm.first_name,"New");
  assert.equal(s.discardRequest.nextId,"33333333");
  s.confirmDraftExit();
  assert.deepEqual({...s.clientForm},{...s.emptyClient,national_id:"33333333"});
  assert.equal(Object.keys(s.registrationFiles).length,0);
  s.budgetReview={summary:{estimate:"200.00"}};
  s.resetClientDialog();
  assert.equal(s.budgetReview,null);
  assert.equal(s.clientForm,s.emptyClient);
});

test("late, even same-ID, responses cannot repopulate a replacement draft", async () => {
  const s = draft(old);
  s.lookup();
  const signal = s.lookupRequest.current.signal;
  s.applyGlobalBorrowerLookup({action:"link", nationalId:old.national_id});
  s.confirmDraftExit();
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

test("keep editing preserves data, confirmed cancellation clears the draft and files", () => {
  const s = draft(old);
  s.clientStep=5;
  s.editingReview=true;
  s.requestDraftExit(null);
  assert.equal(s.discardRequest.nextId,null);
  assert.equal(s.clientDialog,true);
  s.setDiscardRequest(null);
  s.confirmDraftExit();
  assert.equal(s.clientForm.temporary_password,"discard");
  assert.equal(s.registrationFiles.identity,"old");
  assert.equal(s.clientStep,5);
  s.requestDraftExit(null);
  s.confirmDraftExit();
  assert.equal(s.clientDialog,false);
  assert.equal(s.editingReview,false);
  assert.equal(s.clientStep,0);
  assert.equal(s.clientForm,s.emptyClient);
  assert.equal(Object.keys(s.registrationFiles).length,0);
  assert.equal(s.discardRequest,null);
});

test("pristine draft closes directly but pending scans and files require confirmation", () => {
  for (const field of ["empty","scan","upload","attachment","attempt"]) {
    const s=draft();
    s.resetClientDialog();
    if(field==="scan") s.scanPending=true;
    if(field==="upload") s.documentRequest.current={};
    if(field==="attachment") s.registrationFiles={payslip:"synthetic"};
    if(field==="attempt") s.registrationAttempt.current="synthetic";
    s.requestDraftExit(null);
    assert.equal(s.clientDialog,field!=="empty");
    assert.equal(Boolean(s.discardRequest),field!=="empty");
  }
});

test("in-flight save, repeated switches and stale scope cannot replace a borrower", () => {
  const s=draft(old);
  s.submissionPending.current=true;
  s.requestDraftExit(null);
  s.applyGlobalBorrowerLookup({action:"link",nationalId:"22222222"});
  assert.equal(s.discardRequest,null);
  s.submissionPending.current=false;
  s.applyGlobalBorrowerLookup({action:"link",nationalId:"22222222"});
  s.applyGlobalBorrowerLookup({action:"link",nationalId:"33333333"});
  assert.equal(s.discardRequest.nextId,"22222222");
  s.scopeKey="staff-b";
  s.confirmDraftExit();
  assert.equal(s.clientForm.first_name,"Prior");
  s.resetClientDialog();
  assert.equal(s.discardRequest,null);
  assert.equal(s.clientForm,s.emptyClient);
});

test("confirmed cancellation releases a slow file check without affecting the next attachment", async () => {
  const s = draft(old);
  const reads = [];
  s.registrationFileError = () => new Promise(resolve => reads.push(resolve));
  const first = s.selectAttachment("identity", "old-id", "ID");
  const previous = s.documentRequest.current;
  s.requestDraftExit(null);
  assert.equal(previous.signal.aborted, false);
  s.confirmDraftExit();
  // Even after the effect cleanup, the previous file read can stay unresolved.
  previous.abort();
  assert.equal(s.checkingDocument, false);
  s.setClientDialog(true);
  const second = s.selectAttachment("identity", "new-id", "ID");
  const next = s.documentRequest.current;
  assert.ok(next && next !== previous);
  reads[0](null);
  await first;
  assert.equal(s.registrationFiles.identity, undefined);
  assert.equal(s.documentRequest.current, next);
  assert.equal(s.checkingDocument, true);
  reads[1](null);
  await second;
  assert.equal(s.registrationFiles.identity, "new-id");
  assert.equal(s.checkingDocument, false);
});

test("a borrower switch releases the contact check and ignores its late result", async () => {
  const s = draft(old);
  const checks = [];
  s.checkRegistrationContacts = () => new Promise(resolve => checks.push(resolve));
  const first = s.moveToClientStep(1);
  const previous = s.contactRequest.current;
  s.requestDraftExit("22222222");
  assert.equal(previous.signal.aborted, false);
  s.confirmDraftExit();
  assert.equal(previous.signal.aborted, true);
  assert.equal(s.checkingContacts, false);
  s.updateClient("phone", "22222222");
  const second = s.moveToClientStep(1);
  const next = s.contactRequest.current;
  assert.ok(next && next !== previous);
  checks[0]([]);
  await first;
  assert.equal(s.clientStep, 0);
  assert.equal(s.contactRequest.current, next);
  assert.equal(s.checkingContacts, true);
  checks[1]([]);
  await second;
  assert.equal(s.clientStep, 1);
  assert.equal(s.checkingContacts, false);
});
