import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";

const source = readFileSync(new URL("../components/clients/registration-id-scan.tsx", import.meta.url), "utf8");
function fixture(base = "https://api.example.org/api/v1") {
  let now = 0;
  const calls = [];
  const timers = new Set();
  const window = {
    location: new URL("https://example.org/company/clients"),
    setTimeout(fn, ms) { assert.equal(ms, 2500); timers.add(fn); return fn; },
    clearTimeout(fn) { timers.delete(fn); },
  };
  const prepare = runInNewContext(source.slice(source.indexOf("let lastProbe"), source.indexOf("type ScanTiming")) + "\nprepareScanConnection", {
    URL, window, AbortController, performance: {now: () => now},
    resolveApiBaseUrl: () => base,
    fetch(url, options) {
      calls.push({url, options});
      return Promise.reject(new Error("offline"));
    },
  });
  return {prepare, calls, timers, advance: ms => { now += ms; }};
}

test("only a bounded health GET is sent during selection, even on repeated opens", async () => {
  const f = fixture();
  f.prepare();
  f.prepare();
  assert.equal(f.calls.length, 1);
  const {url, options} = f.calls[0];
  assert.equal(url.href, "https://api.example.org/health");
  assert.equal(options.method, "GET");
  assert.equal(options.body, undefined);
  assert.equal(options.headers, undefined);
  assert.equal(options.redirect, "error");
  assert.equal(options.referrerPolicy, "no-referrer");
  for (const abort of f.timers) abort();
  assert.ok(options.signal.aborted);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(f.timers.size, 0);
  f.advance(30000);
  f.prepare();
  assert.equal(f.calls.length, 2);
});

test("same origin needs no probe and the scan uploads the original independently", () => {
  const f = fixture("/api/v1");
  f.prepare();
  assert.equal(f.calls.length, 0);
  const scan = source.split("async function read")[1].split("const conflict")[0];
  assert.doesNotMatch(scan, /prepareScanConnection|lastProbe/);
  assert.ok(scan.includes('body.append("identity", payload)'));
  assert.ok(scan.includes("setPreview({details: data, file, timing:"));
  assert.ok(scan.includes("if (controller.signal.aborted) return;"));
  assert.ok(source.includes("onClick={prepareScanConnection}"));
});

test("preview compression preserves bytes and falls back for noisy, small or unsupported files", async () => {
  const code = source.slice(source.indexOf("async function previewPayload"), source.indexOf("type Details"))
    .replace("file: File", "file");
  const make = compressor => runInNewContext(code + "\npreviewPayload", {
    CompressionStream: compressor, Response, File,
  });
  const pack = make(CompressionStream);
  const file = new File([Buffer.alloc(400000, 123)], "example.jpg", {type: "image/jpeg"});
  const payload = await pack(file);
  assert.ok(payload.size < file.size);
  const {gunzipSync} = await import("node:zlib");
  assert.deepEqual(gunzipSync(Buffer.from(await payload.arrayBuffer())), Buffer.from(await file.arrayBuffer()));
  assert.equal(await make(undefined)(file), file);
  const {randomBytes} = await import("node:crypto");
  for (const item of [new File([randomBytes(300000)], "noise.jpg", {type: file.type}),
    new File(["a"], "tiny.jpg", {type: file.type}), new File([file], "sample.png", {type: "image/png"}),
    new File([Buffer.alloc(2200000)], "big.jpg", {type: file.type})]) {
    assert.equal(await pack(item), item);
  }
});

test("original upload starts directly unless the browser reports a slow link", () => {
  const code = source.slice(source.indexOf("function slowUploadLink"), source.indexOf("// Limit CPU"))
    .replace(/navigator as Navigator[^;]+;/, "navigator;");
  for (const [effectiveType, expected] of [["4g", false], ["3g", true], ["2g", true], [undefined, false]]) {
    const navigator = effectiveType ? {connection: {effectiveType}} : {};
    assert.equal(runInNewContext(code + "\nslowUploadLink()", {navigator}), expected);
  }
  assert.ok(source.includes("slowUploadLink() ? await previewPayload(file) : file"));
  assert.ok(source.includes("data-id-preview"));
});
