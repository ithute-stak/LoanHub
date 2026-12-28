import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { stripTypeScriptTypes } from "node:module";
import { runInNewContext } from "node:vm";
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
