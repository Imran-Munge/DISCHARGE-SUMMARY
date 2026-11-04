const test = require("node:test");
const assert = require("node:assert/strict");
const { buildGoogleLoginPayload } = require("../src/app/lib/google-login-payload.js");

test("Google owner login sends only the verified ID token and challenge", () => {
  assert.deepEqual(
    buildGoogleLoginPayload("verified-google-id-token", "challenge-id", "state-value-123456"),
    {
      id_token: "verified-google-id-token",
      challenge_id: "challenge-id",
      state: "state-value-123456",
    },
  );
});
