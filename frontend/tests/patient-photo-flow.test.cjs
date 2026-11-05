const test = require("node:test");
const assert = require("node:assert/strict");
const {
  PatientPhotoUploadError,
  createPatientWithOptionalPhoto,
  uploadPatientPhoto,
} = require("../src/app/lib/patient-photo-flow.js");

const patient = { id: "patient-1", name: "Raja", photo_url: null };
const image = new Blob(["image"], { type: "image/png" });

function response(data, ok = true) {
  return {
    ok,
    json: async () => data,
    clone() { return { json: async () => data }; },
  };
}

test("patient creation without a photo sends only the normal create request", async () => {
  const calls = [];
  const created = await createPatientWithOptionalPhoto("https://api.example", {
    name: "Raja", phone: "+919876543210", email: null,
  }, null, async (url, init) => { calls.push({ url, init }); return response(patient); });

  assert.equal(created.id, patient.id);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, "https://api.example/v1/patients");
});

test("patient creation with a photo creates the patient before uploading the photo", async () => {
  const calls = [];
  const saved = { ...patient, photo_url: "/v1/patients/patient-1/photo" };
  const result = await createPatientWithOptionalPhoto("https://api.example", {
    name: "Raja", phone: "+919876543210", email: null,
  }, image, async (url, init) => {
    calls.push({ url, init });
    return response(calls.length === 1 ? patient : saved);
  });

  assert.equal(result.photo_url, saved.photo_url);
  assert.deepEqual(calls.map((call) => call.url), [
    "https://api.example/v1/patients",
    "https://api.example/v1/patients/patient-1/photo",
  ]);
  assert.equal(calls[1].init.method, "POST");
});

test("photo upload failure retains the created patient and retry does not create a duplicate", async () => {
  const initialCalls = [];
  await assert.rejects(
    createPatientWithOptionalPhoto("https://api.example", {
      name: "Raja", phone: "+919876543210", email: null,
    }, image, async (url) => {
      initialCalls.push(url);
      return initialCalls.length === 1
        ? response(patient)
        : response({ detail: "Private storage unavailable" }, false);
    }),
    (error) => error instanceof PatientPhotoUploadError
      && error.patient.id === patient.id
      && error.message === "Private storage unavailable",
  );

  const retryCalls = [];
  const saved = await uploadPatientPhoto("https://api.example", patient, image, async (url, init) => {
    retryCalls.push({ url, init });
    return response({ ...patient, photo_url: "/v1/patients/patient-1/photo" });
  });
  assert.equal(saved.photo_url, "/v1/patients/patient-1/photo");
  assert.equal(retryCalls.length, 1);
  assert.equal(retryCalls[0].url, "https://api.example/v1/patients/patient-1/photo");
  assert.equal(retryCalls[0].init.method, "POST");
  assert.deepEqual(initialCalls, [
    "https://api.example/v1/patients",
    "https://api.example/v1/patients/patient-1/photo",
  ]);
  assert.ok(retryCalls.every((call) => !call.url.endsWith("/v1/patients")), "retry must not create a patient");
});
