export type PatientPhotoRecord = {
  id: string;
  photo_url?: string | null;
};

export class PatientPhotoUploadError extends Error {
  patient: PatientPhotoRecord;
}

export function uploadPatientPhoto<T extends PatientPhotoRecord>(
  api: string,
  patient: T,
  photo: File,
  fetchImpl?: typeof fetch,
): Promise<T>;

export function createPatientWithOptionalPhoto<T extends PatientPhotoRecord>(
  api: string,
  payload: { name: string; phone: string; email: string | null },
  photo: File | null,
  fetchImpl?: typeof fetch,
): Promise<T>;
