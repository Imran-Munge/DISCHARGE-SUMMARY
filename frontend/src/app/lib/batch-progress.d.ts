export type BatchProgressItem = {
  status: string;
  patient?: { name?: string; patient_code?: string };
  encounter?: { encounter_number?: string };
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
