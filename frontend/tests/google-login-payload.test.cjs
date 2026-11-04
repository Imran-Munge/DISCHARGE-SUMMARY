import test from "node:test";
import assert from "node:assert/strict";
import { buildGoogleLoginPayload } from "../src/app/lib/google-login-payload.js";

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
