"use client";
import { FormEvent, useEffect, useState } from "react";
import Link from "next/link";
import { Icon } from "../lib/Icon";
import { WorkspaceHeader } from "../lib/WorkspaceHeader";
import { apiErrorMessage } from "../lib/api-error.js";

const API = (process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000").replace(/\/$/, "");
type Patient = { id: string; patient_code: string; name: string; phone: string; email: string | null; created_at: string };

export default function PatientsPage() {
  const [patients, setPatients] = useState<Patient[]>([]);
  const [adding, setAdding] = useState(false);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [form, setForm] = useState({ name: "", phone: "", email: "" });

  async function load() {
    const response = await fetch(API + "/v1/patients", { credentials: "include", cache: "no-store" });
    if (response.status === 401) { window.location.assign("/login"); throw new Error("Please sign in to continue."); }
    if (!response.ok) throw new Error(await apiErrorMessage(response, "Unable to load your hospital patient records."));
    setPatients(await response.json());
  }
  useEffect(() => { void load().catch(error => setNotice(error.message)); }, []);

  async function addPatient(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    setBusy(true); setNotice("");
    try {
      const response = await fetch(API + "/v1/patients", {
        method: "POST", credentials: "include", cache: "no-store",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: form.name.trim(), phone: form.phone.trim(), email: form.email.trim() || null }),
      });
      const data = await response.json().catch(() => null);
      if (!response.ok) {
        const message = await apiErrorMessage(response, "Patient could not be created.");
        throw new Error(message);
      }
      if (!data || typeof data.id !== "string") {
        throw new Error("The server returned an unexpected response. Please refresh and try again.");
      }
      setPatients(current => [data, ...current]);
      setForm({ name: "", phone: "", email: "" }); setAdding(false);
    } catch (error) { setNotice(error instanceof Error ? error.message : "Could not add patient."); }
    finally { setBusy(false); }
  }

  return <main className="patient-workspace">
    <WorkspaceHeader active="patients"/>
    <section className="patient-workspace-content">
      <p className="eyebrow">HOSPITAL WORKSPACE</p>
      <h1>Patient directory<span>.</span></h1>
      <p className="patient-workspace-lead">Manage your hospital&apos;s patient records and start a discharge summary whenever you are ready.</p>
      <div className="patient-workspace-toolbar">
        <div><strong>{patients.length.toString().padStart(2, "0")}</strong><span>Patients in this hospital</span></div>
        <div className="patient-toolbar-actions">
          <Link href="/create-summary" className="secondary-button"><Icon name="file-plus" size={16}/> Create summary</Link>
          <button className="primary-button" onClick={() => setAdding(true)}><Icon name="plus" size={17}/> Add patient</button>
        </div>
      </div>
      {notice && <p className="management-notice" role="status">{notice}</p>}
      {patients.length ? <div className="patient-card-grid">{patients.map(patient => <article className="patient-record-card" key={patient.id}>
        <div className="patient-card-top"><span className="patient-card-mark">{patient.name.split(" ").map(x => x[0]).slice(0, 2).join("").toUpperCase()}</span><span className="patient-card-code">{patient.patient_code}</span></div>
        <strong>{patient.name}</strong>
        <span><Icon name="user-round" size={14}/> {patient.phone}</span>
        {patient.email && <span><Icon name="mail" size={14}/> {patient.email}</span>}
        <div className="patient-card-actions"><Link href={"/create-summary?patient_id=" + patient.id} className="patient-card-action">Create summary <Icon name="arrow-up-right" size={16}/></Link><Link href={"/create-summary?patient_id=" + patient.id} className="patient-card-open" aria-label={"Open summary workflow for " + patient.name}><Icon name="arrow-right" size={17}/></Link></div>
      </article>)}</div> : <div className="patient-empty">
        <span><Icon name="users" size={25}/></span><h2>No patients yet</h2><p>Add the first patient record to this hospital workspace, then start a discharge summary.</p>
        <button className="primary-button" onClick={() => setAdding(true)}><Icon name="plus" size={17}/> Add first patient</button>
      </div>}
    </section>
    {adding && <div className="modal-backdrop" onMouseDown={event => { if (event.target === event.currentTarget) setAdding(false); }}>
      <form className="add-patient-modal patient-simple-form" onSubmit={addPatient}>
        <div className="modal-heading"><div><p className="eyebrow">PATIENT RECORD</p><h2>Add a patient</h2><p className="panel-subtitle">This record will belong to the current hospital workspace.</p></div>
          <button type="button" className="drawer-close" aria-label="Close dialog" onClick={() => setAdding(false)}><Icon name="x" size={18}/></button>
        </div>
        <label className="form-field">Patient full name<input required minLength={2} maxLength={160} value={form.name} onChange={event => setForm({ ...form, name: event.target.value })} placeholder="Enter full name"/></label>
        <label className="form-field">Mobile number<input required type="tel" value={form.phone} onChange={event => setForm({ ...form, phone: event.target.value })} placeholder="+91 98765 43210"/></label>
        <label className="form-field">Email address<input type="email" value={form.email} onChange={event => setForm({ ...form, email: event.target.value })} placeholder="patient@example.com"/></label>
        <div className="modal-footer"><button type="button" className="secondary-button" onClick={() => setAdding(false)}>Cancel</button><button className="primary-button" disabled={busy}>{busy ? "Saving…" : <><Icon name="check" size={16}/> Create patient</>}</button></div>
      </form>
    </div>}
  </main>;
}
