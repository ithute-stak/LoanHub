import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { stripTypeScriptTypes } from "node:module";
import { runInNewContext } from "node:vm";

const read = path => readFileSync(new URL(path, import.meta.url), "utf8");
const source = read("../lib/registration-recovery.ts").replaceAll("export function", "function");
const ui = read("../components/clients/registration-recovery-notice.tsx");
const key = "c78862af-aa24-452f-b23f-f476b3ad0dc2";
const other = "356b768d-48e9-499a-a73e-37eb4c314b3c";
const scope = JSON.stringify(["staff","company","branch","role"]);
function tab() {
  const data = new Map();
  return {
    data, get length(){return data.size;}, key:i=>Array.from(data.keys())[i],
    getItem:k=>data.get(k), setItem:(k,v)=>data.set(k,v), removeItem:k=>data.delete(k),
  };
}
function reload(sessionStorage, time=1000) {
  return runInNewContext(stripTypeScriptTypes(source+"\n({rememberSubmission,forgetSubmission,pendingSubmissions})"),
    {sessionStorage,Date:{now:()=>time}});
}

test("reload keeps only scoped request IDs and expiry, never form data", () => {
  const store=tab();
  const a=reload(store);
  assert.equal(a.rememberSubmission(scope,"invalid"),false);
  assert.equal(a.rememberSubmission(scope,key),true);
  a.rememberSubmission(scope,key);
  assert.equal(store.length,1);
  assert.deepEqual([...store.data],[["loanhub:registration-status:v1:"+scope+":"+key,"1801000"]]);
  const b=reload(store,2000);
  assert.equal(b.pendingSubmissions(scope)[0].id,key);
  for (const field of JSON.parse(scope)) {
    assert.equal(b.pendingSubmissions(scope.replace(field,"other")).length,0);
  }
  assert.equal(reload(tab()).pendingSubmissions(scope).length,0);
  b.rememberSubmission(scope,other);
  b.forgetSubmission(scope,key);
  assert.equal(b.pendingSubmissions(scope).length,1);
  assert.equal(b.pendingSubmissions(scope)[0].id,other);
});

test("expired, malformed or unavailable storage cannot cause a save or break registration", () => {
  const store=tab();
  store.setItem("unrelated","intact");
  reload(store).rememberSubmission(scope,key);
  store.setItem("loanhub:registration-status:v1:"+scope+":"+other,"Infinity");
  const api=reload(store,1801000);
  assert.equal(api.pendingSubmissions(scope).length,0);
  assert.equal(store.length,1);
  const blocked=reload(undefined);
  assert.equal(blocked.rememberSubmission(scope,key),false);
  assert.equal(blocked.pendingSubmissions(scope).length,0);
  blocked.forgetSubmission(scope,key);
});

function notice() {
  const state={scope,id:key,expires:Date.now()+1800000,active:{current:true},busy:{current:false},
    setStatus:s=>state.status=s,setReference:r=>state.reference=r,onConfirmed:()=>state.refreshed=true,
    onDismiss:()=>state.dismissed=true,forgetSubmission:(s,k)=>state.forgot=[s,k],
    checkRegistrationOutcome:(...args)=>new Promise(resolve=>{state.calls.push(args);state.resolve=resolve;}),calls:[]};
  const code=ui.slice(ui.indexOf("function dismiss()"),ui.indexOf("  return (\n    <section"));
  state.check=runInNewContext(stripTypeScriptTypes(code+"\ncheck"),state);
  return state;
}

test("double check only sends a single UUID, confirmation removes the reference",async()=>{
  const n=notice();
  const first=n.check();
  await n.check();
  assert.deepEqual(n.calls,[[key]]);
  n.resolve({status:"completed",account_reference:"TEST"});
  await first;
  assert.equal(n.reference,"TEST");
  assert.equal(n.refreshed,true);
  assert.deepEqual(n.forgot,[scope,key]);
  assert.doesNotMatch(ui,/openCompanyClientAccount|FormData|temporary_password/);
});

test("ambiguous outcomes remain checkable, late results cannot refresh another tenant",async()=>{
  for(const status of ["pending","not_found","completed"]){
    const n=notice();
    const pending=n.check();
    if(status==="completed") n.active.current=false;
    n.resolve({status,account_reference:"TEST"});
    await pending;
    assert.equal(n.refreshed,undefined);
    assert.equal(n.forgot,undefined);
    assert.equal(n.reference,undefined);
    if(n.active.current) assert.equal(n.status,status);
  }
  const n=notice();
  n.checkRegistrationOutcome=async()=>{throw Error("offline");};
  await n.check();
  assert.equal(n.status,"unknown");
  assert.equal(n.busy.current,false);
  n.expires=0;
  await n.check();
  assert.equal(n.dismissed,true);
});
