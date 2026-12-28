import test from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {stripTypeScriptTypes} from "node:module";
import {runInNewContext} from "node:vm";

const read = file => readFileSync(new URL(file,import.meta.url),"utf8");
const source = read("../components/clients/registration-private-value.tsx");
const page = read("../app/(dashboard)/company/clients/page.tsx");
function setup(){
  const window = new EventTarget(), document = new EventTarget();
  const timers = new Map();
  window.setTimeout=(fn,ms)=>{timers.set(fn,ms);return fn;};
  window.clearTimeout=id=>timers.delete(id);
  const script = source.slice(source.indexOf("export function maskedIdentifier"),source.indexOf("type Props")).replace("export ","");
  const helpers = runInNewContext(stripTypeScriptTypes(script)+"\n({maskedIdentifier,expireReveal})",{window,document});
  return {...helpers,window,document,timers};
}

test("partial entries never expose the whole number, including short passports",()=>{
  const {maskedIdentifier:mask}=setup();
  for(const empty of [null,undefined,"","  "])assert.equal(mask(empty),"");
  assert.equal(mask("1234"),"••••");
  assert.equal(mask("AB123"),"••••23");
  assert.equal(mask(" 123456789012 "),"••••9012");
});

test("reveals expire after 15 seconds and remove all listeners when hidden",()=>{
  for(const trigger of ["timer","blur","pagehide","visibilitychange"]){
    const {window,document,timers,expireReveal}=setup();
    let calls=0;
    const cleanup=expireReveal(()=>calls++);
    const [[run,ms]]=[...timers];
    assert.equal(ms,15000);
    if(trigger==="timer")run();
    else (trigger==="visibilitychange"?document:window).dispatchEvent(new Event(trigger));
    assert.equal(calls,1);
    cleanup();
    window.dispatchEvent(new Event("blur"));
    window.dispatchEvent(new Event("pagehide"));
    document.dispatchEvent(new Event("visibilitychange"));
    assert.equal(calls,1);
    assert.equal(timers.size,0);
  }
});

test("summary and review use display-only protection while submission retains actual identifiers",()=>{
  const sidebar=page.split('Registration summary')[1].split('</aside>')[0];
  for(const key of ["national_id","passport_number"]){
    assert.ok(sidebar.includes("maskedIdentifier(clientForm."+key+")"));
    assert.ok(page.includes("value={clientForm."+key+"} locked={hideReviewValues}"));
    assert.ok(page.includes(key+": optional(clientForm."+key+")"));
  }
  assert.ok(page.includes("value={file.name} filename locked={hideReviewValues}"));
  assert.ok(page.includes("value={clientForm.cdas_employee_number} locked={hideReviewValues}"));
  assert.match(source,/type="button"/);
  assert.doesNotMatch(source,/localStorage|sessionStorage|console\.|title=|fetch\(/);
});
