"use client";

import { Icon } from "@/app/lib/Icon";
import type { PdfStatus } from "../types";

interface Step5DownloadPDFProps {
  encounter: { id: string; patient: { name: string; patient_code: string } } | null;
  step: number;
  setStep: (step: number) => void;
  busy: boolean;
  pipelineStatus: {
    doctor_review_completed: boolean;
    can_proceed_to_doctor_review: boolean;
  } | null;
  pdfStatus: PdfStatus;
  setPdfStatus: React.Dispatch<React.SetStateAction<PdfStatus>>;
  pdfUrl: string | null;
  setPdfUrl: React.Dispatch<React.SetStateAction<string | null>>;
  aiResponse: {
    draft_version_id: string;
  } | null;
  runPdfGeneration: (draftVersionId: string) => Promise<boolean>;
  downloadPDF: () => Promise<void>;
  downloadWord: () => Promise<void>;
}

export function Step5DownloadPDF({
  encounter,
  step,
  setStep,
  busy,
  pipelineStatus,
  pdfStatus,
  setPdfStatus,
  pdfUrl,
  setPdfUrl,
  aiResponse,
  runPdfGeneration,
  downloadPDF,
  downloadWord,
}: Step5DownloadPDFProps) {
  if (step !== 5 || !encounter) return null;

  const pdfReady = pdfStatus === "ready" && pdfUrl !== null;

  return (
    <div>
      <header className="summary-panel-header">
        <div className="summary-panel-title">
          <p className="summary-panel-eyebrow eyebrow">STEP 5 · DOWNLOAD PDF</p>
          <h2>Download discharge summary</h2>
        </div>
        <span className="summary-panel-patient-tag">{encounter.patient.name}</span>
      </header>
      <div className="summary-panel-body">
        <div className="summary-generation-notice">
          <Icon name="shield-check" size={20} />
          <div>
            <strong>Discharge summary approved</strong>
            <p>The discharge summary has been reviewed and approved. Download the PDF or Word document below.</p>
          </div>
        </div>
        <div className="create-actions">
          {pdfReady ? (
            <>
              <button className="primary-button" type="button" onClick={downloadPDF} disabled={busy}>
                <Icon name="file-text" size={16} /> Download PDF
              </button>
              <button className="secondary-button" type="button" onClick={() => void downloadWord()} disabled={busy}>
                <Icon name="file-text" size={16} /> Download Word
              </button>
            </>
          ) : (
            <button
              className="primary-button"
              type="button"
              onClick={() => void runPdfGeneration(aiResponse?.draft_version_id || "")}
              disabled={busy}
            >
              {pdfStatus === "generating" ? "Generating PDF…" : "Generate PDF"}
              <Icon name="file-plus" size={16} />
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
