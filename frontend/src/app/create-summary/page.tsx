"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { Icon } from "../lib/Icon";
import { apiErrorMessage } from "../lib/api-error.js";

type Patient = { id: string; patient_code: string; name: string; phone: string; email: string | null; created_at: string };
const API = (process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000").replace(/\/$/, "");

export default function CreateSummaryPage() {
  const [patients, setPatients] = useState<Patient[]>([]);
  const [patient, setPatient] = useState("");
  const [patientLoading, setPatientLoading] = useState(true);
  const [patientLoadError, setPatientLoadError] = useState("");
  const [template, setTemplate] = useState("Standard hospital discharge");
  const [notes, setNotes] = useState("");
  const [files, setFiles] = useState<File[]>([]);
  const [audio, setAudio] = useState<File[]>([]);
  const [saved, setSaved] = useState(false);
  const selected = patients.find(p => p.id === patient) || null;
  useEffect(() => {
    let cancelled = false;

    async function loadPatients() {
      try {
        const response = await fetch(API + "/v1/patients", {
          credentials: "include",
          cache: "no-store",
        });

        if (response.status === 401) {
          window.location.assign("/login");
          return;
        }
        if (!response.ok) {
          throw new Error(await apiErrorMessage(response, "Unable to load your patient list."));
        }

        const rows = (await response.json()) as Patient[];
        if (!cancelled) {
          setPatients(rows);
          const requested = new URLSearchParams(window.location.search).get("patient_id");
          const requestedPatient = rows.find((row) => row.id === requested);
          setPatient(requestedPatient?.id || rows[0]?.id || "");
          setPatientLoadError("");
        }
      } catch (error) {
        if (!cancelled) {
          setPatients([]);
          setPatientLoadError(error instanceof Error ? error.message : "Unable to load your patient list.");
        }
      } finally {
        if (!cancelled) setPatientLoading(false);
      }
    }

    void loadPatients();
    return () => {
      cancelled = true;
    };
  }, []);
  const addFiles = (list: FileList | null, kind: "reports" | "audio") => {
    if (!list) return;
    const items = Array.from(list);
    if (kind === "reports") setFiles(current => [...current, ...items]);
    else setAudio(current => [...current, ...items]);
  };
  return <div className="app-shell create-route">
    <aside className="sidebar">
      <Link className="brand" href="/patients"><span className="brand-mark"><span/><span/><span/><span/></span><span className="brand-name">discharge<span>summary</span></span></Link>
      <div className="hospital-switcher"><div className="hospital-avatar">PW</div><div className="hospital-copy"><strong>Personal workspace</strong><span>Your private patient records</span></div></div>
      <nav className="side-nav" aria-label="Main navigation">
        <p className="nav-heading">WORKSPACE</p>
        <Link className="nav-link" href="/patients"><Icon name="users" size={18}/><span>Patients</span></Link>
        <Link className="nav-link active" href="/create-summary"><Icon name="file-plus" size={18}/><span>Create summary</span></Link>
      </nav>
      <div className="sidebar-bottom">
        <div className="help-card"><strong>Need a hand?</strong><p>Our clinical onboarding team is here to help.</p><a href="mailto:support@dischargesummary.in">Contact support <Icon name="arrow-up-right" size={13}/></a></div>
        <div className="profile-row"><div className="profile-avatar">DS</div><div className="profile-copy"><strong>Hospital workspace</strong><span>Secure clinical records</span></div></div>
      </div>
    </aside>
    <main className="main-area">
      <header className="topbar"><div className="breadcrumb"><Link href="/patients">Patients</Link><span>/</span><strong>New discharge summary</strong></div><div className="topbar-actions"><span className="system-status"><i/> All systems normal</span><Link className="topbar-nav-link" href="/patients"><Icon name="users" size={15}/> Patient directory</Link><button className="topbar-signout" type="button" onClick={async () => { try { await fetch(API + "/v1/auth/logout", { method: "POST", credentials: "include" }); } catch { /* Continue to sign-in if the network is unavailable. */ } window.location.assign("/login"); }}><Icon name="log-out" size={15}/> Sign out</button></div></header>
      <div className="content-wrap">
        <div className="create-heading"><div><p className="eyebrow">DOCUMENTATION · NEW WORKFLOW</p><h1>Create discharge summary<span>.</span></h1><p className="welcome-subtitle">Bring the patient&apos;s clinical information together before preparing a draft.</p></div><Link href="/patients" className="secondary-button"><Icon name="chevron-left" size={16}/> Back to patients</Link></div>
        <div className="workflow-steps"><div className="workflow-step current"><span>1</span><div><strong>Patient & source files</strong><small>Choose the case and add information</small></div></div><div className="workflow-line"/><div className="workflow-step"><span>2</span><div><strong>Review extracted details</strong><small>Verify clinical facts and sources</small></div></div><div className="workflow-line"/><div className="workflow-step"><span>3</span><div><strong>Prepare summary</strong><small>Draft for clinician review</small></div></div></div>
        <div className="create-layout">
          <section className="panel create-main-panel">
            <div className="create-section-heading"><div><p className="eyebrow">STEP 01</p><h2>Patient & documentation</h2></div><span className="required-note">* Required</span></div>
            {patientLoading ? <p>Loading your patients…</p> : patientLoadError ? <div className="intake-feedback" role="alert">{patientLoadError} <button type="button" onClick={() => window.location.reload()}>Retry</button></div> : patients.length ? <><label className="create-field">Select patient <span>*</span><select value={patient} onChange={e => setPatient(e.target.value)}>{patients.map(p => <option key={p.id} value={p.id}>{p.name} — {p.patient_code}</option>)}</select></label>{selected && <div className="selected-patient-card"><div className="patient-initials">{selected.name.split(" ").map(x => x[0]).slice(0,2).join("")}</div><div><strong>{selected?.name || "No patient selected"}</strong><p>{selected.phone}{selected.email ? " · " + selected.email : ""}</p><small>{selected.patient_code}</small></div><span className="selected-check">✓</span></div>}</> : <div className="intake-feedback">You have no patients yet. <Link href="/patients">Create a patient first ↗</Link></div>}
            <label className="create-field">Discharge summary template <span>*</span><select value={template} onChange={e => setTemplate(e.target.value)}><option>Standard hospital discharge</option><option>Medicine department discharge</option><option>Surgical discharge</option><option>Obstetrics discharge</option></select><small>Hospital templates and custom branding will be managed in Template Settings.</small></label>
            <div className="create-divider"/>
            <div className="upload-section"><div><p className="eyebrow">SOURCE DOCUMENTS</p><h3>Upload reports & records</h3><p>Add investigation reports, prescriptions, progress notes or scanned documents.</p></div><label className="upload-drop"><input type="file" multiple accept=".pdf,.png,.jpg,.jpeg,.doc,.docx" onChange={e => addFiles(e.target.files, "reports")}/><span className="upload-symbol"><Icon name="upload" size={20}/></span><strong>Choose files or drag them here</strong><small>PDF, DOCX, JPG or PNG · multiple files supported</small></label>{files.length > 0 && <div className="selected-files">{files.map((f, i) => <div key={f.name + i}><Icon name="file-text" size={17}/><span>{f.name}<small>{(f.size / 1024 / 1024).toFixed(2)} MB</small></span><button type="button" onClick={() => setFiles(current => current.filter((_, index) => index !== i))}>×</button></div>)}</div>}</div>
            <div className="create-divider"/>
            <div className="upload-section"><div><p className="eyebrow">VOICE NOTES</p><h3>Add an audio recording</h3><p>Attach a clinician&apos;s recorded handover or case notes for later transcription.</p></div><label className="audio-upload"><input type="file" multiple accept="audio/*" onChange={e => addFiles(e.target.files, "audio")}/><Icon name="plus" size={17}/><strong>Upload audio recording</strong><small>MP3, WAV, M4A and other audio formats</small></label>{audio.length > 0 && <div className="selected-files">{audio.map((f, i) => <div key={f.name + i}><Icon name="mic" size={17}/><span>{f.name}<small>{(f.size / 1024 / 1024).toFixed(2)} MB</small></span><button type="button" onClick={() => setAudio(current => current.filter((_, index) => index !== i))}>×</button></div>)}</div>}</div>
            <div className="create-divider"/>
            <label className="create-field">Additional clinical notes<textarea rows={5} value={notes} onChange={e => setNotes(e.target.value)} placeholder="Add relevant handover notes, clinical course, pending investigations or other context..."/><small>Do not include information that is not verified in the patient&apos;s clinical record.</small></label>
            <div className="create-actions"><Link href="/patients" className="secondary-button">Cancel</Link><button className="primary-button" onClick={() => setSaved(true)} disabled={!selected}>Save intake details</button></div>
            {saved && <div className="intake-feedback" role="status">Intake details are staged in this browser session. Secure upload, transcription and AI extraction are not connected yet.</div>}
          </section>
          <aside className="create-aside"><div className="panel safety-panel"><span className="safety-mark"><Icon name="shield-check" size={20}/></span><h3>Clinical review stays in control</h3><p>Uploaded material will be treated as source evidence. AI-generated content must be checked and approved by an authorized clinician before it becomes a final discharge summary.</p></div><div className="panel intake-overview"><p className="eyebrow">YOUR INTAKE</p><h3>At a glance</h3><div><span>Patient</span><strong>{selected?.name || "No patient selected"}</strong></div><div><span>Template</span><strong>{template}</strong></div><div><span>Report files</span><strong>{files.length}</strong></div><div><span>Audio files</span><strong>{audio.length}</strong></div><div><span>Clinical notes</span><strong>{notes.trim() ? "Added" : "Not added"}</strong></div></div><p className="demo-warning">Intake is still a staging step. Secure file upload, transcription and summary generation are not yet connected.</p></aside>
        </div>
      </div>
    </main>
  </div>;
}
