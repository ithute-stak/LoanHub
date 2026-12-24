import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import ts from "typescript";

const source = readFileSync(new URL("../lib/loan-next-of-kin.ts", import.meta.url), "utf8");
const js = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
}).outputText;
const { loanNextOfKin, loanKinChange, sameKin } = await import("data:text/javascript," + encodeURIComponent(js));

const contact = Object.freeze({ name: "Test Contact", relationship: "Sister", phone: "50000001", address: "Maseru" });
const saved = Object.freeze({ name: "Earlier Contact", relationship: "Brother", phone: "50000002", address: "Leribe" });

test("new applications use a copy of the selected account contact with or without KYC", () => {
  for (const value of [null, saved]) {
    const draft = loanNextOfKin(contact, value);
    assert.deepEqual(draft, contact);
    draft.phone = "50000003";
    assert.equal(contact.phone, "50000001");
  }
});

test("missing address never mixes two relatives", () => {
  assert.equal(loanNextOfKin({ ...contact, address: null }, saved).address, "");
});

test("missing profile contact or resumed draft retains the saved details", () => {
  for (const value of [null, undefined]) {
    assert.deepEqual(loanNextOfKin(value, saved), saved);
    assert.notEqual(loanNextOfKin(value, saved), saved);
  }
});

test("a borrower with neither contact starts with independent empty fields", () => {
  loanNextOfKin(null).name = "Unsaved";
  assert.deepEqual(loanNextOfKin(null), { name: "", phone: "", relationship: "" });
});

test("untouched profile, fallback KYC and blank contacts never write back", () => {
  assert.equal(loanKinChange({}, { address: "" }, null), undefined);
  assert.equal(loanKinChange(saved, { ...saved }, null), undefined);
  assert.equal(loanKinChange(contact, { ...contact, phone: "5000 0001" }, contact), undefined);
});

test("new contacts and edits send the prior profile and complete replacement", () => {
  assert.deepEqual(loanKinChange({}, contact, null), { expected: null, contact });
  assert.deepEqual(loanKinChange(contact, { ...saved, address: "" }, contact),
    { expected: contact, contact: { ...saved, address: null } });
  assert.throws(() => loanKinChange(contact, {}, contact));
  assert.throws(() => loanKinChange({}, { name: "Example" }, null));
});

test("resumed drafts detect a newer contact before edits", () => {
  assert.equal(sameKin(saved, contact), false);
  assert.equal(sameKin(contact, { ...contact, phone: "5000 0001" }), true);
  assert.equal(loanKinChange(saved, saved, contact), undefined);
});
