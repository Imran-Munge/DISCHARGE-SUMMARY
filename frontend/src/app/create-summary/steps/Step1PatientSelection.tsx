"use client";

import { Icon } from "@/app/lib/Icon";
import type { Patient, Encounter } from "../types";

const API = (process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000").replace(/\/$/, "");

interface Step1PatientSelectionProps {
  patientId: string;
  setPatientId: (id: string) => void;
  selectedPatient: Patient | null;
  encounter: { patient: Patient; id: string } | null;
  step: number;
  setStep: (step: number) => void;
  busy: boolean;
  loading: boolean;
  patients: Patient[];
  continueFromPatient: () => Promise<void>;
  notice: string;
  setNotice: (notice: string) => void;
}

export function Step1PatientSelection({
  patientId,
  setPatientId,
  selectedPatient,
  encounter,
  step,
  setStep,
  busy,
  loading,
  patients,
  continueFromPatient,
  notice,
  setNotice,
}: Step1PatientSelectionProps) {
  if (step !== 1) return null;

  return (
    <div>
      <header className="summary-panel-header">
        <div className="summary-panel-title">
          <p className="summary-panel-eyebrow eyebrow">STEP 1 · PATIENT</p>
          <h2>Select a patient</h2>
        </div>
      </header>
      <div className="summary-panel-body">
        {loading ? (
          <p>Loading your patients…</p>
        ) : patients.length > 0 ? (
          <>
            <label className="create-field">
              Patient
              <select value={patientId} onChange={(event) => setPatientId(event.target.value)}>
                <option value="">Choose a patient</option>
                {patients.map((patient) => (
                  <option key={patient.id} value={patient.id}>
                    {patient.name} — {patient.patient_code}
                  </option>
                ))}
              </select>
            </label>
            {selectedPatient && (
              <div className="selected-patient-card">
                <div className="selected-patient-avatar">
                  {selectedPatient.photo_url ? (
                    <img src={API + selectedPatient.photo_url} alt={selectedPatient.name + " patient photo"} />
                  ) : (
                    selectedPatient.name.split(" ").map((part) => part[0]).slice(0, 2).join("")
                  )}
                </div>
                <div className="selected-patient-info">
                  <strong>{selectedPatient.name}</strong>
                  <p>{selectedPatient.patient_code}</p>
                  <small>{selectedPatient.phone}</small>
                </div>
                <span className="selected-patient-check"><Icon name="check" size={16} /></span>
              </div>
            )}
          </>
        ) : (
          <div className="intake-feedback">No patients are available yet. Add a patient to begin.</div>
        )}

        {!loading && patients.length === 0 && (
          <div className="intake-feedback">No patients are available. Create a patient in the Patient Directory before starting a discharge summary.</div>
        )}
        <div className="create-actions">
          <button className="primary-button" type="button" onClick={() => void continueFromPatient()} disabled={!selectedPatient || busy || loading}>
            {busy ? "Preparing encounter…" : "Continue to documents"} <Icon name="arrow-right" size={16} />
          </button>
        </div>
        {encounter && patientId !== encounter.patient.id && (
          <p className="summary-help">Changing the patient starts a separate encounter. The existing draft and its files remain with {encounter.patient.name}.</p>
        )}
        {notice && <div className="intake-feedback" role="status">{notice}</div>}
      </div>
    </div>
  );
}
