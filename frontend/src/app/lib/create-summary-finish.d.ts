import type { AiSummaryResponse, DraftDetails, PipelineStatus, StoredUpload } from "../create-summary/types";

type FinishOptions = {
  encounterId: string;
  save: () => Promise<{ id?: string } | null | undefined>;
  uploadsReady: boolean | ((encounterId: string) => boolean | Promise<boolean>);
  process: (id: string) => Promise<AiSummaryResponse>;
  onState: (state: string) => void;
};

export declare function isValidEncounterId(value: string): boolean;
export declare function assertPersistedDraft(result: unknown, encounterId: string): void;
export declare function isReviewablePersistedDraft(
  status: PipelineStatus | null | undefined,
  draft: DraftDetails | null | undefined,
  encounterId: string,
): boolean;
export declare function finishSummary(
  options: FinishOptions,
): Promise<{ encounterId: string; result: AiSummaryResponse }>;
export declare function createFinishRunner(): (
  options: FinishOptions,
) => Promise<{ encounterId: string; result: AiSummaryResponse } | null>;
export declare function processingTimeline(
  uploads: StoredUpload[],
  finishState: string,
  response: AiSummaryResponse | null,
  pdfStatus: string,
  doctorReviewCompleted: boolean,
  canProceedToDoctorReview: boolean,
  pdfEligible: boolean,
  uploadScanData?: unknown,
  scanStageStatuses?: Record<string, string>
): Array<{ name: string; state: string; detail?: string }>;
export declare function formatSize(bytes: number): string;