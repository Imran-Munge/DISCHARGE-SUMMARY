export declare function isValidEncounterId(value: string): boolean;
export declare function assertPersistedDraft(result: any, encounterId: string): void;
export declare function isReviewablePersistedDraft(status: any, draft: any, encounterId: string): boolean;
export declare function finishSummary(options: { encounterId: string; save: () => Promise<any>; uploadsReady: any; process: (id: string) => Promise<any>; onState: (state: string) => void }): Promise<{ encounterId: string; result: any }>;
export declare function createFinishRunner(): (options: any) => Promise<any>;
export declare function processingTimeline(
  uploads: any[],
  finishState: string,
  response: any,
  pdfStatus: string,
  doctorReviewCompleted: boolean,
  canProceedToDoctorReview: boolean,
  pdfEligible: boolean,
  uploadScanData?: any,
  scanStageStatuses?: any
): Array<{ name: string; state: string; detail?: string }>;
export declare function formatSize(bytes: number): string;