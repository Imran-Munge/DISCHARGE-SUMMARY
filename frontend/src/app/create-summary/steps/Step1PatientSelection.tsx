"use client";

import { useRef, useState } from "react";
import Link from "next/link";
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
  newPatientOpen: boolean;
  setNewPatientOpen: React.Dispatch<React.SetStateAction<boolean>>;
  newPatientName: string;
  setNewPatientName: (name: string) => void;
  newPatientPhone: string;
  setNewPatientPhone: (phone: string) => void;
  newPatientEmail: string;
  setNewPatientEmail: (email: string) => void;
  createPatient: () => Promise<void>;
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
  newPatientOpen,
  setNewPatientOpen,
  newPatientName,
  setNewPatientName,
  newPatientPhone,
  setNewPatientPhone,
  newPatientEmail,
  setNewPatientEmail,
  createPatient,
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

        <button className="secondary-button add-patient-button" type="button" onClick={() => setNewPatientOpen((open: boolean) => !open)}>
          <Icon name="plus" size={16} /> {newPatientOpen ? "Close new patient form" : "Add a new patient"}
        </button>
        {newPatientOpen && (
          <form className="summary-new-patient" onSubmit={(event) => { event.preventDefault(); void createPatient(); }}>
            <label className="create-field">Patient name<input required minLength={2} maxLength={200} value={newPatientName} onChange={(event) => setNewPatientName(event.target.value)} /></label>
            <label className="create-field">Phone number<input required minLength={7} maxLength={32} value={newPatientPhone} onChange={(event) => setNewPatientPhone(event.target.value)} placeholder="Include country code" /></label>
            <label className="create-field">Email <span>Optional</span><input type="email" value={newPatientEmail} onChange={(event) => setNewPatientEmail(event.target.value)} /></label>
            <button className="primary-button" type="submit" disabled={busy}>{busy ? "Saving…" : "Save patient"}</button>
          </form>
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
