"use client";

import React from "react";
import { Icon } from "./Icon";

export type ValidationIssueItem = {
  severity: string;
  field: string;
  description: string;
  source_references?: string[];
  section?: string | null;
};

const SECTION_LABELS: Record<string, string> = {
  patient_and_encounter_details: "Patient & Encounter Details",
  admission_details: "Admission Details",
  final_diagnosis: "Final & Provisional Diagnoses",
  clinical_history: "Clinical History",
  examination_findings: "Examination Findings",
  investigations: "Investigations",
  procedures_and_treatment: "Procedures & Treatment",
  discharge_medications: "Discharge Medications",
  follow_up_instructions: "Follow-up Instructions",
};

export function formatSectionTitle(sectionKey: string): string {
  const normalized = sectionKey.trim().toLowerCase();
  if (SECTION_LABELS[normalized]) return SECTION_LABELS[normalized];
  return sectionKey
    .replace(/_/g, " ")
    .replace(/\b\w/g, (ch) => ch.toUpperCase());
}

export function formatFieldLabel(field: string): string {
  return field
    .replace(/^discharge_medications\./, "")
    .replace(/^medications\./, "")
    .replace(/[_.]/g, " ")
    .replace(/\b\w/g, (ch) => ch.toUpperCase());
}

function splitPipeItems(text: string): string[] {
  return text
    .split(/\s*\|\s*/)
    .map((part) => part.trim())
    .filter(Boolean);
}

function parseKeyValue(item: string): { label: string; value: string } | null {
  const idx = item.indexOf(":");
  if (idx <= 0 || idx > 48) return null;
  const label = item.slice(0, idx).trim();
  const value = item.slice(idx + 1).trim();
  if (!label || !value) return null;
  return { label, value };
}

type MedicationRow = {
  name: string;
  dosage: string;
  route: string;
  frequency: string;
  extra: string[];
};

function parseMedicationRows(text: string): MedicationRow[] | null {
  const parts = splitPipeItems(text);
  if (parts.length === 0) return null;

  const rows: MedicationRow[] = [];
  let current: MedicationRow | null = null;

  for (const part of parts) {
    const kv = parseKeyValue(part);
    if (!kv) {
      if (current) current.extra.push(part);
      continue;
    }
    const key = kv.label.toLowerCase();
    if (key === "medication" || key === "medicine" || key === "drug") {
      if (current) rows.push(current);
      current = {
        name: kv.value,
        dosage: "Not documented",
        route: "Not documented",
        frequency: "Not documented",
        extra: [],
      };
    } else if (current && key === "dosage") {
      current.dosage = kv.value;
    } else if (current && key === "route") {
      current.route = kv.value;
    } else if (current && key === "frequency") {
      current.frequency = kv.value;
    } else if (current) {
      current.extra.push(`${kv.label}: ${kv.value}`);
    }
  }
  if (current) rows.push(current);
  return rows.length > 0 ? rows : null;
}

export function StructuredSectionContent({
  sectionKey,
  text,
}: {
  sectionKey: string;
  text: string;
}) {
  const trimmed = (text || "").trim();
  if (!trimmed) {
    return <p className="draft-empty-text">No content generated for this section.</p>;
  }

  // Filter out any trailing "Missing: ..." line if it's already shown via missing_information
  const lines = trimmed
    .split(/\n+/)
    .map((line) => line.trim())
    .filter(Boolean);

  if (sectionKey === "discharge_medications") {
    const meds = parseMedicationRows(trimmed);
    if (meds) {
      return (
        <div className="draft-meds-table-wrap">
          <table className="draft-meds-table">
            <thead>
              <tr>
                <th scope="col">Medication</th>
                <th scope="col">Dosage</th>
                <th scope="col">Route</th>
                <th scope="col">Frequency</th>
              </tr>
            </thead>
            <tbody>
              {meds.map((med, idx) => (
                <tr key={`${med.name}-${idx}`}>
                  <td>
                    <strong>{med.name}</strong>
                    {med.extra.length > 0 && (
                      <div className="draft-med-extra">{med.extra.join(" · ")}</div>
                    )}
                  </td>
                  <td>{med.dosage}</td>
                  <td>{med.route}</td>
                  <td>{med.frequency}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      );
    }
  }

  const pipeItems = splitPipeItems(trimmed);
  if (pipeItems.length > 1) {
    const kvItems = pipeItems.map(parseKeyValue);
    const allKeyValues = kvItems.every((item) => item !== null);

    if (
      allKeyValues &&
      (sectionKey === "patient_and_encounter_details" || sectionKey === "admission_details")
    ) {
      return (
        <dl className="draft-kv-grid">
          {(kvItems as { label: string; value: string }[]).map((item, idx) => (
            <div key={`${item.label}-${idx}`} className="draft-kv-item">
              <dt>{item.label}</dt>
              <dd>{item.value}</dd>
            </div>
          ))}
        </dl>
      );
    }

    return (
      <ul className="draft-structured-list">
        {pipeItems.map((item, idx) => {
          const kv = parseKeyValue(item);
          return (
            <li key={idx}>
              {kv ? (
                <>
                  <strong>{formatFieldLabel(kv.label)}:</strong> {kv.value}
                </>
              ) : (
                item
              )}
            </li>
          );
        })}
      </ul>
    );
  }

  return (
    <div className="draft-prose-lines">
      {lines.map((line, idx) => {
        const kv = parseKeyValue(line);
        if (kv && !line.startsWith("http")) {
          return (
            <p key={idx}>
              <strong>{formatFieldLabel(kv.label)}:</strong> {kv.value}
            </p>
          );
        }
        return <p key={idx}>{line}</p>;
      })}
    </div>
  );
}

function formatSourceReferenceLabel(ref: string, uploadIndexMap: Map<string, number>): string {
  const uploadMatch = /^upload:([^#]+?)(?:#page:(\d+))?$/i.exec(ref.trim());
  if (uploadMatch) {
    const uploadId = uploadMatch[1];
    const page = uploadMatch[2];
    if (!uploadIndexMap.has(uploadId)) {
      uploadIndexMap.set(uploadId, uploadIndexMap.size + 1);
    }
    const docNum = uploadIndexMap.get(uploadId);
    return page ? `Source document ${docNum} · Page ${page}` : `Source document ${docNum}`;
  }
  if (ref.startsWith("transcript:")) return "Audio transcript";
  if (ref.startsWith("clinical_notes")) return "Clinician notes";
  return ref;
}

export function SourceReferencesDisclosure({
  sourceReferences,
}: {
  sourceReferences?: string[];
}) {
  const refs = (sourceReferences || []).filter(Boolean);
  if (refs.length === 0) return null;

  const uploadIndexMap = new Map<string, number>();
  const formatted = Array.from(
    new Set(refs.map((ref) => formatSourceReferenceLabel(ref, uploadIndexMap))),
  );

  return (
    <details className="draft-source-disclosure">
      <summary>
        <Icon name="file-text" size={13} />
        <span>Source references ({formatted.length})</span>
      </summary>
      <ul className="draft-source-list">
        {formatted.map((label, idx) => (
          <li key={idx}>{label}</li>
        ))}
      </ul>
    </details>
  );
}

type DeduplicatedIssue = ValidationIssueItem & { count: number };

export function ValidationFindingsPanel({
  issues,
  title = "Clinical attention flags",
  subtitle = "These findings remain visible for doctor review and do not block draft generation.",
}: {
  issues: ValidationIssueItem[];
  title?: string;
  subtitle?: string;
}) {
  if (!issues || issues.length === 0) return null;

  const dedupeMap = new Map<string, DeduplicatedIssue>();
  for (const issue of issues) {
    const severity = (issue.severity || "info").toLowerCase();
    const section = issue.section || "general";
    const key = `${severity}|${section}|${issue.field}|${issue.description}`;
    const existing = dedupeMap.get(key);
    if (existing) {
      existing.count += 1;
    } else {
      dedupeMap.set(key, { ...issue, severity, section, count: 1 });
    }
  }

  const uniqueIssues = Array.from(dedupeMap.values());
  const counts = { error: 0, warning: 0, info: 0 };
  for (const item of uniqueIssues) {
    if (item.severity === "error" || item.severity === "critical") counts.error += 1;
    else if (item.severity === "warning") counts.warning += 1;
    else counts.info += 1;
  }

  const grouped = new Map<string, DeduplicatedIssue[]>();
  for (const item of uniqueIssues) {
    const secKey = item.section || "general";
    const list = grouped.get(secKey) || [];
    list.push(item);
    grouped.set(secKey, list);
  }

  return (
    <section className="validation-findings-panel" role="status" aria-label={title}>
      <div className="validation-findings-header">
        <div>
          <strong>{title}</strong>
          <p>{subtitle}</p>
        </div>
        <div className="validation-summary-badges">
          {counts.error > 0 && (
            <span className="validation-badge error">
              {counts.error} Error{counts.error === 1 ? "" : "s"}
            </span>
          )}
          {counts.warning > 0 && (
            <span className="validation-badge warning">
              {counts.warning} Warning{counts.warning === 1 ? "" : "s"}
            </span>
          )}
          {counts.info > 0 && (
            <span className="validation-badge info">
              {counts.info} Info
            </span>
          )}
        </div>
      </div>
      <div className="validation-groups">
        {Array.from(grouped.entries()).map(([sectionKey, groupIssues]) => (
          <div key={sectionKey} className="validation-group">
            <h4 className="validation-group-title">
              {sectionKey === "general" ? "General" : formatSectionTitle(sectionKey)}
            </h4>
            <ul className="validation-group-list">
              {groupIssues.map((issue, idx) => {
                const sevClass =
                  issue.severity === "error" || issue.severity === "critical"
                    ? "error"
                    : issue.severity === "warning"
                    ? "warning"
                    : "info";
                return (
                  <li key={`${issue.field}-${idx}`} className={`validation-item ${sevClass}`}>
                    <span className={`validation-severity-tag ${sevClass}`}>
                      {issue.severity.toUpperCase()}
                    </span>
                    <div className="validation-item-body">
                      <strong>{formatFieldLabel(issue.field)}</strong>
                      <span>{issue.description}</span>
                      {issue.count > 1 && (
                        <em className="validation-repeat-count">Repeated {issue.count} times</em>
                      )}
                    </div>
                  </li>
                );
              })}
            </ul>
          </div>
        ))}
      </div>
    </section>
  );
}
