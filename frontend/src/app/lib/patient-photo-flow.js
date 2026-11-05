async function errorMessage(response, fallback) {
  const body = await response.clone().json().catch(() => null);
  const detail = body?.detail;
  if (typeof detail === "string") return detail;
  if (typeof detail?.message === "string") return detail.message;
  if (Array.isArray(detail)) {
    const messages = detail.map((item) => item?.message || item?.msg).filter(Boolean);
    if (messages.length) return messages.join(" ");
  }
  return fallback;
}

class PatientPhotoUploadError extends Error {
  constructor(patient, message) {
    super(message);
    this.name = "PatientPhotoUploadError";
    this.patient = patient;
  }
}

async function uploadPatientPhoto(api, patient, photo, fetchImpl = fetch) {
  const body = new FormData();
  body.append("photo", photo);
  const response = await fetchImpl(`${api}/v1/patients/${patient.id}/photo`, {
    method: "POST", credentials: "include", cache: "no-store", body,
  });
  if (!response.ok) throw new Error(await errorMessage(response, "Patient photo could not be saved."));
  return response.json();
}

async function createPatientWithOptionalPhoto(api, payload, photo, fetchImpl = fetch) {
  const response = await fetchImpl(`${api}/v1/patients`, {
    method: "POST", credentials: "include", cache: "no-store",
    headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
  });
  const patient = await response.json().catch(() => null);
  if (!response.ok) throw new Error(await errorMessage(response, "Patient could not be created."));
  if (!patient || typeof patient.id !== "string") {
    throw new Error("The server returned an unexpected response. Please refresh and try again.");
  }
  if (!photo) return patient;
  try {
    return await uploadPatientPhoto(api, patient, photo, fetchImpl);
  } catch (error) {
    throw new PatientPhotoUploadError(
      patient,
      error instanceof Error ? error.message : "Patient photo could not be saved.",
    );
  }
}

module.exports = { PatientPhotoUploadError, createPatientWithOptionalPhoto, uploadPatientPhoto };
