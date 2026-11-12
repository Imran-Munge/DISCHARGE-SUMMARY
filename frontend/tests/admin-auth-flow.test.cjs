/* eslint-disable @typescript-eslint/no-require-imports */
const assert = require("node:assert/strict");
const test = require("node:test");

const { ADMIN_SIGN_IN_HREF, postLoginDestination } = require("../src/app/lib/admin-auth-flow.js");

test("unauthenticated admin CTA sends the user to login with a platform return path", () => {
  assert.equal(ADMIN_SIGN_IN_HREF, "/login?next=%2Fplatform");
});

test("only a platform admin returns to the platform route after login", () => {
  assert.equal(postLoginDestination("/platform", true), "/platform");
  assert.equal(postLoginDestination("/platform", false), "/");
  assert.equal(postLoginDestination("https://attacker.invalid", true), "/");
  assert.equal(postLoginDestination(null, true), "/");
});
