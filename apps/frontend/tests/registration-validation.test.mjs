import test from "node:test";
import assert from "node:assert/strict";
import {
  hasLetters, incomeErrors, pastBirthDate, registrationPhoneKey,
  validDocumentNumber, validRegistrationEmail,
} from "../lib/registration-validation.ts";

test("personal details and Maseru calendar boundaries", () => {
  const now = new Date("2026-12-27T22:30:00Z");
  for (const value of ["", "2026-12-28", "2030-01-01", "2026-02-29"]) assert.ok(!pastBirthDate(value, now));
  assert.ok(pastBirthDate("2026-12-27", now));
  assert.ok(hasLetters("’Mè") && !hasLetters("---"));
  assert.ok(validRegistrationEmail("test@example.co.ls") && validRegistrationEmail(""));
  for (const value of ["bad@", "x@y", "a..b@c.test"]) assert.ok(!validRegistrationEmail(value));
});

test("both identity types retain leading zeros", () => {
  assert.ok(validDocumentNumber("012345678901", "national_id"));
  assert.ok(validDocumentNumber("P01234", "passport"));
  assert.ok(!validDocumentNumber("X", "passport"));
  for (const value of ["1234567", "12345/678", "00000000"]) assert.ok(!validDocumentNumber(value, "national_id"));
});

test("compare borrower and next of kin across formatting", () => {
  for (const value of ["INVALIDX", "00000000", "+26600000000", "++26650000000"]) assert.equal(registrationPhoneKey(value), null);
  for (const value of ["+266 (5000) 0000", "26650000000", "5000-0000"]) assert.equal(registrationPhoneKey(value), "50000000");
  assert.notEqual(registrationPhoneKey("+26650000001"), "50000000");
});

test("income precision, required fields and optional day bounds", () => {
  for (const status of ["employed", "pensioner", "self_employed"]) {
    for (const value of [null, 0, -1, NaN, Infinity, 1e13, 0.001]) assert.ok(incomeErrors(status, value, 1).length);
    for (const day of [null, 0, 32, 1.1]) assert.ok(incomeErrors(status, 500, day).length);
    assert.deepEqual(incomeErrors(status, 0.01, 31), []);
  }
  assert.deepEqual(incomeErrors("student", null, null), []);
  assert.ok(incomeErrors("unemployed", 0, 32).length);
});
