"use client";

import {
  useCallback, useEffect, useState, useRef,
} from "react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { Icon } from "../../lib/Icon";
import { WorkspaceHeader } from "../../lib/WorkspaceHeader";
import { ToastProvider, useToast } from "../../lib/Toast";
import { authApi } from "../../lib/auth-api";
import {
  SourceReferencesDisclosure,
  StructuredSectionContent,
  ValidationFindingsPanel,
  formatSectionTitle,
} from "../../lib/draft-presentation";

const API = (process.env.NEXT_PUBLIC_API_BASE_URL || "http://127.0.0.1:8000").replace(/\/$/, "");

type ValidationIssue = {
  severity: string;
  field: string;
  description: string;
  source_references: string[];
  section: string | null;
};

type DraftSection = {
  section_key: string;
  text: string;
  source_references: string[];
  missing_information: string[];
  conflicts: string[];
};

type DraftDetails = {
  encounter_id: string;
  draft_version_id: string;
  execution_id: string | null;
  summary_status: string;
  version_number: number;
  content_revision: number;
  sections: Record<string, DraftSection>;
  validation_issues: ValidationIssue[];
  missing_information: string[];
  conflicts: string[];
  requires_clinician_review: boolean;
};

type CurrentUserMembership = { tenant_id: string; tenant_name: string; role: string };

function ReviewPageInner() {
  const router = useRouter();
  const { addToast } = useToast();
  const params = useParams<{ encounter_id: string }>();
  const encounterId = params.encounter_id;
  const [draft, setDraft] = useState<DraftDetails | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [pdfStatus, setPdfStatus] = useState<"idle" | "generating" | "ready" | "failed">("idle");
  const [pdfUrl, setPdfUrl] = useState<string | null>(null);
  const [editSectionKey, setEditSectionKey] = useState<string | null>(null);
  const [editText, setEditText] = useState("");
  const [confirmDecision, setConfirmDecision] = useState<"reject" | "request_changes" | null>(null);
  const [currentUser, setCurrentUser] = useState<{ memberships: CurrentUserMembership[] } | null>(null);
  const [reviewStarting, setReviewStarting] = useState(false);
  const [reviewReady, setReviewReady] = useState(false);
  const [reviewError, setReviewError] = useState<string | null>(null);
  const [reviewRetry, setReviewRetry] = useState(0);
  const [decisionComplete, setDecisionComplete] = useState(false);
  const [lastDecision, setLastDecision] = useState<"approved" | "rejected" | "requested_changes" | null>(null);
  const reviewReadyRef = useRef(false);
  const reviewErrorRef = useRef<string | null>(null);
  const sectionSaveInFlightRef = useRef(false);
  const decisionInFlightRef = useRef(false);

  const showSuccessToast = useCallback((message: string) => addToast(message, "success"), [addToast]);
  const showErrorToast = useCallback((message: string) => addToast(message, "error"), [addToast]);

  const isDoctor = currentUser?.memberships.some((m) => m.role === "doctor") ?? false;

  const reviewQuery = (value: DraftDetails) => {
    const query = new URLSearchParams();
    query.set("draft_version_id", value.draft_version_id);
    if (value.execution_id) query.set("execution_id", value.execution_id);
    return `?${query.toString()}`;
  };

  useEffect(() => {
    const redirectToLogin = () => router.push("/login");
    window.addEventListener("summary-auth-required", redirectToLogin);
    return () => window.removeEventListener("summary-auth-required", redirectToLogin);
  }, [router]);

  useEffect(() => {
    let cancelled = false;
    async function loadCurrentUser() {
      try {
        const user = await authApi.me();
        if (!cancelled) setCurrentUser(user);
      } catch {
        // Non-fatal: role-based gating will simply hide doctor actions.
      }
    }
    void loadCurrentUser();
    return () => { cancelled = true; };
  }, []);

  useEffect(() => {
    let cancelled = false;
    async function loadDraft() {
      setLoading(true);
      setLoadError(null);
      try {
        const searchParams = new URLSearchParams(window.location.search);
        const executionId = searchParams.get("execution_id");
        const draftVersionId = searchParams.get("draft_version_id");
        const draftQuery = new URLSearchParams();
        if (draftVersionId) draftQuery.set("draft_version_id", draftVersionId);
        if (executionId) draftQuery.set("execution_id", executionId);
        const data = await requestJson<DraftDetails>(
          `/v1/encounters/${encounterId}/draft${draftQuery.toString() ? `?${draftQuery.toString()}` : ""}`
        );
        if (
          data.encounter_id !== encounterId ||
          (executionId && data.execution_id !== executionId) ||
          (draftVersionId && data.draft_version_id !== draftVersionId)
        ) {
          throw new Error("The server returned a draft for a different encounter or processing run.");
        }
        if (!data.draft_version_id || !Object.values(data.sections || {}).some((section) => section.text.trim())) {
          throw new Error("This encounter has no reviewable persisted draft.");
        }
        if (cancelled) return;
        setDraft(data);
      } catch (error) {
        if (!cancelled) {
          const message = error instanceof Error ? error.message : "Unable to load draft.";
          setLoadError(message);
          showErrorToast(message);
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    }
    if (encounterId) void loadDraft();
    return () => { cancelled = true; };
  }, [encounterId, showErrorToast]);

  useEffect(() => {
    if (!isDoctor || !draft || decisionComplete) return;
    if (draft.summary_status === "in_review") {
      reviewReadyRef.current = true;
      reviewErrorRef.current = null;
      return;
    }
    if (draft.summary_status !== "draft") return;

    let cancelled = false;
    async function initiateReview() {
      setReviewStarting(true);
      reviewErrorRef.current = null;
      try {
        const response = await requestJson<{ id: string; summary: { status: string } | null }>(
          `/v1/encounters/${encounterId}/doctor-review${reviewQuery(draft!)}`,
          { method: "POST" },
        );
        if (response.id !== encounterId || response.summary?.status !== "in_review") {
          throw new Error("The server did not confirm that doctor review started.");
        }
        const refreshed = await requestJson<DraftDetails>(
          `/v1/encounters/${encounterId}/draft${reviewQuery(draft!)}`
        );
        if (
          refreshed.encounter_id !== encounterId
          || refreshed.draft_version_id !== draft!.draft_version_id
          || refreshed.execution_id !== draft!.execution_id
          || refreshed.summary_status !== "in_review"
        ) {
          throw new Error("The server returned a different draft or did not confirm review state.");
        }
        if (!cancelled) {
          setDraft(refreshed);
          reviewReadyRef.current = true;
        }
      } catch (error) {
        if (!cancelled) setReviewError(error instanceof Error ? error.message : "Unable to initiate doctor review.");
      } finally {
        if (!cancelled) setReviewStarting(false);
      }
    }
    void initiateReview();
    return () => { cancelled = true; };
  }, [isDoctor, draft, decisionComplete, reviewRetry, encounterId]);
  // Sync ref to state
  useEffect(() => {
    setReviewReady(reviewReadyRef.current);
  }, [reviewReadyRef.current]);
  useEffect(() => {
    setReviewError(reviewErrorRef.current);
  }, [reviewErrorRef.current]);

  async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
    let response: Response;
    try {
      response = await fetch(`${API}${path}`, {
        ...init,
        credentials: "include",
        cache: "no-store",
        headers: { "Content-Type": "application/json", ...(init?.headers || {}) },
      });
    } catch {
      throw new Error("Unable to reach the server. Check your connection and try again.");
    }
    if (response.status === 401) {
      window.dispatchEvent(new Event("summary-auth-required"));
      throw new Error("Your session has expired. Sign in again to continue.");
    }
    const data = await response.json().catch(() => null);
    const detail = data?.detail;
    let message = "The request could not be completed.";
    if (typeof detail === "string") message = detail;
    else if (Array.isArray(detail)) {
      const messages = detail.map((entry) => entry?.message || entry?.msg).filter(Boolean);
      if (messages.length) message = messages.join(" ");
    }
    if (!response.ok) throw new Error(message);
    return data as T;
  }

  async function editSection(sectionKey: string, text: string) {
    if (busy || sectionSaveInFlightRef.current) return;
    if (!draft || !editSectionKey || editSectionKey !== sectionKey) return;
    sectionSaveInFlightRef.current = true;
    setBusy(true);
    try {
      const updated = await requestJson<{
        encounter_id: string;
        draft_version_id: string;
        content_revision: number;
        section_key: string;
        text: string;
        source_references: string[];
        missing_information: string[];
        conflicts: string[];
      }>(
        `/v1/encounters/${encounterId}/draft/sections/${encodeURIComponent(sectionKey)}`,
        {
          method: "PATCH",
          body: JSON.stringify({
            draft_version_id: draft.draft_version_id,
            expected_content_revision: draft.content_revision,
            text,
          }),
        },
      );
      if (
        updated.encounter_id !== encounterId ||
        updated.draft_version_id !== draft.draft_version_id ||
        updated.content_revision !== draft.content_revision + 1 ||
        updated.section_key !== sectionKey
      ) {
        throw new Error("The server did not confirm the requested section update.");
      }
      setDraft((current) => {
        if (!current || current.draft_version_id !== updated.draft_version_id) return current;
        return {
          ...current,
          content_revision: updated.content_revision,
          sections: {
            ...current.sections,
            [sectionKey]: {
              ...current.sections[sectionKey],
              text: updated.text,
              source_references: updated.source_references,
              missing_information: updated.missing_information,
              conflicts: updated.conflicts,
            },
          },
        };
      });
      setEditSectionKey(null);
      setEditText("");
      showSuccessToast("Section updated successfully");
    } catch (error) {
      showErrorToast(error instanceof Error ? error.message : "Section could not be updated.");
    } finally {
      sectionSaveInFlightRef.current = false;
      setBusy(false);
    }
  }

  async function runPdfGeneration(draftVersionId: string): Promise<boolean> {
    setPdfStatus("generating");
    try {
      const result = await requestJson<{ encounter_id: string; draft_version_id: string; status: string; generation_date: string | null; download_url: string | null; failure_reason: string | null }>(
        `/v1/encounters/${encounterId}/pdf/generate?draft_version_id=${encodeURIComponent(draftVersionId)}`,
        { method: "POST" },
      );
      if (result.encounter_id !== encounterId || result.draft_version_id !== draftVersionId) {
        throw new Error("The PDF response did not match the reviewed draft version.");
      }
      if (result.status === "completed" && result.download_url) {
        setPdfStatus("ready");
        setPdfUrl(result.download_url);
        return true;
      }
      if (result.status === "failed") {
        setPdfStatus("failed");
        showErrorToast(result.failure_reason || "PDF generation failed.");
        return false;
      }
      setPdfStatus("idle");
      showSuccessToast("PDF generation started.");
      return true;
    } catch (error) {
      setPdfStatus("failed");
      showErrorToast(error instanceof Error ? error.message : "PDF generation failed.");
      return false;
    }
  }

  async function generatePDF() {
    if (busy || decisionInFlightRef.current || !draft) return;
    decisionInFlightRef.current = true;
    setBusy(true);
    try {
      const ok = await runPdfGeneration(draft.draft_version_id);
      if (ok) showSuccessToast("PDF generated successfully");
    } finally {
      decisionInFlightRef.current = false;
      setBusy(false);
    }
  }

  async function approveAndGeneratePdf() {
    if (editSectionKey) {
      showErrorToast("Save or cancel the active section edit before approving.");
      return;
    }
    if (busy || decisionInFlightRef.current || !draft) return;
    decisionInFlightRef.current = true;
    setBusy(true);
    try {
      // Determine if explicit acknowledgment of unresolved findings is needed
      // Blocking findings are ERROR/CRITICAL; INFO/WARNING are non-blocking
      const blockingFindings = (draft.validation_issues || [])
        .filter((issue) => issue.severity === "error" || issue.severity === "critical");
      const needsAcknowledgment = blockingFindings.length > 0;

      if (draft.summary_status !== "approved") {
        const result = await requestJson<{ id: string; draft_version_id: string; summary: { status: string } | null }>(
          `/v1/encounters/${encounterId}/doctor-review${reviewQuery(draft)}`,
          {
            method: "PATCH",
            body: JSON.stringify({
              decision: "approved",
              expected_content_revision: draft.content_revision,
              acknowledge_unresolved_findings: needsAcknowledgment,
            }),
          },
        );
        if (
          result.id !== encounterId ||
          result.draft_version_id !== draft.draft_version_id ||
          result.summary?.status !== "approved"
        ) {
          throw new Error("The server did not confirm the requested approval.");
        }
        setDraft((current) => (current ? { ...current, summary_status: "approved" } : current));
        setDecisionComplete(true);
        setReviewReady(false);
        setLastDecision("approved");
      }
      const generated = await runPdfGeneration(draft.draft_version_id);
      if (generated) {
        showSuccessToast("Summary approved and PDF generated");
      }
    } catch (error) {
      showErrorToast(error instanceof Error ? error.message : "Approval could not be recorded.");
    } finally {
      decisionInFlightRef.current = false;
      setBusy(false);
    }
  }

  async function downloadPDF() {
    if (!pdfUrl || !draft) return;
    try {
      const result = await requestJson<{ encounter_id: string; draft_version_id: string; download_url: string; expires_in_seconds: number }>(
        `/v1/encounters/${encounterId}/pdf/download?draft_version_id=${encodeURIComponent(draft!.draft_version_id)}`,
      );
      if (result.encounter_id !== encounterId || result.draft_version_id !== draft.draft_version_id) {
        throw new Error("The PDF download did not match the reviewed draft version.");
      }
      window.location.href = result.download_url;
      showSuccessToast("PDF download started.");
    } catch (error) {
      showErrorToast(error instanceof Error ? error.message : "PDF download failed.");
    }
  }

  async function decideReview(decision: "reject" | "request_changes") {
    if (busy || decisionInFlightRef.current || !draft) return;
    decisionInFlightRef.current = true;
    setBusy(true);
    try {
      const apiDecision = decision === "reject" ? "rejected" : "requested_changes";
      const result = await requestJson<{ id: string; draft_version_id: string; summary: { status: string } | null }>(
        `/v1/encounters/${encounterId}/doctor-review${reviewQuery(draft)}`,
        {
          method: "PATCH",
          body: JSON.stringify({
            decision: apiDecision,
            expected_content_revision: draft?.content_revision,
            acknowledge_unresolved_findings: false,
          }),
        },
      );
      const expectedStatus = "draft";
      if (
        result.id !== encounterId ||
        result.draft_version_id !== draft.draft_version_id ||
        result.summary?.status !== expectedStatus
      ) {
        throw new Error("The server did not confirm the requested review decision.");
      }
      showSuccessToast(`Summary ${decision} successfully`);
      setDraft((current) => {
        if (!current) return current;
        return { ...current, summary_status: expectedStatus };
      });
      setDecisionComplete(true);
      setReviewReady(false);
      setLastDecision(apiDecision);
      setConfirmDecision(null);
    } catch (error) {
      showErrorToast(error instanceof Error ? error.message : "Review decision could not be recorded.");
    } finally {
      decisionInFlightRef.current = false;
      setBusy(false);
    }
  }

  const sections = draft ? Object.entries(draft.sections) : [];

  if (loading) {
    return (
      <main className="patient-workspace review-page">
        <WorkspaceHeader active="drafts" />
        <div className="patient-workspace-content">
          <div className="create-summary-redesign">
            <div className="create-summary-header">
              <Link href="/drafts" className="create-summary-back secondary-button">
                <Icon name="chevron-left" size={16} /> Back to drafts
              </Link>
              <h1>Doctor Review</h1>
            </div>
            <div className="intake-feedback">Loading draft review…</div>
          </div>
        </div>
      </main>
    );
  }

  if (!draft) {
    return (
      <main className="patient-workspace review-page">
        <WorkspaceHeader active="drafts" />
        <div className="patient-workspace-content">
          <div className="create-summary-redesign">
            <div className="create-summary-header">
              <Link href="/drafts" className="create-summary-back secondary-button">
                <Icon name="chevron-left" size={16} /> Back to drafts
              </Link>
              <h1>Doctor Review</h1>
            </div>
            <div className="intake-feedback intake-feedback-error">{loadError || "Unable to load draft details."}</div>
          </div>
        </div>
      </main>
    );
  }

  return (
    <main className="patient-workspace review-page">
      <WorkspaceHeader active="drafts" />
      <div className="patient-workspace-content">
        <div className="create-summary-redesign">
          <div className="create-summary-header">
            <Link href="/drafts" className="create-summary-back secondary-button">
              <Icon name="chevron-left" size={16} /> Back to drafts
            </Link>
            <div>
              <p className="eyebrow">DOCTOR REVIEW</p>
              <h1>Draft Summary Review<span>.</span></h1>
              <p className="patient-workspace-lead">
                Version {draft.version_number} &bull; Status: {draft.summary_status}
                &bull; {draft.requires_clinician_review ? "Clinician review required" : "Review complete"}
              </p>
            </div>
          </div>

          {/* Validation issues banner */}
          <ValidationFindingsPanel
            issues={draft.validation_issues}
            title="Clinical attention flags:"
            subtitle="These findings do not prevent review. Edit the draft to resolve them where supported by the source record."
          />
          {reviewStarting && <div className="intake-feedback" role="status">Starting doctor review…</div>}
          {reviewError && (
            <div className="intake-feedback intake-feedback-error" role="alert">
              Doctor review could not start: {reviewError}
              {isDoctor && <button type="button" className="secondary-button" onClick={() => setReviewRetry((attempt) => attempt + 1)} disabled={reviewStarting}>Retry</button>}
            </div>
          )}
          {lastDecision && <div className="intake-feedback" role="status">Decision recorded: {lastDecision.replace("_", " ")}.</div>}

          {/* Review actions */}
          {draft.summary_status === "in_review" && isDoctor && (
            <div className="review-actions">
              <h3>Doctor Decision</h3>
              <p>Review the draft sections above. Clicking Approve and Generate PDF records your explicit approval and generates the final PDF.</p>
              <div className="decision-buttons">
                <button
                  className="primary-button approve-button"
                  type="button"
                  onClick={() => void approveAndGeneratePdf()}
                  disabled={busy || Boolean(editSectionKey)}
                >
                  <Icon name="check" size={16} /> {busy ? "Approving & Generating PDF…" : "Approve and Generate PDF"}
                </button>
                <button
                  className="secondary-button reject-button"
                  type="button"
                  onClick={() => setConfirmDecision("reject")}
                  disabled={busy}
                >
                  <Icon name="x" size={16} /> Reject Summary
                </button>
                <button
                  className="secondary-button request-changes-button"
                  type="button"
                  onClick={() => setConfirmDecision("request_changes")}
                  disabled={busy}
                >
                  <Icon name="refresh-ccw" size={16} /> Request Changes
                </button>
              </div>
            </div>
          )}
          {draft.summary_status !== "approved" && !isDoctor && (
            <div className="review-actions">
              <h3>Doctor Decision</h3>
              <p>Only an authorized doctor can approve, reject, or request changes to this draft. Please contact a clinician to review this summary.</p>
            </div>
          )}

          {/* Draft sections */}
          <div className="summary-panel">
            <header className="summary-panel-header">
              <div className="summary-panel-title">
                <p className="summary-panel-eyebrow eyebrow">DRAFT SECTIONS</p>
                <h2>Review and Edit</h2>
              </div>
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
                          <button className="secondary-button" type="button" onClick={() => void editSection(sectionKey, editText)} disabled={busy}>
                            {busy ? "Saving…" : "Save"}
                          </button>
                          <button className="secondary-button outline" type="button" onClick={() => { setEditSectionKey(null); setEditText(""); }} disabled={busy}>
                            Cancel
                          </button>
                        </>
                      ) : (
                        <button className="secondary-button" type="button" onClick={() => {
                          setEditSectionKey(sectionKey);
                          setEditText(section.text);
                        }} disabled={busy || Boolean(editSectionKey) || draft.summary_status === "approved"}>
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
                        disabled={busy}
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
                  </div>
                </article>
              ))}
            </div>
          </div>

          {/* Confirmation dialog for reject / request changes */}
          {confirmDecision && (
            <div className="confirm-backdrop" onMouseDown={(e) => {
              if (e.target === e.currentTarget) {
                setConfirmDecision(null);
              }
            }}>
              <section className="confirm-dialog" role="dialog" aria-modal="true">
                <div className="confirm-icon warning"><Icon name="shield-alert" size={24} /></div>
                <button type="button" className="confirm-close" onClick={() => setConfirmDecision(null)} disabled={busy} aria-label="Close">
                  <Icon name="x" size={18} />
                </button>
                <h2>Confirm {confirmDecision.replace("_", " ")}</h2>
                <p>This will {confirmDecision === "reject" ? "reject" : "request changes for"} the discharge summary draft and return it to draft status for edits.</p>
                <div className="confirm-actions">
                  <button className="secondary-button" type="button" onClick={() => setConfirmDecision(null)} disabled={busy}>
                    Cancel
                  </button>
                  <button
                    className="primary-button"
                    type="button"
                    onClick={() => void decideReview(confirmDecision)}
                    disabled={busy}
                  >
                    {busy ? "Processing…" : "Confirm"}
                  </button>
                </div>
              </section>
            </div>
          )}

          {/* PDF section */}
          {draft.summary_status === "approved" && (
            <div className="pdf-section">
              <header className="pdf-section-header">
                <h3>Approved PDF</h3>
              </header>
              <div className="pdf-section-body">
                {pdfStatus === "idle" && (
                  <button className="primary-button" type="button" onClick={() => void generatePDF()} disabled={busy}>
                    <Icon name="file-text" size={16} /> Generate PDF
                  </button>
                )}
                {pdfStatus === "generating" && (
                  <div className="pdf-generating">
                    <Icon name="activity" size={20} className="spinning" />
                    <span>Generating PDF…</span>
                  </div>
                )}
                {pdfStatus === "ready" && pdfUrl && (
                  <div className="pdf-ready">
                    <button className="primary-button" type="button" onClick={downloadPDF}>
                      <Icon name="file-text" size={16} /> Download Approved PDF
                    </button>
                  </div>
                )}
                {pdfStatus === "failed" && (
                  <div className="pdf-failed">
                    <p className="intake-feedback intake-feedback-error">Approval was recorded, but PDF generation failed. You can safely retry without duplicating approval.</p>
                    <button className="secondary-button" type="button" onClick={() => void generatePDF()} disabled={busy}>
                      Retry PDF Generation
                    </button>
                  </div>
                )}
              </div>
            </div>
          )}
        </div>
      </div>
    </main>
  );
}

export default function ReviewPage() {
  return (
    <ToastProvider>
      <ReviewPageInner />
    </ToastProvider>
  );
}
