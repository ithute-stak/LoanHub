import {test} from "node:test";
import assert from "node:assert/strict";
import { afterRegisterPaint, registerPainted } from "../lib/register-startup.ts";

test("register gives client reads priority without losing notifications", () => {
  const timers = new Map();
  const previous = globalThis.window;
  globalThis.window = Object.assign(new EventTarget(), {
    location: { pathname: "/company/clients" },
    setTimeout: (fn, delay) => { timers.set(fn, delay); return fn; },
    clearTimeout: fn => timers.delete(fn),
  });
  try {
    let calls = 0;
    const start = () => calls++;
    const cancel = afterRegisterPaint(start);
    cancel();
    assert.equal(timers.size, 0);
    afterRegisterPaint(start);
    assert.equal(calls, 0);
    const [fallback, ms] = [...timers.entries()][0];
    assert.ok(ms > 0 && ms < 2000);
    fallback();
    assert.equal(calls, 1);
    afterRegisterPaint(start);
    registerPainted();
    registerPainted();
    assert.equal(calls, 2);
    assert.equal(timers.size, 0);
    afterRegisterPaint(start);
    assert.deepEqual([...timers.values()], [0]);
  } finally {
    if (previous === undefined) delete globalThis.window;
    else globalThis.window = previous;
  }
});
