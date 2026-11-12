/* eslint-disable @typescript-eslint/no-require-imports */
const assert = require("node:assert/strict");
const test = require("node:test");

const {
  invitationActivationUrl,
  invitationAcceptPayload,
  invitationCreatePayload,
  invitationShareMessage,
  organizationOnboardingPayload,
} = require("../src/app/lib/invitation-flow.js");
const { apiErrorMessage } = require("../src/app/lib/api-error.js");

test("team invite payload sends the selected email and allowed hospital role", () => {
  assert.deepEqual(invitationCreatePayload(" doctor@example.invalid ", "doctor"), {
    email: "doctor@example.invalid",
    role: "doctor",
  });
});

test("acceptance payload sends the invited email, code, and password", () => {
  assert.deepEqual(invitationAcceptPayload(" doctor@example.invalid ", "123456", "passphrase-long"), {
    email: "doctor@example.invalid",
    pin: "123456",
    password: "passphrase-long",
  });

  test("organization onboarding payload includes the tenant name without a password", () => {
    assert.deepEqual(organizationOnboardingPayload(" admin@example.invalid ", "123456", " Northside Hospital "), {
      email: "admin@example.invalid",
      pin: "123456",
      organization_name: "Northside Hospital",
    });
  });
});

test("copied invitation uses the activation route and includes its code", () => {
  const url = invitationActivationUrl("http://localhost:3000", "first+admin@example.invalid");
  assert.equal(url, "http://localhost:3000/activate?email=first%2Badmin%40example.invalid");
  assert.equal(invitationShareMessage(url, "123456"), `Open ${url} and activate using invitation code 123456.`);
});

test("API errors show safe backend details with a generic fallback", async () => {
  const detailed = new Response(JSON.stringify({ detail: "Invitation PIN is invalid or expired" }), { status: 401 });
  assert.equal(await apiErrorMessage(detailed, "Request failed"), "Invitation PIN is invalid or expired");
  const malformed = new Response("not-json", { status: 500 });
  assert.equal(await apiErrorMessage(malformed, "Request failed"), "Request failed");
});
