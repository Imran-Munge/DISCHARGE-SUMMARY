export type BatchProgressItem = {
  id: string;
  status: string;
  patient: {
    id: string;
    name: string;
    patient_code: string;
  };
  encounter: {
    id: string;
    encounter_number: string;
    status: string;
  };
  attempt_count: number;
  max_attempts: number;
  last_error_code?: string | null;
  finalized_pdf_available: boolean;
  finalized_draft_version_id?: string | null;
};

export type BatchProgressRecord = {
  id: string;
  status: string;
  items: BatchProgressItem[];
};

export type BatchProgressSummary = {
  total: number;
  completed: number;
  processing: number;
  queued: number;
  failed: number;
  cancelled: number;
  percent: number;
  active: boolean;
  needsAttention: boolean;
};

export function summarizeBatch(batch: BatchProgressRecord): BatchProgressSummary;
export function matchesBatchFilter(
  batch: BatchProgressRecord,
  filter: string,
  query?: string
): boolean;
