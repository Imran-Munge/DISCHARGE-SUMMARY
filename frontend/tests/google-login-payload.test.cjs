const assert = require("node:assert/strict");
const test = require("node:test");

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
    {
      id_token: "synthetic-id-token",
      challenge_id: "challenge-id",
      state: "state-value",
    },
  );
});
