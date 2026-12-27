import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { stripTypeScriptTypes } from "node:module";

const source = readFileSync(new URL("../api/companyClients.ts", import.meta.url), "utf8");
const body = source.slice(source.indexOf("function startRegisterRead()")).replaceAll("export function", "function");
const scope = JSON.stringify(["user", "company", "branch", "owner"]);

function setup() {
  const storage = { activeCompanyId: "company", activeRole: "owner", accessToken: "session" };
  const user = { id: "user", memberships: [{ company_id: "company", role: "owner", branch_id: "branch", is_active: true }] };
  const requests = [];
  let expire;
  const bindings = {
    StorageKeys: new Proxy({}, { get: (_, key) => key }),
    getStoredValue: key => storage[key],
    getStoredJson: () => user,
    window: { setTimeout: fn => { expire = fn; } },
    startDirectoryRequest: () => {
      const r = { result: Promise.resolve([]), cancel() { this.cancelled = true; } };
      requests.push(r);
      return r;
    },
  };
  const create = new Function(...Object.keys(bindings), stripTypeScriptTypes(body) +
    "\nreturn {warmClientRegister, readClientRegister};");
  const api = create(...Object.values(bindings));
  api.warmClientRegister(storage.accessToken);
  return { read: api.readClientRegister, requests, storage, expire };
}

test("startup read is consumed once and cannot be cancelled by its former expiry", () => {
  const { requests, read, expire } = setup();
  assert.equal(read(scope, false), requests[0]);
  expire();
  assert.ok(!requests[0].cancelled);
  assert.notEqual(read(scope, false), requests[0]);
});

test("different user, tenant, branch or role discards the early result", () => {
  for (let i = 0; i < 4; i++) {
    const { requests, read } = setup();
    const other = JSON.parse(scope);
    other[i] = "other";
    assert.notEqual(read(JSON.stringify(other), false), requests[0]);
    assert.ok(requests[0].cancelled);
  }
});

test("expired, refreshed and changed session reads are independent", () => {
  for (const mode of ["expired", "refresh", "new session"]) {
    const { requests, read, expire, storage } = setup();
    if (mode === "expired") expire();
    if (mode === "new session") storage.accessToken = "new";
    assert.notEqual(read(scope, mode === "refresh"), requests[0]);
    assert.ok(requests[0].cancelled);
  }
});
