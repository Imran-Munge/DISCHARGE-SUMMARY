export type DoctorReviewCheckpointData = {
  encounter_id: string;
  normalized_status: string;
  has_clinical_data: boolean;
  normalization_available: boolean;
  source_references: string[];
  warnings: string[];
  errors: string[];
};

export type SaveDraftCheckpointResult =
  | {
      ok: true;
      unauthorized: false;
      checkpoint: DoctorReviewCheckpointData;
      message: string;
    }
  | {
      ok: false;
      unauthorized: boolean;
      message: string;
    };

export function saveDraftCheckpoint(options: {
  apiBase: string;
  encounterId: string;
  fetchFn?: typeof fetch;
  onUnauthorized?: () => void;
}): Promise<SaveDraftCheckpointResult>;
