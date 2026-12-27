import test from "node:test";
import assert from "node:assert/strict";
import { startDirectoryRequest } from "../lib/directory-request.ts";

test("directory returns immediately even when the list is empty", async () => {
  const request = startDirectoryRequest(async () => []);
  assert.deepEqual(await request.result, []);
});

test("a stalled request times out even when the adapter ignores abort", async () => {
  let transport;
  const request = startDirectoryRequest(signal => {
    transport = signal;
    return new Promise(() => {});
  }, 10);
  await assert.rejects(request.result, /timed out/);
  assert.equal(transport.aborted, true);
});

test("a retry is independent of a cancelled read and its late result", async () => {
  let finish;
  const first = startDirectoryRequest(() => new Promise(resolve => { finish = resolve; }));
  first.cancel();
  const retry = startDirectoryRequest(async () => ["current"]);
  finish(["stale"]);
  await assert.rejects(first.result, { name: "AbortError" });
  assert.deepEqual(await retry.result, ["current"]);
});

test("an API failure does not become an empty client list", async () => {
  const request = startDirectoryRequest(async () => { throw new Error("Offline"); });
  await assert.rejects(request.result, /Offline/);
});
