/* eslint-disable @typescript-eslint/no-require-imports */
const assert = require("node:assert/strict");
const test = require("node:test");
const fs = require("node:fs");
const path = require("node:path");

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

test("user login gives developer contact guidance without password recovery navigation", () => {
  const source = fs.readFileSync(path.join(__dirname, "../src/app/login/page.tsx"), "utf8");
  assert.match(source, /Forgot your password\? Contact the developers\./);
  assert.doesNotMatch(source, /<Link href="\/forgot-password">Forgot password\?<\/Link>/);
  assert.match(source, /ds-admin-auth/);
});

test("workspace admin password management is workspace and account scoped", () => {
  const source = fs.readFileSync(path.join(__dirname, "../src/app/admin/page.tsx"), "utf8");
  assert.match(source, /Change password/);
  assert.match(source, /admin-accounts`\)/);
  assert.match(source, /passwords do not match/i);
  assert.match(source, /type=\{showNewPassword \? "text" : "password"\}/);
});
