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

test("expiry clears only the matching payroll confirmation", () => {
  const start=page.lastIndexOf("useEffect(() => {",page.indexOf("function invalidateCdasVerification("));
  const block=page.slice(start,page.indexOf("function invalidateCdasVerification("));
  let current={proof:"first",number:"0000001",expiresAt:Date.now()+10000},expire;
  const state={cdasVerification:current, useEffect:fn=>fn(),
    window:{setTimeout:fn=>{expire=fn}},setCdasVerification:fn=>current=fn(current)};
  runInNewContext(stripTypeScriptTypes(block),state);
  expire();
  assert.equal(current.status,"invalid");
  assert.equal(current.proof,undefined);
  current={proof:"replacement",status:"verified"};
  expire();
  assert.equal(current.status,"verified");
});
