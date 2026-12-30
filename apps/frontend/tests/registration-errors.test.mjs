import test from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {stripTypeScriptTypes} from "node:module";
import {runInNewContext} from "node:vm";
import * as validation from "../lib/registration-validation.ts";
import {registrationBankErrors} from "../lib/banking.ts";

const read = file => readFileSync(new URL(file, import.meta.url), "utf8");
const page = read("../app/(dashboard)/company/clients/page.tsx");
const source = read("../components/clients/registration-errors.tsx");
function check(step, overrides={}) {
  const code=page.slice(page.indexOf("function validateClientStep("),page.indexOf("function leaveReview()"));
  const state={...validation,registrationBankErrors, TextEncoder, existingBorrowerFound:false,
    payslipRequired:false, registrationFiles:{}, confirmPassword:{current:{value:"mismatch"}}, cdasVerificationBlocked:false,
    borrowerAlreadyLinked:false,existingLoanCheckStatus:"idle",clientForm:{
      employment_status:"employed", external_debts:[], phone:"", next_of_kin:{phone:""},
      bank_account:{account_holder:"",bank_name:"",account_number:""}, ...overrides}};
  return Array.from(runInNewContext(stripTypeScriptTypes(code)+"\nvalidateClientStep",state)(step));
}

test("all six steps expose correction targets and readable messages",()=>{
  const targets=[
    ["first_name","last_name","phone","date_of_birth"],
    ["national_id","nationality","district"],
    ["monthly_income","income_day","employer"],
    ["banking","documents"],
    ["kin_name","kin_relationship","kin_phone"],
    ["password","confirmation","credit","share"]
  ];
  targets.forEach((expected,index)=>{
    const issues=check(index);
    assert.ok(issues.every(i=>i.message?.length>0));
    assert.deepEqual([...new Set(issues.map(i=>i.target))],expected);
    for(const {target} of issues) assert.ok(page.includes('target="'+target+'"'));
  });
});

test("independent income errors and contact conflicts point to the affected input",()=>{
  assert.deepEqual(validation.incomeIssues("employed",500,32).map(i=>i.target),["income_day"]);
  assert.deepEqual(validation.incomeIssues("employed",0,12).map(i=>i.target),["monthly_income"]);
  const kin=check(4,{phone:"50000000",next_of_kin:{name:"Demo",relationship:"Friend",phone:"+26650000000"}});
  assert.deepEqual(kin.map(i=>i.target),["kin_phone"]);
  assert.ok(check(1,{passport_number:"a"}).some(i=>i.target==="passport_number"));
});

test("navigation is scoped to this form, ignores absent inputs and never submits",()=>{
  const calls=[];
  const element={focus:()=>calls.push("focus"),scrollIntoView:()=>calls.push("scroll")};
  const form={querySelector:s=>s==='[data-registration-target="phone"]'?element:null};
  const summary={current:{closest:tag=>tag==="form"?form:null}};
  const snippet=source.slice(source.indexOf("function focusItem"),source.indexOf("export function RegistrationErrors"))
    +source.slice(source.indexOf("function jump("),source.indexOf("  return (\n    <div"))+"\njump";
  const jump=runInNewContext(stripTypeScriptTypes(snippet),{summary});
  jump("missing");jump(undefined);
  assert.deepEqual(calls,[]);
  jump("phone");
  assert.deepEqual(calls,["focus","scroll"]);
  assert.match(source,/<button type="button"/);
  assert.doesNotMatch(source,/innerHTML|requestSubmit|sessionStorage|localStorage/);
});

test("CDAS only confirms a matching response for the current employee", async () => {
  const block = page.slice(page.indexOf("async function verifyPayroll("), page.indexOf("const clearBorrowerDraft"));
  let value;
  const sequence = {current:0};
  let removed;
  const state = {payslipRequired:true, cdasVerificationSequence:sequence, FormData,
    identityType:"national_id", registrationFiles:{identity:new Blob(["id"]),payslip:new Blob(["slip"])},
    clientForm:{national_id:"012345678901",date_of_birth:"1990-01-01",first_name:"Sample",middle_name:"Extra",last_name:"Borrower"},changeAttachment:key=>removed=key,getErrorMessage:()=>"unverified",
    api:{post:async (url, body)=>{
      assert.match(url,/registration-payroll-check$/);
      assert.equal(body.get("employee_no"),"0000001");
      assert.equal(body.get("national_id"),"012345678901");
      assert.equal(body.get("given_names"),"Sample Extra");
      assert.equal(body.get("surname"),"Borrower");
      assert.equal(body.get("date_of_birth"),"1990-01-01");
      assert.equal(await body.get("identity").text(),"id");
      assert.equal(await body.get("payslip").text(),"slip");
      return {data:{ok:true,proof:"signed",expires_at:Math.floor(Date.now()/1000)+60}};
    }},
    setCdasVerification:next=>value=next};
  const verify = runInNewContext(stripTypeScriptTypes(block)+"\nverifyPayroll",state);
  await verify("0000001");
  assert.equal(value.status,"verified");
  assert.equal(value.number,"0000001");
  await verify("");
  assert.equal(value.status,"invalid");
  state.api.post = async ()=>({data:{ok:true,employee:{EmployeeNo:"0000002"}}});
  await verify("0000001");
  assert.equal(value.status,"invalid");
  assert.equal(removed,undefined);
  state.api.post=async()=>{throw {response:{data:{detail:{code:"PAYSLIP_NAME_MISMATCH"}}}}};
  await verify("0000001");
  assert.equal(removed,"payslip");
  assert.match(value.message,/rejected/);
  assert.equal(value.proof,undefined);
  removed=undefined;
  state.api.post=async()=>{throw {response:{data:{detail:{code:"PAYSLIP_DOB_MISMATCH"}}}}};
  await verify("0000001");
  assert.equal(removed,"payslip");
  assert.match(value.message,/date of birth/i);
  assert.equal(value.proof,undefined);
  removed=undefined;
  const pending = verify("0000002");
  sequence.current++;
  await pending;
  assert.equal(value.status,"checking");
  assert.equal(removed,undefined);
});

test("evidence rules apply on the corresponding step, including retained profiles", () => {
  const block=page.slice(page.indexOf("function validateClientStep("),page.indexOf("function leaveReview()"));
  const state={clientForm:{},existingBorrowerFound:true,payslipRequired:true,registrationFiles:{}};
  const validate=runInNewContext(stripTypeScriptTypes(block)+"\nvalidateClientStep",state);
  assert.equal(validate(2)[0].target,"documents");
  assert.equal(validate(3)[0].target,"documents");
  state.payslipRequired=false;
  assert.equal(validate(2).length,0);
  state.registrationFiles.bank_statement={};
  assert.equal(validate(3).length,0);
  assert.match(page, /<Textarea aria-label="Borrower physical address"[^>]+maxLength=\{500\}/);
});

function payrollExpiryFixture() {
  const start=page.lastIndexOf("useEffect(() => {",page.indexOf("function invalidateCdasVerification("));
  const block=page.slice(start,page.indexOf("function invalidateCdasVerification("));
  let now=999, current={proof:"first",number:"0000001",expiresAt:1000}, expire, cleanup;
  const windowEvents=new Map(), documentEvents=new Map();
  const events=(listeners)=>({
    addEventListener:(name,fn)=>listeners.set(name,fn),
    removeEventListener:(name,fn)=>{if(listeners.get(name)===fn) listeners.delete(name);},
  });
  const state={cdasVerification:current, useEffect:fn=>{cleanup=fn()}, Date:{now:()=>now},
    window:{...events(windowEvents),setTimeout:fn=>{expire=fn;return 1},clearTimeout:()=>{}},
    document:events(documentEvents),setCdasVerification:fn=>current=fn(current)};
  runInNewContext(stripTypeScriptTypes(block),state);
  return {get current(){return current},replace:value=>{current=value},
    clock:value=>{now=value},expire:()=>expire(),cleanup:()=>cleanup(),
    windowEvents,documentEvents};
}

test("expiry clears only the matching payroll confirmation", () => {
  const s=payrollExpiryFixture();
  s.clock(1000);
  s.expire();
  assert.equal(s.current.status,"invalid");
  assert.equal(s.current.proof,undefined);
  s.replace({proof:"replacement",status:"verified"});
  s.expire();
  assert.equal(s.current.status,"verified");
});

test("returning to a delayed browser tab clears only expired payroll evidence", () => {
  for(const event of ["focus","visibilitychange"]) {
    const s=payrollExpiryFixture();
    const listener=(event==="focus"?s.windowEvents:s.documentEvents).get(event);
    assert.equal(typeof listener,"function",event);
    listener();
    assert.equal(s.current.proof,"first");
    s.clock(1000);
    // The browser expiry timer is deliberately not called.
    listener();
    assert.equal(s.current.status,"invalid");
    assert.equal(s.current.proof,undefined);
    s.replace({proof:"replacement",status:"verified"});
    listener();
    assert.equal(s.current.status,"verified");
    s.cleanup();
    assert.equal(s.windowEvents.size,0);
    assert.equal(s.documentEvents.size,0);
  }
});

test("Step 3 checks proof expiry even when the browser has delayed the timer",()=>{
  const src=page.slice(page.indexOf("function validateClientStep("),page.indexOf("function leaveReview()"));
  let now=999;
  const state={clientForm:{},existingBorrowerFound:true,payslipRequired:true,registrationFiles:{payslip:{}},
    cdasVerificationBlocked:false,cdasVerification:{expiresAt:1000},Date:{now:()=>now}};
  const validate=runInNewContext(stripTypeScriptTypes(src)+"\nvalidateClientStep",state);
  assert.equal(validate(2).length,0);
  now=1000;
  assert.equal(validate(2)[0]?.target,"documents");
  state.cdasVerification={};
  assert.equal(validate(2)[0]?.target,"documents");
  state.payslipRequired=false;
  assert.equal(validate(2).length,0);
});

test("Step 6 redirects to Step 3 if payroll expired while completing next of kin",async()=>{
  const src=page.slice(page.indexOf("function validateClientStep("),page.indexOf("function nextClientStep()"));
  const state={...validation,clientForm:{phone:"50000000",next_of_kin:{name:"Sample",relationship:"Sibling",phone:"50000001"}},
    existingBorrowerFound:true,registrationFiles:{payslip:{}},payslipRequired:true,
    cdasVerificationBlocked:true,cdasVerification:{status:"invalid"},clientStep:4,LAST_CLIENT_STEP:5,
    editingReview:false,recoveryLocked:false,submissionPending:{current:false},documentRequest:{current:null},
    contactRequest:{current:null},setClientStep:value=>state.clientStep=value,
    setClientStepErrors:errors=>state.errors=errors,toast:{warning(){}}};
  const move=runInNewContext(stripTypeScriptTypes(src)+"\nmoveToClientStep",state);
  await move(5);
  assert.equal(state.clientStep,2);
  assert.equal(state.errors[0].target,"documents");
  state.clientStep=4;
  state.cdasVerificationBlocked=false;
  state.cdasVerification={expiresAt:Date.now()+60000};
  await move(5);
  assert.equal(state.clientStep,5);
});

test("expiry during document checks clears approval before any request ID is created",()=>{
  const src=page.slice(page.indexOf("function validateClientStep("),page.indexOf("async function moveToClientStep("));
  // Run only the gate between file validation and request creation.
  const gate=page.slice(page.indexOf("if (loadedScopeRef.current !== scopeKey) return;",page.indexOf("const normalizedBankAccount =")),
                        page.indexOf("requestId = registrationAttempt.current ??"));
  const state={clientForm:{temporary_password:"synthetic",consent_to_share_profile:true,consent_to_credit_checks:true},
    existingBorrowerFound:true,payslipRequired:true,registrationFiles:{payslip:{}},clientStep:5,LAST_CLIENT_STEP:5,
    cdasVerificationBlocked:false,cdasVerification:{expiresAt:1000},Date:{now:()=>1001},
    loadedScopeRef:{current:"test"},scopeKey:"test",setClientStep:n=>state.clientStep=n,
    setClientForm:fn=>state.clientForm=fn(state.clientForm),setEditingReview(){},setClientStepErrors(){}};
  const allowed=runInNewContext(stripTypeScriptTypes(src)+"\n()=>{"+gate+"return true}",state);
  assert.equal(allowed(),undefined);
  assert.equal(state.clientStep,2);
  assert.equal(state.clientForm.temporary_password,"");
  assert.equal(state.clientForm.consent_to_share_profile,false);
  assert.equal(state.clientForm.consent_to_credit_checks,false);
});
