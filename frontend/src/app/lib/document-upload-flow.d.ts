export function createPdfPreview(file: File, urlApi?: Pick<typeof URL, "createObjectURL">): string | undefined;
export function createImagePreview(file: File, urlApi?: Pick<typeof URL, "createObjectURL">): string | undefined;
export function revokeDocumentPreview(item: { previewUrl?: string }, urlApi?: Pick<typeof URL, "revokeObjectURL">): void;
export function replacePdfPreview(item: { previewUrl?: string }, file: File, urlApi?: Pick<typeof URL, "createObjectURL" | "revokeObjectURL">): string | undefined;
export function replaceDocumentSelection<T extends { kind: string }>(items: T[], selected: T): T[];
export function removeDocumentSelection<T extends { id: string }>(items: T[], id: string): T[];
export function ensureDocumentCanBeReplaced(item: { state: string; uploadId?: string } | undefined, deleteReservation: (id: string) => Promise<void>): Promise<void>;
export function uploadDocumentFile(options: {
  item: { uploadId?: string; file: File; contentType: string; checksum: string; apiBase: string };
  tenantId: string;
  encounterId: string;
  api: (path: string, init?: RequestInit) => Promise<unknown>;
  fetcher?: typeof fetch;
  xhrFactory?: () => XMLHttpRequest;
  onUploadId: (id: string) => void;
  onProgress: (progress: number) => void;
  onUnauthorized?: () => void;
}): Promise<string>;
