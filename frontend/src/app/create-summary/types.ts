export type Patient = {
  id: string;
  patient_code: string;
  name: string;
  phone: string;
  email: string | null;
  photo_url?: string | null;
};

export type Encounter = {
  id: string;
  tenant_id: string;
  encounter_number: string;
  patient: Patient;
  summary?: { id: string; status: string } | null;
  admission_date?: string | null;
  discharge_date?: string | null;
};

export type StoredUpload = {
  upload_id: string;
  original_filename: string;
  content_type: string;
  expected_bytes: number;
  status: string;
  scan_job_status: "queued" | "running" | "clean" | "rejected" | "failed" | null;
  scan_attempt_count?: number | null;
  scan_max_attempts?: number | null;
  scan_error_code?: string | null;
  processing_eligible: boolean;
};

export type FileKind = "document" | "photo";
export type FileItem = {
  id: string;
  file: File;
  kind: FileKind;
  state: "ready" | "uploading" | "uploaded" | "failed";
  progress: number;
  uploadId?: string;
  error?: string;
  previewUrl?: string;
};

export type AiSummaryResponse = {
  encounter_id?: string;
  execution_id?: string | null;
  status?: "success" | "partial" | "empty" | "error";
  draft?: {
    sections: Record<string, { text: string; source_references: string[]; missing_information: string[]; conflicts: string[] }>;
    requires_clinician_review: boolean;
  };
  validation_issues: Array<{ severity: string; field: string; description: string; source_references: string[]; section: string | null }>;
  validation_can_proceed_to_review?: boolean;
  warnings: string[];
  errors: string[];
  stage_statuses?: Record<string, string>;
  provider_modes?: Record<string, string>;
  draft_version_id?: string;
};

export type PipelineStatus = {
  encounter_id?: string;
  overall_status?: "success" | "partial" | "empty" | "error" | "queued" | "running" | "not_started";
  draft_exists: boolean;
  job_status: "queued" | "running" | "completed" | "failed" | "cancelled" | null;
  execution_id?: string | null;
  draft_version_id?: string | null;
  draft_version_number?: number | null;
  draft_status?: "draft" | "in_review" | "approved" | "superseded" | "finalized" | null;
  doctor_review_completed: boolean;
  can_proceed_to_doctor_review: boolean;
  errors: string[];
  validation_issues?: AiSummaryResponse["validation_issues"];
  validation_can_proceed_to_review?: boolean;
  warnings?: string[];
  stage_statuses?: Record<string, string>;
  provider_modes?: Record<string, string>;
  can_finalize?: boolean;
  pdf_eligible?: boolean;
};

export type DraftDetails = {
  encounter_id?: string;
  draft_version_id?: string;
  execution_id?: string | null;
  version_number?: number;
  content_revision: number;
  sections?: NonNullable<AiSummaryResponse["draft"]>["sections"];
  validation_issues?: AiSummaryResponse["validation_issues"];
  warnings?: string[];
  missing_information?: string[];
  conflicts?: string[];
  requires_clinician_review?: boolean;
  normalized_status?: string;
  has_clinical_data?: boolean;
  normalization_available?: boolean;
  source_references?: string[];
  errors?: string[];
  encounter?: Encounter;
  summary_status: string;
};

export type FinishState = "idle" | "awaiting_scan" | "scan_complete" | "processing_accepted" | "processing" | "completed" | "review" | "failed";
export type PdfStatus = "idle" | "generating" | "ready" | "failed";
export type SummaryGenerationState = "pending" | "in_progress" | "completed" | "failed";
