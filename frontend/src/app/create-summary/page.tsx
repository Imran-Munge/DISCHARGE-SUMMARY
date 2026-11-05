
"use client";

import { FormEvent, useEffect, useState } from "react";
import Link from "next/link";
import { Icon } from "../lib/Icon";
import { WorkspaceHeader } from "../lib/WorkspaceHeader";

const API = (
  process.env.NEXT_PUBLIC_API_BASE_URL || "http://127.0.0.1:8000"
).replace(/\/$/, "");

type Patient = {
  id: string;
  patient_code: string;
  name: string;
  phone: string;
  email: string | null;
  created_at: string;
};

type Summary = {
  id: string;
  template_type: string;
  clinical_notes: string | null;
  status: string;
  updated_at: string;
};

type Encounter = {
  id: string;
  encounter_number: string;
  patient: {
    id: string;
    patient_code: string;
    name: string;
  };
  admission_date: string | null;
  discharge_date: string | null;
  department: string | null;
  ward: string | null;
  bed_number: string | null;
  attending_doctor_id: string | null;
  discharge_type: string | null;
  discharge_condition: string | null;
  status: string;
  updated_at: string;
  summary: Summary | null;
};

const templates = [
  ["standard", "Standard Hospital Discharge"],
  ["medicine", "Medicine"],
  ["surgical", "Surgical"],
  ["obstetrics", "Obstetrics"],
] as const;

const emptyForm = {
  patient_id: "",
  admission_date: "",
  discharge_date: "",
  department: "",
  ward: "",
  bed_number: "",
  attending_doctor_id: "",
  discharge_type: "",
  discharge_condition: "",
  template_type: "standard",
  clinical_notes: "",
};

function displayDate(value: string | null) {
  return value
    ? new Date(value).toLocaleString([], {
        dateStyle: "medium",
        timeStyle: "short",
      })
    : "Not recorded";
}

function errorDetail(data: unknown, fallback: string): string {
  if (!data || typeof data !== "object") return fallback;

  const detail = (data as { detail?: unknown }).detail;

  if (typeof detail === "string") return detail;

  if (Array.isArray(detail)) {
    const messages = detail
      .map((item: unknown) => {
        if (!item || typeof item !== "object") return "";
        const entry = item as { message?: string; msg?: string };
        return entry.message || entry.msg || "";
      })
      .filter(Boolean);

    return messages.join(" ") || fallback;
  }

  if (
    detail &&
    typeof detail === "object" &&
    "message" in detail &&
    typeof detail.message === "string"
  ) {
    return detail.message;
  }

  return fallback;
}

async function responseError(
  response: Response,
  fallback: string
): Promise<string> {
  const data = await response.json().catch(() => null);
  return errorDetail(data, fallback);
}

export default function CreateSummaryPage() {
  const [patients, setPatients] = useState<Patient[]>([]);
  const [drafts, setDrafts] = useState<Encounter[]>([]);
  const [form, setForm] = useState(emptyForm);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [patientLoadError, setPatientLoadError] = useState("");
  const [step, setStep] = useState(1);

  const selected = patients.find(
    (patient) => patient.id === form.patient_id
  );

  async function load() {
    setLoading(true);
    setPatientLoadError("");
    setNotice("");

    try {
      const [patientResponse, draftResponse] = await Promise.all([
        fetch(`${API}/v1/patients`, {
          credentials: "include",
          cache: "no-store",
        }),
        fetch(`${API}/v1/encounters/drafts`, {
          credentials: "include",
          cache: "no-store",
        }),
      ]);

      if (
        patientResponse.status === 401 ||
        draftResponse.status === 401
      ) {
        window.location.assign("/login");
        return;
      }

      if (!patientResponse.ok) {
        throw new Error(
          await responseError(
            patientResponse,
            "Unable to load patients."
          )
        );
      }

      if (!draftResponse.ok) {
        throw new Error(
          await responseError(
            draftResponse,
            "Unable to load existing drafts."
          )
        );
      }

      const patientRows = (await patientResponse.json()) as Patient[];
      const draftRows = (await draftResponse.json()) as Encounter[];

      setPatients(patientRows);
      setDrafts(draftRows);

      const requestedPatientId = new URLSearchParams(
        window.location.search
      ).get("patient_id");

      setForm((current) => ({
        ...current,
        patient_id: patientRows.some(
          (patient) => patient.id === requestedPatientId
        )
          ? requestedPatientId!
          : current.patient_id,
      }));
    } catch (error) {
      setPatientLoadError(
        error instanceof Error
          ? error.message
          : "Unable to load the summary workspace."
      );
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    let cancelled = false;

    async function loadPatients() {
      setLoading(true);
      setPatientLoadError("");

      try {
        const [patientResponse, draftResponse] = await Promise.all([
          fetch(`${API}/v1/patients`, {
            credentials: "include",
            cache: "no-store",
          }),
          fetch(`${API}/v1/encounters/drafts`, {
            credentials: "include",
            cache: "no-store",
          }),
        ]);

        if (
          patientResponse.status === 401 ||
          draftResponse.status === 401
        ) {
          window.location.assign("/login");
          return;
        }

        if (!patientResponse.ok) {
          throw new Error(
            await responseError(
              patientResponse,
              "Unable to load patients."
            )
          );
        }

        if (!draftResponse.ok) {
          throw new Error(
            await responseError(
              draftResponse,
              "Unable to load existing drafts."
            )
          );
        }

        const patientRows = (await patientResponse.json()) as Patient[];
        const draftRows = (await draftResponse.json()) as Encounter[];

        if (cancelled) return;

        setPatients(patientRows);
        setDrafts(draftRows);

        const requestedPatientId = new URLSearchParams(
          window.location.search
        ).get("patient_id");

        setForm((current) => ({
          ...current,
          patient_id: patientRows.some(
            (patient) => patient.id === requestedPatientId
          )
            ? requestedPatientId!
            : current.patient_id,
        }));
      } catch (error) {
        if (cancelled) return;

        setPatientLoadError(
          error instanceof Error
            ? error.message
            : "Unable to load the summary workspace."
        );
      } finally {
        if (!cancelled) setLoading(false);
      }
    }

    void loadPatients();

    return () => {
      cancelled = true;
    };
  }, []);

  async function openDraft(encounter: Encounter) {
    setBusy(true);
    setNotice("");

    try {
      const response = await fetch(
        `${API}/v1/encounters/${encounter.id}`,
        {
          credentials: "include",
          cache: "no-store",
        }
      );

      if (!response.ok) {
        throw new Error(
          await responseError(
            response,
            "Unable to open this draft."
          )
        );
      }

      const data = (await response.json()) as Encounter;
      populate(data);
    } catch (error) {
      setNotice(
        error instanceof Error
          ? error.message
          : "Unable to open this draft."
      );
    } finally {
      setBusy(false);
    }
  }

  function populate(encounter: Encounter) {
    setEditingId(encounter.id);

    setForm({
      patient_id: encounter.patient.id,
      admission_date: encounter.admission_date
        ? encounter.admission_date.slice(0, 16)
        : "",
      discharge_date: encounter.discharge_date
        ? encounter.discharge_date.slice(0, 16)
        : "",
      department: encounter.department || "",
      ward: encounter.ward || "",
      bed_number: encounter.bed_number || "",
      attending_doctor_id: encounter.attending_doctor_id || "",
      discharge_type: encounter.discharge_type || "",
      discharge_condition: encounter.discharge_condition || "",
      template_type: encounter.summary?.template_type || "standard",
      clinical_notes: encounter.summary?.clinical_notes || "",
    });

    setStep(2);
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  function update(field: keyof typeof form, value: string) {
    setForm((current) => ({
      ...current,
      [field]: value,
    }));
  }

  async function saveDraft(event?: FormEvent) {
    event?.preventDefault();

    if (!form.patient_id || busy) return;

    setBusy(true);
    setNotice("");

    try {
      const payload = {
        patient_id: form.patient_id,
        admission_date: form.admission_date
          ? new Date(form.admission_date).toISOString()
          : null,
        discharge_date: form.discharge_date
          ? new Date(form.discharge_date).toISOString()
          : null,
        department: form.department.trim() || null,
        ward: form.ward.trim() || null,
        bed_number: form.bed_number.trim() || null,
        attending_doctor_id: form.attending_doctor_id || null,
        discharge_type: form.discharge_type || null,
        discharge_condition: form.discharge_condition.trim() || null,
        template_type: form.template_type,
        clinical_notes: form.clinical_notes.trim() || null,
      };

      const response = await fetch(
        `${API}${
          editingId
            ? `/v1/encounters/${editingId}`
            : "/v1/encounters"
        }`,
        {
          method: editingId ? "PATCH" : "POST",
          credentials: "include",
          headers: {
            "Content-Type": "application/json",
          },
          body: JSON.stringify(payload),
        }
      );

      if (!response.ok) {
        throw new Error(
          await responseError(
            response,
            "The draft could not be saved."
          )
        );
      }

      const data = (await response.json()) as Encounter;

      populate(data);
      setNotice("Draft saved securely.");

      await load();
    } catch (error) {
      setNotice(
        error instanceof Error
          ? error.message
          : "The draft could not be saved."
      );
    } finally {
      setBusy(false);
    }
  }

  function newDraft() {
    setEditingId(null);
    setForm(emptyForm);
    setStep(1);
    setNotice("");
  }

  return (
    <main className="patient-workspace">
      <WorkspaceHeader active="create" />

      <section className="patient-workspace-content">
        <p className="eyebrow">CLINICAL DOCUMENTATION</p>

        <div className="patient-workspace-toolbar">
          <div>
            <h1>
              Create Discharge Summary<span>.</span>
            </h1>
            <p className="patient-workspace-lead">
              Start a new discharge summary or continue an existing draft.
            </p>
          </div>

          <div className="patient-toolbar-actions">
            <button
              className="primary-button"
              type="button"
              onClick={newDraft}
            >
              <Icon name="plus" size={16} />
              New discharge summary
            </button>

            {drafts.length > 0 && (
              <a className="secondary-button" href="#existing-drafts">
                Continue draft
              </a>
            )}
          </div>
        </div>

        {notice && (
          <p className="management-notice" role="status">
            {notice}
          </p>
        )}

        <section className="directory-panel" id="existing-drafts">
          <div className="directory-heading">
            <div>
              <p className="eyebrow">RESUMABLE DRAFTS</p>
              <h2>Existing drafts</h2>
            </div>
          </div>

          {loading ? (
            <p>Loading drafts…</p>
          ) : patientLoadError ? (
            <div className="intake-feedback" role="alert">
              <p>{patientLoadError}</p>
              <button
                className="secondary-button"
                type="button"
                onClick={() => void load()}
              >
                Retry
              </button>
            </div>
          ) : drafts.length === 0 ? (
            <div className="patient-empty">
              <h2>No drafts yet</h2>
              <p>
                Create the first discharge summary draft for a patient
                in this hospital.
              </p>
              <button
                className="primary-button"
                type="button"
                onClick={newDraft}
              >
                New discharge summary
              </button>
            </div>
          ) : (
            <div className="draft-list">
              {drafts.map((draft) => (
                <article className="draft-row" key={draft.id}>
                  <div>
                    <strong>{draft.patient.name}</strong>
                    <small>{draft.patient.patient_code}</small>
                  </div>

                  <div>
                    <strong>{draft.encounter_number}</strong>
                    <small>
                      {draft.department || "No department"} ·{" "}
                      {displayDate(draft.updated_at)}
                    </small>
                  </div>

                  <span className="status-pill">
                    {draft.summary?.status || draft.status}
                  </span>

                  <button
                    className="secondary-button"
                    type="button"
                    disabled={busy}
                    onClick={() => void openDraft(draft)}
                  >
                    Continue <Icon name="arrow-right" size={15} />
                  </button>
                </article>
              ))}
            </div>
          )}
        </section>

        <section className="directory-panel">
          <div
            className="workflow-steps"
            aria-label="Summary workflow"
          >
            {["Patient", "Encounter", "Template", "Notes", "Review"].map(
              (label, index) => (
                <div
                  className={
                    "workflow-step " +
                    (step === index + 1 ? "current" : "")
                  }
                  key={label}
                >
                  <span>{index + 1}</span>
                  <strong>{label}</strong>
                </div>
              )
            )}
          </div>

          <form onSubmit={saveDraft}>
            {step === 1 && (
              <div className="summary-step">
                <p className="eyebrow">STEP 1</p>
                <h2>Select a patient</h2>

                {loading ? (
                  <p>Loading patients…</p>
                ) : patientLoadError ? (
                  <div className="intake-feedback" role="alert">
                    <p>{patientLoadError}</p>
                    <button
                      className="secondary-button"
                      type="button"
                      onClick={() => void load()}
                    >
                      Retry loading patients
                    </button>
                  </div>
                ) : patients.length > 0 ? (
                  <label className="create-field">
                    Patient <span>*</span>
                    <select
                      required
                      value={form.patient_id}
                      onChange={(event) =>
                        update("patient_id", event.target.value)
                      }
                    >
                      <option value="">Choose a patient</option>
                      {patients.map((patient) => (
                        <option key={patient.id} value={patient.id}>
                          {patient.name} — {patient.patient_code}
                        </option>
                      ))}
                    </select>
                  </label>
                ) : (
                  <div className="intake-feedback">
                    No patients are available.{" "}
                    <Link href="/patients">Add a patient first</Link>.
                  </div>
                )}

                {selected && (
                  <div className="selected-patient-card">
                    <div className="patient-initials">
                      {selected.name
                        .split(" ")
                        .map((word) => word[0])
                        .slice(0, 2)
                        .join("")}
                    </div>

                    <div>
                      <strong>{selected.name}</strong>
                      <p>{selected.patient_code}</p>
                      <small>{selected.phone}</small>
                    </div>

                    <span className="selected-check">✓</span>
                  </div>
                )}
              </div>
            )}

            {step === 2 && (
              <div className="summary-step">
                <p className="eyebrow">STEP 2</p>
                <h2>Encounter details</h2>

                <div className="summary-grid">
                  <label className="create-field">
                    Admission date and time
                    <input
                      type="datetime-local"
                      value={form.admission_date}
                      onChange={(event) =>
                        update("admission_date", event.target.value)
                      }
                    />
                  </label>

                  <label className="create-field">
                    Discharge date and time
                    <input
                      type="datetime-local"
                      value={form.discharge_date}
                      onChange={(event) =>
                        update("discharge_date", event.target.value)
                      }
                    />
                  </label>

                  <label className="create-field">
                    Department
                    <input
                      value={form.department}
                      onChange={(event) =>
                        update("department", event.target.value)
                      }
                      placeholder="e.g. General Medicine"
                    />
                  </label>

                  <label className="create-field">
                    Ward
                    <input
                      value={form.ward}
                      onChange={(event) =>
                        update("ward", event.target.value)
                      }
                      placeholder="Ward name"
                    />
                  </label>

                  <label className="create-field">
                    Bed number
                    <input
                      value={form.bed_number}
                      onChange={(event) =>
                        update("bed_number", event.target.value)
                      }
                      placeholder="e.g. 204"
                    />
                  </label>

                  <label className="create-field">
                    Discharge type
                    <select
                      value={form.discharge_type}
                      onChange={(event) =>
                        update("discharge_type", event.target.value)
                      }
                    >
                      <option value="">Select type</option>
                      <option value="normal">Normal</option>
                      <option value="against_advice">
                        Against advice
                      </option>
                      <option value="transfer">Transfer</option>
                      <option value="expired">Expired</option>
                    </select>
                  </label>

                  <label className="create-field">
                    Discharge condition
                    <input
                      value={form.discharge_condition}
                      onChange={(event) =>
                        update("discharge_condition", event.target.value)
                      }
                      placeholder="e.g. Stable"
                    />
                  </label>
                </div>
              </div>
            )}

            {step === 3 && (
              <div className="summary-step">
                <p className="eyebrow">STEP 3</p>
                <h2>Select a template</h2>

                <div className="template-grid">
                  {templates.map(([value, label]) => (
                    <label
                      className={
                        "template-choice " +
                        (form.template_type === value ? "selected" : "")
                      }
                      key={value}
                    >
                      <input
                        type="radio"
                        name="template"
                        checked={form.template_type === value}
                        onChange={() => update("template_type", value)}
                      />
                      <strong>{label}</strong>
                      <small>
                        {value === "standard"
                          ? "General hospital discharge format"
                          : `Focused ${label.toLowerCase()} discharge format`}
                      </small>
                    </label>
                  ))}
                </div>
              </div>
            )}

            {step === 4 && (
              <div className="summary-step">
                <p className="eyebrow">STEP 4</p>
                <h2>Additional Clinical Notes (Optional)</h2>

                <label className="create-field">
                  <textarea
                    rows={8}
                    value={form.clinical_notes}
                    onChange={(event) =>
                      update("clinical_notes", event.target.value)
                    }
                    placeholder="Add relevant context..."
                  />
                  <small>
                    Add any relevant context that may help prepare the
                    discharge summary. You can leave this blank and
                    continue.
                  </small>
                </label>

                <p className="demo-warning">
                  Document upload will be available in the next stage.
                  This version stores encounter and clinical note data
                  only.
                </p>
              </div>
            )}

            {step === 5 && (
              <div className="summary-step">
                <p className="eyebrow">STEP 5</p>
                <h2>Review and create</h2>

                <div className="review-grid">
                  <div>
                    <span>Patient</span>
                    <strong>{selected?.name || form.patient_id}</strong>
                  </div>

                  <div>
                    <span>Encounter</span>
                    <strong>
                      {editingId
                        ? "Resume existing draft"
                        : "New encounter"}
                    </strong>
                  </div>

                  <div>
                    <span>Admission</span>
                    <strong>
                      {displayDate(form.admission_date || null)}
                    </strong>
                  </div>

                  <div>
                    <span>Discharge</span>
                    <strong>
                      {displayDate(form.discharge_date || null)}
                    </strong>
                  </div>

                  <div>
                    <span>Template</span>
                    <strong>
                      {
                        templates.find(
                          (item) => item[0] === form.template_type
                        )?.[1]
                      }
                    </strong>
                  </div>

                  <div>
                    <span>Clinical notes</span>
                    <strong>
                      {form.clinical_notes.trim()
                        ? "Added"
                        : "Not added"}
                    </strong>
                  </div>
                </div>
              </div>
            )}

            <div className="create-actions">
              {step > 1 && (
                <button
                  className="secondary-button"
                  type="button"
                  onClick={() =>
                    setStep((current) => current - 1)
                  }
                >
                  Back
                </button>
              )}

              <button
                className="secondary-button"
                type="button"
                disabled={busy || !form.patient_id}
                onClick={() => void saveDraft()}
              >
                Save draft
              </button>

              {step < 5 ? (
                <button
                  className="primary-button"
                  type="button"
                  disabled={
                    loading ||
                    !!patientLoadError ||
                    (step === 1 && !form.patient_id)
                  }
                  onClick={() =>
                    setStep((current) => current + 1)
                  }
                >
                  Continue
                </button>
              ) : (
                <button
                  className="primary-button"
                  type="submit"
                  disabled={busy || !form.patient_id}
                >
                  {busy
                    ? "Saving…"
                    : editingId
                      ? "Save Draft"
                      : "Create Summary Draft"}
                </button>
              )}
            </div>
          </form>
        </section>
      </section>
    </main>
  );
}
