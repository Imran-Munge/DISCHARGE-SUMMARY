/* eslint-disable @typescript-eslint/no-require-imports */
const assert = require("node:assert/strict");
const test = require("node:test");

const { authNoticeKind, authNoticeRole } = require("../src/app/lib/auth-notice.js");

test("classifies authentication failures as errors", () => {
  assert.equal(authNoticeKind("Provider identity could not be verified"), "error");
  assert.equal(authNoticeKind("Hospital access requires an invitation"), "error");
  assert.equal(authNoticeKind("Passwords do not match"), "error");
  assert.equal(authNoticeKind("Authentication failed"), "error");
});

test("keeps successful and informational authentication notices distinct", () => {
  assert.equal(authNoticeKind("Signed in to your workspace."), "success");
  assert.equal(authNoticeKind("Password reset successfully. Your new session is active."), "success");
  assert.equal(authNoticeKind("Enter the 6-digit code sent to your phone."), "info");
  assert.equal(authNoticeKind("Hospital created. Copy the invitation link/code below to send manually; no email was sent."), "success");
  assert.equal(authNoticeKind("Invitation created. Copy the invitation link/code to send manually; no email was sent."), "success");
  assert.equal(authNoticeRole("Unable to reach the server. Check your connection and try again."), "alert");
  assert.equal(authNoticeRole("Invitation created. Copy the invitation link/code to send manually."), "status");
});
