"use client";

import { Icon } from "@/app/lib/Icon";
import { SourceReferencesDisclosure, StructuredSectionContent, ValidationFindingsPanel, formatSectionTitle } from "@/app/lib/draft-presentation";
import type { AiSummaryResponse, DraftDetails } from "../types";

interface Step4DoctorApprovalProps {
  encounter: { id: string; patient: { name: string; patient_code: string } } | null;
  step: number;
  setStep: (step: number) => void;
  busy: boolean;
  aiResponse: {
    draft?: {
      sections: Record<string, { text: string; source_references: string[]; missing_information: string[]; conflicts: string[] }>;
      requires_clinician_review: boolean;
    };
    validation_issues: Array<{ severity: string; field: string; description: string; source_references: string[]; section: string | null }>;
  } | null;
  draftDetails: DraftDetails | null;
  setDraftDetails: React.Dispatch<React.SetStateAction<DraftDetails | null>>;
  editSectionKey: string | null;
  setEditSectionKey: React.Dispatch<React.SetStateAction<string | null>>;
  editText: string;
  setEditText: React.Dispatch<React.SetStateAction<string>>;
  isSavingSection: boolean;
  sectionSaveState: "idle" | "saving" | "saved" | "failed";
  sectionSaveKey: string | null;
  startSectionEdit: (sectionKey: string, text: string) => void;
  notice: string;
  setNotice: React.Dispatch<React.SetStateAction<string>>;
  saveDraft: () => Promise<void>;
  isSavingDraft: boolean;
  editSection: (sectionKey: string, text: string) => Promise<void>;
  finalizeAndGeneratePdf: () => Promise<void>;
}

export function Step4DoctorApproval({
  encounter,
  step,
  setStep,
  busy,
  aiResponse,
  draftDetails,
  editSectionKey,
  setEditSectionKey,
  editText,
  setEditText,
  isSavingSection,
  sectionSaveState,
  sectionSaveKey,
  startSectionEdit,
  notice,
  setNotice,
  saveDraft,
  isSavingDraft,
  editSection,
  finalizeAndGeneratePdf,
}: Step4DoctorApprovalProps) {
  if (step !== 4 || !encounter) return null;

  const sections = aiResponse?.draft ? Object.entries(aiResponse.draft.sections) : [];

  return (
    <div>
      <header className="summary-panel-header">
        <div className="summary-panel-title">
          <p className="summary-panel-eyebrow eyebrow">STEP 4 · DOCTOR APPROVAL</p>
          <h2>Review and approve discharge summary</h2>
        </div>
      </header>
      <div className="summary-panel-body">
        {/* Show generated draft if available */}
        {aiResponse?.draft ? (
          <div className="doctor-approval-section">
            <span className="doctor-approval-eyebrow">Generated Draft Summary</span>
            <p className="doctor-approval-intro">
              The AI-generated draft is ready for your review. Please verify all clinical facts,
              medications, and instructions against the source record.
            </p>
            <ValidationFindingsPanel
              issues={aiResponse.validation_issues}
              title="Clinical attention flags:"
              subtitle="These findings do not prevent review. Edit the draft to resolve them where supported by the source record."
            />
            <div className="summary-panel">
              <header className="summary-panel-title">
                <p className="summary-panel-eyebrow eyebrow">DRAFT SECTIONS</p>
                <h2>Review and Edit</h2>
              </header>
              <div className="summary-panel-body">
                {sections.length === 0 && (
                  <p className="summary-empty-sections">No draft sections available.</p>
                )}
                {sections.map(([sectionKey, section]) => (
                  <article key={sectionKey} className="draft-section-card">
                    <div className="draft-section-header">
                      <h3 className="draft-section-title">{formatSectionTitle(sectionKey)}</h3>
                      <div className="draft-section-actions">
                        {editSectionKey === sectionKey ? (
                          <>
                            <button className="secondary-button" type="button" onClick={() => void editSection(sectionKey, editText)} disabled={busy || isSavingSection}>
                              {isSavingSection ? "Saving…" : "Save"}
                            </button>
                            <button className="secondary-button outline" type="button" onClick={() => { setEditSectionKey(null); setEditText(""); }} disabled={isSavingSection}>
                              Cancel
                            </button>
                          </>
                        ) : (
                          <button className="secondary-button" type="button" onClick={() => startSectionEdit(sectionKey, section.text)} disabled={
                            busy ||
                            isSavingSection ||
                            Boolean(editSectionKey) ||
                            draftDetails?.summary_status === "approved" ||
                            draftDetails?.summary_status === "finalized"
                          }>
                            Edit
                          </button>
                        )}
                      </div>
                    </div>
                    <div className="draft-section-body">
                      {editSectionKey === sectionKey ? (
                        <textarea
                          className="draft-section-edit"
                          value={editText}
                          onChange={(e) => setEditText(e.target.value)}
                          rows={6}
                          disabled={busy || isSavingSection}
                          placeholder="Section text…"
                        />
                      ) : (
                        <div className="draft-section-text">
                          <StructuredSectionContent sectionKey={sectionKey} text={section.text} />
                        </div>
                      )}
                      {section.missing_information.length > 0 && (
                        <div className="draft-section-missing">
                          <strong>Missing:</strong> {section.missing_information.join(", ")}
                        </div>
                      )}
                      {section.conflicts.length > 0 && (
                        <div className="draft-section-conflicts">
                          <strong>Conflicts:</strong> {section.conflicts.join(", ")}
                        </div>
                      )}
                      <SourceReferencesDisclosure sourceReferences={section.source_references} />
                      {sectionSaveKey === sectionKey && sectionSaveState === "saved" && (
                        <p className="intake-feedback" role="status">Saved to the reviewed draft.</p>
                      )}
                      {sectionSaveKey === sectionKey && sectionSaveState === "failed" && (
                        <p className="intake-feedback intake-feedback-error" role="alert">
                          Save failed. Your editor text is still here; retry or cancel before continuing.
                        </p>
                      )}
                    </div>
                  </article>
                ))}
              </div>
            </div>
            <div className="create-actions">
              {draftDetails && (
                <div className="doctor-approval-actions">
                  <p>Doctor Decision</p>
                  {editSectionKey && (
                    <p className="intake-feedback" role="status">
                      Save or cancel the active section edit before finalizing.
                    </p>
                  )}
                  <div className="decision-buttons">
                    <button
                      className="secondary-button"
                      type="button"
                      onClick={() => void saveDraft()}
                      disabled={
                        busy ||
                        isSavingDraft ||
                        Boolean(editSectionKey) ||
                        draftDetails.summary_status === "approved" ||
                        draftDetails.summary_status === "finalized"
                      }
                    >
                      <span className="doctor-approval-button-label">
                        {isSavingDraft ? "Saving…" : "Save as Draft"}
                      </span>
                    </button>
                    <button
                      className="primary-button approve-button"
                      type="button"
                      onClick={() => void finalizeAndGeneratePdf()}
                      disabled={busy || isSavingSection || Boolean(editSectionKey)}
                    >
                      <Icon name="check" size={16} />
                      <span className="doctor-approval-button-label">
                        {busy ? "Finalizing & Generating PDF…" : "Finalize and Generate PDF"}
                      </span>
                    </button>
                    <button
                      className="secondary-button doctor-approval-back-button"
                      type="button"
                      onClick={() => setStep(3)}
                      disabled={busy}
                    >
                      <span className="doctor-approval-button-label">Back to Summary Generation</span>
                    </button>
                  </div>
                </div>
              )}
              {!draftDetails || draftDetails.summary_status !== "draft" && draftDetails.summary_status !== "approved" && draftDetails.summary_status !== "finalized" && (
                <button
                  className="primary-button"
                  type="button"
                  onClick={() => void finalizeAndGeneratePdf()}
                  disabled={busy || isSavingSection || Boolean(editSectionKey)}
                >
                  {busy ? "Processing…" : "Finalize and Generate PDF"}
                  <Icon name="check" size={16} />
                </button>
              )}
            </div>
          </div>
        ) : (
          <div className="intake-feedback">
            No generated draft available. The AI processing may still be running or the draft could not be persisted.
          </div>
        )}
        {notice && <div className="intake-feedback" role="status">{notice}</div>}
      </div>
    </div>
  );
}
