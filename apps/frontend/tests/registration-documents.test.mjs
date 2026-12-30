import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { stripTypeScriptTypes } from "node:module";
import { runInNewContext } from "node:vm";
import * as validation from "../lib/registration-validation.ts";
import { registrationFileError } from "../lib/registration-documents.ts";

const pdf = () => new File(["%PDF-1.7\n%%EOF"], "sample.pdf", {type:"application/pdf"});
const jpg = () => new File([Uint8Array.of(255,216,255,224,255,217)], "example.JPEG", {type:"image/jpeg"});
const png = () => new File([Uint8Array.of(137,80,78,71,13,10,26,10,73,69,78,68,174,66,96,130)], "test.png");

test("supported headers and trailers, including a generic MIME type", async () => {
  for (const file of [pdf(),jpg(),png(),new File([pdf()],"test.pdf",{type:"application/octet-stream"})]) {
    assert.equal(await registrationFileError(file),null);
  }
});

test("empty, unreadable, mismatched, truncated and oversized files", async () => {
  const bad = [new File([],"x.jpg"), new File([pdf()],"x.png"), new File([pdf()],"x.pdf",{type:"image/png"}),
    new File(["%PDF-1.4"],"x.pdf"), new File([jpg().slice(0,4)],"x.jpg"), new File([png().slice(0,8)],"x.png"),
    new File([pdf()],"x.htm"), {size:25*1024*1024+1}, {size:32,name:"error.pdf",slice(){throw Error("read");}}];
  for (const file of bad) assert.ok(await registrationFileError(file));
});

test("file checks only request the header and last kilobyte", async () => {
  const ranges = [];
  const file = {size:25*1024*1024,name:"x.pdf",slice(...args){ranges.push(args);return pdf().slice(...args);}};
  assert.equal(await registrationFileError(file),null);
  assert.deepEqual(ranges,[[0,8],[-1024]]);
});

const page = readFileSync(new URL("../app/(dashboard)/company/clients/page.tsx",import.meta.url),"utf8");
function review() {
  const state = {
    AbortController, registrationFileError, registrationFiles:{identity:pdf()},
    documentRequest:{current:null}, submissionPending:{current:false}, toast:{error:v=>state.error=v},
    clientForm:{first_name:"Example",consent_to_share_profile:true,consent_to_credit_checks:true},
    setCheckingDocument:v=>state.checking=v, setClientStepErrors(){},
    setClientForm:fn=>state.clientForm=fn(state.clientForm),
    invalidateCdasVerification:()=>{},
    setRegistrationFiles:fn=>state.registrationFiles=fn(state.registrationFiles),
  };
  const block=page.slice(page.indexOf("function changeAttachment("),page.indexOf("const cdasVerificationSequence"));
  return Object.assign(state,runInNewContext(stripTypeScriptTypes(block)+"\n({changeAttachment,selectAttachment})", state));
}

test("bad replacement preserves scanned identity and consent",async()=>{
  const w=review(), original=w.registrationFiles.identity;
  await w.selectAttachment("identity",new File(["bad"],"bad.pdf"),"ID");
  assert.equal(w.registrationFiles.identity,original);
  assert.match(w.error,/previous attachment/);
  assert.equal(w.clientForm.consent_to_share_profile,true);
  assert.equal(w.checking,false);
});

test("replace and remove require new consent and retain the entered profile",async()=>{
  const w=review(), replacement=jpg();
  await w.selectAttachment("identity",replacement,"ID");
  assert.equal(w.registrationFiles.identity,replacement);
  assert.equal(w.clientForm.consent_to_share_profile,false);
  assert.equal(w.clientForm.consent_to_credit_checks,false);
  w.changeAttachment("identity");
  assert.equal(w.registrationFiles.identity,undefined);
  assert.equal(w.clientForm.first_name,"Example");
});

test("cancelled read cannot attach a file to another draft",async()=>{
  const w=review();
  let finish;
  w.registrationFileError=()=>new Promise(resolve=>finish=resolve);
  const pending=w.selectAttachment("payslip",pdf(),"Payslip");
  w.documentRequest.current.abort();
  w.registrationFiles={};
  finish(null);
  await pending;
  assert.equal(w.registrationFiles.payslip,undefined);
  assert.equal(w.checking,false);
});

function payrollDraft() {
  const state = {
    AbortController, registrationFileError, registrationFiles:{payslip:pdf()},
    documentRequest:{current:null}, submissionPending:{current:false},
    toast:{error:v=>state.error=v, info:v=>state.info=v},
    fromPayslip:{current:{income:false,employee:false}}, revision:0, invalidations:0,
    clientForm:{branch_id:"branch-a",employment_type:"government",consent_to_share_profile:true,consent_to_credit_checks:true},
    setCheckingDocument:v=>state.checking=v, setClientStepErrors(){}, setIdentityChoice(){},
    setClientForm:fn=>state.clientForm=fn(state.clientForm),
    setRegistrationFiles:fn=>state.registrationFiles=typeof fn==="function"?fn(state.registrationFiles):fn,
    setPayRevision:fn=>state.revision=fn(state.revision),
    verifyPayroll:n=>state.verified=n,
    invalidateCdasVerification(){state.invalidations++;state.verified=null;},
  };
  const handlers=page.slice(page.indexOf("function applyPayslipIncome("),page.indexOf("const cdasVerificationSequence"));
  const update=page.slice(page.indexOf("function updateClient<"),page.indexOf("function updateExternalDebts"));
  const selection=page.split("onChange={(selection) => {")[1].split("\n                            }}")[0];
  const code=handlers+update+"\nfunction editEmployer(selection){"+selection+"}\n"+
    "({applyPayslipIncome, applyPayslipEmployee, editMonthlyIncome, editEmployer, updateClient, selectAttachment, changeAttachment})";
  Object.assign(state,runInNewContext(stripTypeScriptTypes(code),state));
  state.applyPayslipIncome(6000);
  state.applyPayslipEmployee("0000123");
  return state;
}

for (const action of ["remove","replace","branch","sector"]) {
  test(action+" clears copied payroll values and invalidates old verification",async()=>{
    const w=payrollDraft();
    assert.equal(w.verified,"0000123");
    assert.equal(w.clientForm.monthly_income,6000);
    if(action==="remove") w.changeAttachment("payslip");
    if(action==="replace") await w.selectAttachment("payslip",jpg(),"Payslip");
    if(action==="branch") w.updateClient("branch_id","branch-b");
    if(action==="sector") w.editEmployer({employment_type:"private",cdas_employee_number:null});
    assert.equal(w.clientForm.monthly_income,null);
    assert.equal(w.clientForm.cdas_employee_number,null);
    assert.equal(w.verified,null);
    assert.equal(w.revision,1);
    assert.equal(w.clientForm.consent_to_credit_checks,false);
    assert.equal(w.clientForm.consent_to_share_profile,false);
    assert.ok(w.info);
  });
}

test("manual payroll corrections survive replacement and need fresh verification",async()=>{
  const w=payrollDraft();
  w.editMonthlyIncome(6200);
  w.editEmployer({cdas_employee_number:"0000987"});
  await w.selectAttachment("payslip",jpg(),"Payslip");
  assert.equal(w.clientForm.monthly_income,6200);
  assert.equal(w.clientForm.cdas_employee_number,"0000987");
  assert.equal(w.invalidations,2);
  assert.equal(w.info,undefined);
});

test("existing borrower employee correction survives a payslip change but requires fresh CDAS proof",async()=>{
  const edit=page.split("value={governmentEmployeeNumber} onChange={event => {")[1].split("}} />")[0];
  for (const action of ["remove","replace"]) {
    const w=payrollDraft();
    w.fromPayslip.current.income=false;
    runInNewContext(stripTypeScriptTypes(edit),{...w,event:{target:{value:"0000987"}}});
    assert.equal(w.verified,null);
    assert.equal(w.clientForm.cdas_employee_number,"0000987");
    w.verifyPayroll("0000987");
    if (action==="replace") await w.selectAttachment("payslip",jpg(),"Payslip");
    else w.changeAttachment("payslip");
    assert.equal(w.clientForm.cdas_employee_number,"0000987");
    assert.equal(w.verified,null);
    assert.equal(w.clientForm.consent_to_credit_checks,false);
    assert.equal(w.clientForm.consent_to_share_profile,false);
  }
});

test("manual income and copied employee number have independent sources",()=>{
  const w=payrollDraft();
  w.editMonthlyIncome(6000);
  w.changeAttachment("payslip");
  assert.equal(w.clientForm.monthly_income,6000);
  assert.equal(w.clientForm.cdas_employee_number,null);
});

test("invalid replacement and unrelated document edits retain payroll values",async()=>{
  const w=payrollDraft(),original=w.registrationFiles.payslip;
  await w.selectAttachment("payslip",new File(["bad"],"bad.pdf"),"Payslip");
  assert.equal(w.registrationFiles.payslip,original);
  assert.equal(w.clientForm.consent_to_credit_checks,true);
  w.changeAttachment("bank_statement",pdf());
  assert.equal(w.clientForm.monthly_income,6000);
  assert.equal(w.clientForm.cdas_employee_number,"0000123");
  assert.equal(w.verified,"0000123");
  assert.equal(w.revision,0);
});

const incomeSource=readFileSync(new URL("../components/clients/registration-income.tsx",import.meta.url),"utf8");
const requestBudget=runInNewContext(stripTypeScriptTypes(incomeSource.slice(
  incomeSource.indexOf("function budgetRequest("),incomeSource.indexOf("export function RegistrationIncome(")))+"\nbudgetRequest");
const amounts={living:"1500",debt:"200",dependants:"0",loanhub:"400",payroll_debt:"100",net:"9900"};
const matched={gross:"5000",deductions:"1000",net:"4000",receipt:"proof",signature:"signed"};

test("government estimates require matched income and ignore a manual override",()=>{
  assert.equal(requestBudget(amounts,true,null,600,true,false),null);
  const request=requestBudget(amounts,true,matched,600,true,false);
  assert.equal(request.payroll,matched);
  assert.equal(request.net,undefined);
  assert.equal(request.tracked,"600.00");
  assert.equal(request.loanhub,"400");
  assert.equal(request.debt,"200");
  assert.equal(request.payroll_debt,"100");
});

test("a known loan without a monthly payment cannot silently become zero",()=>{
  assert.equal(requestBudget({...amounts,loanhub:"0"},true,matched,600,true,false),null);
  assert.equal(requestBudget({...amounts,debt:"0"},false,null,600,false,true),null);
  assert.equal(requestBudget({...amounts,payroll_debt:""},true,matched,600,false,false),null);
});

test("manual estimates stay separate from matched income and omit stale LoanHub payments",()=>{
  const request=requestBudget({...amounts,debt:"0",payroll_debt:"0"},false,matched,0,false,false);
  assert.equal(request.net,"9900");
  assert.equal(request.payroll,undefined);
  assert.equal(request.loanhub,"0");
});

test("review keeps only calculated amounts and source, including a zero limit",()=>{
  const sanitize=runInNewContext(stripTypeScriptTypes(incomeSource.slice(
    incomeSource.indexOf("function reviewSummary("),incomeSource.indexOf("export function RegistrationIncome(")))+"\nreviewSummary");
  const summary={source:"matched_payslip",estimate:"0.00",disposable:"100.00",monthly_commitments:"600.00",
    payroll_debt:"400.00",limiting_factors:["minimum_remaining"],outside_payroll:"200.00",allowances:"300.00",minimum_remaining:"900.00",remaining:"100.00"};
  assert.deepEqual({...sanitize({...summary,receipt:"private",signature:"private",employee:"private",net:"private"})},summary);
});

test("Step 6 keeps the estimate across navigation but rejects stale and late results",()=>{
  const code=page.slice(page.indexOf("const budgetContext ="),page.indexOf("const incomeKey ="));
  let memo,prev;
  const render=runInNewContext("(state)=>{with(state){"+stripTypeScriptTypes(code)+";return {budgetContext,reviewedBudget,activeBudget}}}");
  const state={scopeKey:"staff",scanGeneration:1,payRevision:1,debtRevision:1,clientForm:{branch_id:"A",monthly_income:6000,
    employment_status:"employed",employment_type:"government"},existingBorrowerFound:false,externalDebtMonthlyCommitment:400,
    externalDebtBalanceTotal:4000,loanHubOutstandingTotal:0,hasLoanHubPayments:false,missingInstalments:false,payslipRequired:true,
    cdasVerificationBlocked:false,cdasVerification:{expiresAt:123,proof:"synthetic-proof-a",income:{signature:"synthetic-income-a"}},existingLoanCheck:{checked_at:"now"},budgetReview:null,
    useMemo:(fn,deps)=>{if(!prev || deps.some((v,i)=>v!==prev[i])) memo=fn();prev=deps;return memo;}};
  for(const changed of [{scopeKey:"other"},{scanGeneration:2},{payRevision:2},{debtRevision:2},
    {clientForm:{...state.clientForm,monthly_income:4200}},{clientForm:{...state.clientForm,branch_id:"B"}},
    {externalDebtMonthlyCommitment:800},{loanHubOutstandingTotal:200},{cdasVerificationBlocked:true},
    // A new match within the same second can have the same expiry. Replaced
    // evidence, changed totals or a missing signed income must discard the old estimate.
    {cdasVerification:{...state.cdasVerification,proof:"synthetic-proof-b"}},
    {cdasVerification:{...state.cdasVerification,income:{signature:"synthetic-income-b"}}},
    {cdasVerification:{...state.cdasVerification,income:null}},
    {cdasVerification:{}},{existingLoanCheck:{checked_at:"later"}}]){
    const context=render(state).budgetContext;
    const inputs={net:"",living:"800.50",debt:"0",dependants:"2",loanhub:"",payroll_debt:"0"};
    state.budgetReview={context,inputs,summary:{estimate:"500.00"}};
    assert.equal(render({...state,clientStep:2}).activeBudget.inputs,inputs);
    assert.equal(render({...state,clientStep:5}).reviewedBudget.estimate,"500.00");
    assert.equal(render({...state,...changed}).reviewedBudget,undefined);
    assert.equal(render({...state,...changed}).activeBudget,undefined);
    assert.equal(render(state).activeBudget,undefined);
    assert.equal(render(state).reviewedBudget,undefined);
  }
});

test("show all binding policy limits and distinguish zero capacity from a positive cap",()=>{
  const explain=runInNewContext(stripTypeScriptTypes(incomeSource.slice(
    incomeSource.indexOf("function budgetExplanation("),incomeSource.indexOf("export function RegistrationIncome(")))+"\nbudgetExplanation");
  const budget={estimate:"500.00",limiting_factors:["debt_ratio","minimum_remaining"]};
  assert.match(explain(budget),/already deducted.*required minimum/);
  assert.match(explain({...budget,estimate:"0.00"}),/no room.*No extra payment/);
  assert.match(explain({estimate:"0.00",limiting_factors:["minimum_income"]}),/below/);
  assert.equal(explain({estimate:"100.00"}),"");
  assert.equal(explain({estimate:"0",limiting_factors:["unexpected"]}),"");
});

test("compare declared gross at cent precision without changing the payslip or the estimate",()=>{
  const compare=runInNewContext(stripTypeScriptTypes(incomeSource.slice(
    incomeSource.indexOf("function incomeDiscrepancy("),incomeSource.indexOf("export function RegistrationIncome(")))+"\nincomeDiscrepancy");
  const slip=Object.freeze({...matched,gross:"5000.01",net:"4000.01"});
  assert.match(compare(4000.01,slip),/matches take-home pay.*M5000\.01/);
  assert.match(compare(5000,slip),/M0\.01 below/);
  assert.match(compare(5000.02,slip),/M0\.01 above/);
  for(const amount of [5000.01,null,undefined,NaN,0,-1,5000.001]) assert.equal(compare(amount,slip),null);
  assert.equal(compare(5000,{...slip,gross:"unknown"}),null);
  assert.equal(compare(5000,undefined),null);
});

test("only new borrowers with a current government match see the warning in entry and review",()=>{
  const code=page.slice(page.indexOf("const matchedIncome ="),page.indexOf("const budgetContext ="));
  const check=runInNewContext("(state)=>{with(state){"+stripTypeScriptTypes(code)+";return incomeWarning}}");
  const state={cdasVerificationBlocked:false,payslipRequired:true,existingBorrowerFound:false,
    cdasVerification:{income:matched},clientForm:{monthly_income:4000},incomeDiscrepancy:(amount,slip)=>slip && amount!==Number(slip.gross) ? "check" : null};
  assert.equal(check(state),"check");
  for(const changed of [{cdasVerificationBlocked:true},{payslipRequired:false},{existingBorrowerFound:true},
    {cdasVerification:{}},{clientForm:{monthly_income:5000}}]) assert.equal(check({...state,...changed}),null);
  assert.match(page,/incomeWarning=\{incomeWarning\}/);
  assert.match(page,/!hideReviewValues && incomeWarning && <p/);
});

test("editing a restored budget removes the prior estimate and recalculates with the edited amounts",()=>{
  const inputs={net:"",living:"550.00",debt:"100",dependants:"1",loanhub:"",payroll_debt:"0"};
  const state={budgetContext:{},setBudgetReview:value=>state.draft=value};
  const setter=page.match(/setBudget=\{(.*)\}/)[1];
  const setBudget=runInNewContext(setter,state);
  setBudget(inputs,{estimate:"500.00"});
  assert.equal(state.draft.summary.estimate,"500.00");
  const edit=incomeSource.match(/onChange=\{event => \{ (setBudget\(\{ .*?;).*?\}\}/)[1];
  runInNewContext(edit,{inputs:state.draft.inputs,key:"living",event:{target:{value:"625.50"}},setBudget});
  assert.equal(state.draft.context,state.budgetContext);
  assert.equal(state.draft.summary,undefined);
  assert.deepEqual({...state.draft.inputs},{...inputs,living:"625.50"});
  const request=requestBudget(state.draft.inputs,true,matched,400,false,false);
  assert.equal(request.living,"625.50");
  assert.equal(request.payroll,matched);
  assert.equal("payroll" in state.draft.inputs,false);
});

const validateBudget=runInNewContext(stripTypeScriptTypes(incomeSource.slice(
  incomeSource.indexOf("function budgetErrors("),incomeSource.indexOf("function reviewSummary(")))+"\nbudgetErrors");

test("invalid amounts and dependant counts identify the field before sending an estimate",()=>{
  for (const [key,value] of [["living","-1"],["debt","0.001"],["dependants","1.5"],["dependants","1000"],
    ["dependants","-1"],["loanhub","0"],["payroll_debt","1e2"],["living","1000000000000"],["net","0"],["net",""]]) {
    const args=[{...amounts,[key]:value},false,null,600,true,false];
    assert.ok(validateBudget(...args)[key],key);
    assert.equal(requestBudget(...args),null);
  }
  assert.ok(requestBudget({...amounts,dependants:"999",living:"999999999999.99"},false,null,600,true,false));
  assert.equal(requestBudget(amounts,true,{...matched,net:"0"},600,true,false),null);
  assert.equal(requestBudget(amounts,true,matched,NaN,true,false),null);
});

test("simulated payroll compares payments in cents and distinguishes the two limits",()=>{
  const tiny={...amounts,net:"-20",debt:"0.10",loanhub:"-1",payroll_debt:"0.30"};
  const slip={...matched,gross:"4000.30",deductions:"0.30"};
  assert.ok(requestBudget(tiny,true,slip,0.20,false,false));
  const excess={...tiny,payroll_debt:"0.31"};
  assert.match(validateBudget(excess,true,slip,0.21,false,false).payroll_debt,/payslip deductions/);
  assert.match(validateBudget(excess,true,matched,0.20,false,false).payroll_debt,/listed monthly/);
  assert.equal(requestBudget(excess,true,matched,0.20,false,false),null);
  assert.ok(requestBudget({...excess,net:"4000"},false,slip,0.21,false,false));
});

test("a malformed tracked instalment cannot silently count as zero in an estimate", () => {
  const tracker = readFileSync(new URL("../components/clients/external-debt-registration-fields.tsx",import.meta.url),"utf8");
  const code = tracker.slice(tracker.indexOf("const ACTIVE_STATUSES"),tracker.indexOf("function setDebtField"));
  const total = runInNewContext(stripTypeScriptTypes(code.replaceAll("export function","function")) +
    "\nmonthlyExternalDebtCommitment",validation);
  const row = {status:"active",current_balance:300,installment_amount:120.01};
  const inputs = {...amounts,debt:"0",payroll_debt:"0"};
  for (const invalid of [{installment_amount:120.001},{installment_amount:1e13},{current_balance:-1}]) {
    const debts = [row,{...row,...invalid}];
    const issue = validation.registrationTrackerError(debts);
    assert.match(issue,/Existing loan 2/);
    for (const government of [true,false]) {
      const args = [inputs,government,government ? matched : null,total(debts),false,false];
      const errors = validateBudget(...args,issue);
      assert.equal(errors.tracked,issue);
      assert.equal(requestBudget(...args,errors),null);
    }
  }
  const valid = [row,{...row,status:"settled",current_balance:0},{...row,installment_amount:0.02}];
  assert.equal(validation.registrationTrackerError(valid),undefined);
  assert.equal(requestBudget(inputs,false,null,total(valid),false,false).tracked,"120.03");
  assert.match(page,/trackerError=\{existingBorrowerFound \? undefined : registrationTrackerError\(clientForm.external_debts\)\}/);
});

test("an open loan with a missing balance cannot disappear from an estimate", () => {
  const tracker = readFileSync(new URL("../components/clients/external-debt-registration-fields.tsx", import.meta.url),"utf8");
  const code = tracker.slice(tracker.indexOf("const ACTIVE_STATUSES"),tracker.indexOf("function setDebtField"));
  const total = runInNewContext(stripTypeScriptTypes(code.replaceAll("export function","function")) +
    "\nmonthlyExternalDebtCommitment",{...validation});
  const inputs = {...amounts,debt:"0",payroll_debt:"0"};
  const valid = {status:"active",current_balance:300,installment_amount:120.01};
  for (const status of ["active","defaulted","restructured","unknown",undefined]) {
    const debts = [valid,{status,current_balance:0,installment_amount:75.25}];
    const issue = validation.registrationTrackerError(debts);
    assert.match(issue,/Existing loan 2.*positive balance/);
    for (const government of [true,false]) {
      const args = [inputs,government,government ? matched : null,total(debts),false,false];
      const errors = validateBudget(...args,issue);
      assert.equal(errors.tracked,issue);
      assert.equal(requestBudget(...args,errors),null);
    }
  }
  // Corrected open balances and closed loans remain eligible. A positive
  // balance with missing instalments still uses the additional-payment field.
  const corrected = [valid,{...valid,current_balance:100,installment_amount:75.25}];
  assert.equal(validation.registrationTrackerError(corrected),undefined);
  assert.equal(requestBudget(inputs,false,null,total(corrected),false,false).tracked,"195.26");
  for (const status of ["settled","written_off"]) {
    const closed = [valid,{status,current_balance:0,installment_amount:75.25}];
    assert.equal(validation.registrationTrackerError(closed),undefined);
    assert.equal(requestBudget(inputs,false,null,total(closed),false,false).tracked,"120.01");
  }
  assert.equal(validation.registrationTrackerError([{...valid,installment_amount:0}]),undefined);
  assert.equal(requestBudget({...inputs,debt:"75.25"},false,null,0,false,true).debt,"75.25");
});

// Execute the actual preview handler with a controlled clock and no network.
// A delayed browser timeout must not let a stale match produce an estimate.
function budgetPreview(government = true) {
  let now = 999;
  let calls = 0;
  let resolve;
  const state = {
    government, payrollExpiresAt: 1000, Date: {now: () => now}, AbortController,
    inputs: amounts, requestBody: requestBudget(amounts, government, matched, 0, true, false),
    pending: {current: null}, reviewSummary: data => data,
    setBusy: value => state.busy = value, setError: value => state.error = value,
    setBudget: (inputs, summary) => state.summary = summary,
    api: {post: (url, data, config) => {
      assert.equal(url, "/company-clients/registration-budget");
      assert.ok(config.signal);
      calls++;
      return new Promise(done => { resolve = done; });
    }},
    complete: () => resolve({data: {estimate:"500.00"}}),
    expire: () => { now = 1000; },
    calls: () => calls,
  };
  const code = incomeSource.slice(incomeSource.indexOf("async function preview(scan:"), incomeSource.indexOf("  return <fieldset"));
  return Object.assign(state, runInNewContext(stripTypeScriptTypes(code) + "\n({preview})", state));
}

test("an expired or missing CDAS expiry cannot request a new estimate before the browser timer runs", async () => {
  for (const expiresAt of [1000, undefined]) {
    const state = budgetPreview();
    state.payrollExpiresAt = expiresAt;
    state.summary = {estimate:"200.00"};
    state.expire();
    const pending = state.preview(false);
    // A mistakenly allowed mocked request must finish so the assertion fails
    // deterministically rather than waiting forever.
    if (state.calls()) state.complete();
    await pending;
    assert.equal(state.calls(), 0);
    assert.equal(state.summary, undefined);
    assert.match(state.error, /expired/i);
  }
});

test("a matched estimate arriving before expiry is available for review", async () => {
  const state = budgetPreview();
  const pending = state.preview(false);
  assert.equal(state.calls(), 1);
  state.complete();
  await pending;
  assert.equal(state.summary.estimate, "500.00");
  assert.equal(state.error, "");
  assert.equal(state.busy, false);
});

test("an estimate arriving at CDAS expiry is discarded, without restricting manual income", async () => {
  for (const government of [true, false]) {
    const state = budgetPreview(government);
    const pending = state.preview(false);
    assert.equal(state.calls(), 1);
    state.expire();
    state.complete();
    await pending;
    if (government) {
      assert.equal(state.summary, undefined);
      assert.match(state.error, /expired/i);
    } else {
      assert.equal(state.summary.estimate, "500.00");
      assert.equal(state.error, "");
    }
    assert.equal(state.busy, false);
  }
  assert.match(page, /payrollExpiresAt=\{cdasVerification\.expiresAt\}/);
});
