const test = require("node:test");
const assert = require("node:assert/strict");
const { buildGoogleLoginPayload } = require("../src/app/lib/google-login-payload.js");

test("serializes Google invitation under the backend field name", () => {
  const payload = buildGoogleLoginPayload("synthetic-id-token", "challenge-id", "state-value", "invitation-value");
  assert.deepEqual(payload, {
    id_token: "synthetic-id-token",
    challenge_id: "challenge-id",
    state: "state-value",
    invitation_code: "invitation-value",
  });
});

test("omits invitation_code when no invitation is present", () => {
  assert.deepEqual(
    buildGoogleLoginPayload("synthetic-id-token", "challenge-id", "state-value"),
    { id_token: "synthetic-id-token", challenge_id: "challenge-id", state: "state-value" },
  );
});

test("Google login payload includes a supplied one-time bootstrap token", () => {
  assert.deepEqual(
    buildGoogleLoginPayload("verified-google-id-token", "challenge", "state-value-123456", undefined, "local-token"),
    {
      id_token: "verified-google-id-token",
      challenge_id: "challenge",
      state: "state-value-123456",
      platform_admin_bootstrap_token: "local-token",
    },
  );
});

test("Google login payload omits bootstrap token by default", () => {
  assert.deepEqual(
    buildGoogleLoginPayload("verified-google-id-token", "challenge", "state-value-123456"),
    { id_token: "verified-google-id-token", challenge_id: "challenge", state: "state-value-123456" },
  );
});
