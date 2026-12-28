import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { stripTypeScriptTypes } from "node:module";
import { runInNewContext } from "node:vm";

const page = readFileSync(new URL("../app/(dashboard)/company/clients/page.tsx", import.meta.url), "utf8");
function block(start, end) {
  const i = page.indexOf(start);
  const j = page.indexOf(end, i);
  assert.ok(i >= 0 && j > i);
  return page.slice(i, j);
}

function wizard(step = 0) {
  const state = {
    editingReview:false, setEditingReview:v=>state.editingReview=v,
    clientStep: step, LAST_CLIENT_STEP: 5, CLIENT_STEPS: [0,1,2,3,4,5],
    payslipRequired:false, clientForm: {phone:"50000000", email:"demo@example.com", passport_number:"ABC1234",
      next_of_kin:{name:"Contact",relationship:"Sibling",phone:"50000001"}, external_debts:[], temporary_password:"private", bank_account:null},
    existingBorrowerFound:false, borrowerAlreadyLinked:false, existingLoanCheck:null,
    contactRequest:{current:null}, documentRequest:{current:null}, submissionPending:{current:false}, AbortController,
    registrationAttempt:{current:null}, recoveryLocked:false, scopeKey:"test", loadedScopeRef:{current:"test"},
    rememberSubmission(){}, forgetSubmission(){},
    crypto:{randomUUID:()=> "test-id"}, load:()=>state.refreshed=true,
    setRecovery:v=>{state.recovery=v;state.recoveryLocked=v!==null&&v!=="not_found";},
    validateClientStep:()=>[], optional:v=>v?.trim() || null, activeExternalDebtBalance:()=>0,
    setClientStep:v=>state.clientStep=v, setClientStepErrors:v=>state.errors=v,
    setCheckingContacts:v=>state.checking=v, setSaving:v=>state.saving=v,
    registrationFiles:{}, identityType:"passport", setClients(){}, resetClientDialog(){}, setClientDialog(){},
    scanPending:false, toast:{warning(){}, success(){}, error(m){throw Error(m)}}, getErrorMessage:e=>e.message,
    checkRegistrationContacts:async ()=>[], calls:[],
    openCompanyClientAccount:data=>new Promise(resolve=>{state.calls.push(data);state.finish=resolve}),
  };
  const src = [
    block("async function moveToClientStep", "function nextClientStep"),
    block("async function reconcileRegistration","async function submitClient"),
    block("async function submitClient", "function startInternalLoan").split("\n  }\n")[0]+"\n  }",
    "({moveToClientStep,submitClient,checkLastSubmission})",
  ].join("\n");
  return Object.assign(state, runInNewContext(stripTypeScriptTypes(src), state));
}

test("check sends minimal fields and routes conflicts to their step", async () => {
  for (const field of ["phone","email","passport_number"]) {
    const w = wizard(1);
    w.checkRegistrationContacts = async data => {
      w.fields = Object.keys(data).sort();
      return [field];
    };
    await w.moveToClientStep(2);
    assert.deepEqual(w.fields, ["email","passport_number","phone"]);
    assert.equal(w.clientStep, field === "passport_number" ? 1 : 0);
    assert.match(w.errors[0].message, /already registered/);
    assert.equal(w.errors[0].target,field);
  }
});

test("a failed or cancelled check cannot advance a draft", async () => {
  const w = wizard();
  w.checkRegistrationContacts = async ()=>{throw Error("unavailable")};
  await w.moveToClientStep(1);
  assert.equal(w.clientStep,0);
  assert.match(w.errors[0].message,/unavailable/);
  w.checkRegistrationContacts = ()=>new Promise(resolve=>w.release=resolve);
  const pending = w.moveToClientStep(1);
  w.contactRequest.current.abort();
  w.release([]);
  await pending;
  assert.equal(w.clientStep,0);
  assert.equal(w.checking,false);
  w.checkRegistrationContacts = async ()=>[];
  await w.moveToClientStep(1);
  assert.equal(w.clientStep,1);
});

test("existing link skips contact collision with its own login", async () => {
  const w = wizard();
  w.existingBorrowerFound = true;
  w.checkRegistrationContacts = async ()=>["phone"];
  await w.moveToClientStep(1);
  assert.equal(w.clientStep,1);
});

test("rapid double submit sends one request with explicit intent", async () => {
  for (const link of [false,true]) {
    const w = wizard(5);
    w.existingBorrowerFound = link;
    const event = {preventDefault(){}};
    const first = w.submitClient(event);
    const second = w.submitClient(event);
    assert.equal(w.calls.length,1);
    assert.equal(w.calls[0].registration_intent,link ? "link" : "new");
    assert.equal(w.calls[0].temporary_password,link ? null : "private");
    w.finish({opening_fee_amount:0});
    await Promise.all([first,second]);
    assert.equal(w.saving,false);
  }
});

test("review waits for an in-flight document check and blocks an incomplete scan", async () => {
  const w = wizard(5);
  w.documentRequest.current = {};
  const event = {preventDefault(){}};
  await w.submitClient(event);
  assert.equal(w.calls.length,0);
  w.documentRequest.current = null;
  w.registrationFiles.identity = {};
  w.registrationFileError = async () => "Incomplete";
  await w.submitClient(event);
  assert.equal(w.calls.length,0);
  assert.match(w.errors[0].message, /Incomplete/);
  assert.equal(w.saving,false);
});

test("lost responses check only the reference and never replay a write", async () => {
  for (const failure of [new Error(), {response:{status:503}}, {response:{status:409,data:{detail:{code:"CHECK_REGISTRATION_STATUS"}}}}]) {
    const w = wizard(5);
    w.openCompanyClientAccount = async data => { w.calls.push(data); throw failure; };
    w.checkRegistrationOutcome = async (...args) => { w.checked=args; return {status:"pending"}; };
    const event = {preventDefault(){}};
    await w.submitClient(event);
    assert.deepEqual(w.checked,[w.calls[0].registration_request_id]);
    assert.equal(w.recovery,"pending");
    await w.submitClient(event);
    w.checkRegistrationOutcome = async () => { throw Error(); };
    await w.checkLastSubmission();
    assert.equal(w.recovery,"unknown");
    await w.submitClient(event);
    w.checkRegistrationOutcome = async () => ({status:"completed",account_reference:"TEST"});
    await w.checkLastSubmission();
    assert.equal(w.refreshed,true);
    assert.equal(w.calls.length,1);
  }
});

test("only explicit retries reuse the reference and stale confirmations are ignored", async () => {
  const w = wizard(5);
  let n=0;
  w.crypto.randomUUID=()=>String(++n);
  w.openCompanyClientAccount = async data => { w.calls.push(data); throw Error(); };
  w.checkRegistrationOutcome = async () => ({status:"not_found"});
  const event = {preventDefault(){}};
  await w.submitClient(event);
  assert.equal(w.calls.length,1);
  assert.equal(w.recovery,"not_found");
  w.checkRegistrationOutcome = async () => {
    w.loadedScopeRef.current="another";
    return {status:"completed",account_reference:"TEST"};
  };
  await w.submitClient(event);
  assert.equal(w.calls.length,2);
  assert.equal(n,1);
  assert.equal(w.refreshed,undefined);
});

test("save reference exists before sending and clears on success or definitive rejection", async () => {
  for(const status of [201,422,503]){
    const w=wizard(5);
    const events=[];
    w.rememberSubmission=(scope,id)=>events.push(["store",scope,id]);
    w.forgetSubmission=(scope,id)=>events.push(["remove",scope,id]);
    w.toast.error=()=>{};
    w.openCompanyClientAccount=async data=>{
      events.push(["send",data.registration_request_id]);
      if(status!==201) throw {response:{status},message:"failed"};
      return {opening_fee_amount:0};
    };
    w.checkRegistrationOutcome=async()=>({status:"pending"});
    await w.submitClient({preventDefault(){}});
    assert.deepEqual(events.slice(0,2),[["store","test","test-id"],["send","test-id"]]);
    if(status===503) assert.equal(events.length,2);
    else assert.deepEqual(events[2],["remove","test","test-id"]);
  }
});

test("direct review is limited to edits and checks all earlier steps before the duplicate request", async()=>{
  for (const step of [0,1,2,3,4]) {
    const w=wizard(step);
    const checked=[];
    const identity={name:"synthetic.pdf"};
    w.registrationFiles={identity};
    w.validateClientStep=i=>{checked.push(i);return [];};
    w.checkRegistrationContacts=async data=>{w.contact=data;return [];};
    if(step<4){
      await w.moveToClientStep(5);
      assert.equal(w.clientStep,step);
      assert.deepEqual(checked,[]);
    }
    w.editingReview=true;
    await w.moveToClientStep(5);
    assert.deepEqual(checked,[0,1,2,3,4]);
    assert.equal(w.clientStep,5);
    assert.equal(w.editingReview,false);
    assert.equal(w.registrationFiles.identity,identity);
    assert.deepEqual({...w.contact},{phone:"50000000",email:"demo@example.com",passport_number:"ABC1234"});
    assert.equal(w.calls.length,0);
  }
});

test("an invalidated earlier or later section is shown before any contact check",async()=>{
  for(const target of [0,1,2,3,4]){
    const w=wizard(2);
    w.editingReview=true;
    w.validateClientStep=i=>i===target?[{message:"Review this entry"}]:[];
    w.checkRegistrationContacts=async()=>{w.contacted=true;return [];};
    await w.moveToClientStep(5);
    assert.equal(w.clientStep,target);
    assert.equal(w.errors[0].message,"Review this entry");
    assert.equal(w.editingReview,true);
    assert.equal(w.contacted,undefined);
    assert.equal(w.calls.length,0);
  }
});

test("return keeps existing logins separate and blocks unresolved scans, conflicts and stale checks",async()=>{
  const w=wizard(0);
  w.editingReview=true;
  w.scanPending=true;
  await w.moveToClientStep(5);
  assert.equal(w.clientStep,0);
  assert.match(w.errors[0].message,/ID scan/);
  w.scanPending=false;
  w.checkRegistrationContacts=async()=>["passport_number"];
  await w.moveToClientStep(5);
  assert.equal(w.clientStep,1);
  assert.equal(w.errors[0].target,"passport_number");
  let checks=0;
  w.checkRegistrationContacts=()=>new Promise(resolve=>{checks++;w.resolve=resolve;});
  const pending=w.moveToClientStep(5);
  await w.moveToClientStep(5);
  w.contactRequest.current.abort();
  w.resolve([]);
  await pending;
  assert.equal(w.clientStep,1);
  w.existingBorrowerFound=true;
  await w.moveToClientStep(5);
  assert.equal(checks,1);
  assert.equal(w.clientStep,5);
  assert.equal(w.calls.length,0);
});
