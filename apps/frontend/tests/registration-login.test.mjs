import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const source = readFileSync(new URL("../app/(dashboard)/company/clients/page.tsx", import.meta.url), "utf8");

test("only review asks for a manual password and drafts stay in this tab", () => {
  const [early, review] = source.split("{clientStep === 5 && (");
  assert.ok(early.includes("Finish in this tab."));
  assert.ok(!early.includes('type="password"'));
  assert.ok(review.includes('required={!existingBorrowerFound} disabled={existingBorrowerFound} type="password" minLength={10}'));
  assert.ok(review.includes('updateClient("temporary_password", event.target.value)'));
});

test("submission validates the trimmed new password without replacing existing logins", () => {
  const validation = source.split("function validateClientStep(")[1].split("return errors;")[0];
  const [early, review] = validation.split("if (step === 5)");
  assert.ok(!early.includes("temporary_password"));
  assert.ok(review.includes('!existingBorrowerFound && String(clientForm.temporary_password ?? "").trim().length < 10'));
  assert.ok(source.includes("temporary_password: existingBorrowerFound ? null : optional(clientForm.temporary_password)"));
  assert.ok(source.includes("(step) => validateClientStep(step).length > 0"));
});
