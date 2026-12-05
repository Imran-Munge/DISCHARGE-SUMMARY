export function createPdfPreview(file: File, urlApi?: Pick<typeof URL, "createObjectURL">): string | undefined;
export function createImagePreview(file: File, urlApi?: Pick<typeof URL, "createObjectURL">): string | undefined;
export function revokeDocumentPreview(item: { previewUrl?: string }, urlApi?: Pick<typeof URL, "revokeObjectURL">): void;
export function replacePdfPreview(item: { previewUrl?: string }, file: File, urlApi?: Pick<typeof URL, "createObjectURL" | "revokeObjectURL">): string | undefined;
export function replaceDocumentSelection<T extends { kind: string }>(items: T[], selected: T): T[];
export function removeDocumentSelection<T extends { id: string }>(items: T[], id: string): T[];
export function ensureDocumentCanBeReplaced(item: { state: string; uploadId?: string } | undefined, deleteReservation: (id: string) => Promise<void>): Promise<void>;
type UploadValidationRecord = {
  upload_id: string;
  status: string;
  processing_eligible: boolean;
  scan_job_status: "queued" | "running" | "clean" | "rejected" | "failed" | null;
  scan_attempt_count?: number | null;
  scan_max_attempts?: number | null;
  scan_error_code?: string | null;
};
export const UPLOAD_VALIDATION_MAX_POLLS: number;
export function pendingUploadValidationIds(uploads: UploadValidationRecord[], expectedUploadIds?: string[]): string[];
export function shouldRefreshUploadValidation(uploads: UploadValidationRecord[], expectedUploadIds?: string[]): boolean;
export function shouldContinueUploadValidationPolling(uploads: UploadValidationRecord[], expectedUploadIds: string[], pollCount: number): boolean;
export function uploadValidationDetails(upload: UploadValidationRecord): string;
export function requestUploadScanRetry(options: {
  tenantId: string;
  uploadId: string;
  api: (path: string, init?: RequestInit) => Promise<unknown>;
}): Promise<unknown>;
export function uploadDocumentFile(options: {
  item: { uploadId?: string; file: File; contentType: string; checksum: string; apiBase: string };
  tenantId: string;
  encounterId: string;
  batchId?: string;
  batchItemId?: string;
  api: (path: string, init?: RequestInit) => Promise<unknown>;
  fetcher?: typeof fetch;
  xhrFactory?: () => XMLHttpRequest;
  onUploadId: (id: string) => void;
  onProgress: (progress: number) => void;
  onUnauthorized?: () => void;
}): Promise<string>;
