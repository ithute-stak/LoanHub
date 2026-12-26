import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const source = readFileSync(new URL("../app/(dashboard)/company/clients/page.tsx", import.meta.url), "utf8");

test("nationality passes from the scan to editable identity details, review and registration", () => {
  const identity = source.split("{clientStep === 1 && (")[1].split("{clientStep === 2 && (")[0];
  assert.match(source, /setClientForm\(current => \(\{ \.\.\.current, \.\.\.details \}\)\)/);
  assert.match(identity, /<Field label="Nationality" required/);
  assert.match(identity, /maxLength=\{100\} value=\{clientForm\.nationality \?\? ""\} onChange=\{\(event\) => updateClient\("nationality", event\.target\.value\)\}/);
  assert.ok(source.includes("if (!clientForm.nationality?.trim())"));
  assert.ok(source.includes('<ReviewItem label="Nationality" value={optional(clientForm.nationality)'));
  assert.ok(source.includes("nationality: optional(clientForm.nationality)"));
});
