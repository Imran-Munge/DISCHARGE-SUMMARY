export function isValidEncounterId(value: unknown): value is string;
export function assertPersistedDraft(result: unknown, encounterId: string): void;
export function isReviewablePersistedDraft(status: unknown, draft: unknown, encounterId: string): boolean;
export function createFinishRunner(): (options: {
  encounterId: string;
  save: () => Promise<{ id: string }>;
  uploadsReady: boolean | ((encounterId: string) => Promise<boolean>);
  process: (encounterId: string) => Promise<unknown>;
  onState: (state: "saving" | "starting" | "processing" | "completed") => void;
}) => Promise<{ encounterId: string; result: unknown } | null>;
export function processingTimeline(uploads: Array<{
  status: string;
  scan_job_status?: string | null;
  scan_error_code?: string | null;
}>, finishState: string, response: unknown, pdfStatus?: string, doctorReviewCompleted?: boolean, canProceedToDoctorReview?: boolean, pdfEligible?: boolean): Array<{
  name: string;
  state: "Waiting" | "Processing" | "Completed" | "Blocked" | "Failed";
  detail?: string;
}>;
