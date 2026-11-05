"use client";

import { useEffect, useState } from "react";
import Link from "next/link";

type Patient = { id: string; patient_code: string; name: string; phone: string; email: string | null; created_at: string };
const API = (process.env.NEXT_PUBLIC_API_BASE_URL || "http://127.0.0.1:8000").replace(/\/$/, "");

export default function CreateSummaryPage() {
  const [patients, setPatients] = useState<Patient[]>([]);
  const [patient, setPatient] = useState("");
  const [patientLoading, setPatientLoading] = useState(true);
  const [template, setTemplate] = useState("Standard hospital discharge");
  const [notes, setNotes] = useState("");
  const [files, setFiles] = useState<File[]>([]);
  const [audio, setAudio] = useState<File[]>([]);
  const [saved, setSaved] = useState(false);
  const selected = patients.find(p => p.id === patient) || null;
  useEffect(() => {
    fetch(API + "/v1/patients", { credentials: "include" }).then(async response => { if (response.status === 401) { window.location.assign("/login"); throw new Error("Sign in to continue."); } if (!response.ok) throw new Error("Unable to load your patient list."); return response.json(); }).then((rows: Patient[]) => { setPatients(rows); const requested = new URLSearchParams(window.location.search).get("patient_id"); setPatient(rows.some(row => row.id === requested) ? requested! : rows[0]?.id || ""); }).catch(() => setPatients([])).finally(() => setPatientLoading(false));
  }, []);
  const addFiles = (list: FileList | null, kind: "reports" | "audio") => {
    if (!list) return;
    const items = Array.from(list);
    if (kind === "reports") setFiles(current => [...current, ...items]);
    else setAudio(current => [...current, ...items]);
  };
  return <div className="app-shell create-route">
    <aside className="sidebar">
      <Link className="brand" href="/"><span className="brand-mark"><span/><span/><span/><span/></span><span className="brand-name">discharge<span>summary</span></span></Link>
      <div className="hospital-switcher"><div className="hospital-avatar">PW</div><div className="hospital-copy"><strong>Personal workspace</strong><span>Your private patient records</span></div></div>
      <nav className="side-nav" aria-label="Main navigation"><p className="nav-heading">WORKSPACE</p><Link className="nav-link" href="/"><span>▦</span><span>Overview</span></Link><Link className="nav-link" href="/patients"><span>♙</span><span>Patients</span></Link><Link className="nav-link active" href="/create-summary"><span>＋</span><span>Create summary</span></Link><Link className="nav-link" href="/#patients"><span>▤</span><span>Discharge summaries</span></Link><Link className="nav-link" href="/#patients"><span>◷</span><span>Activity history</span></Link><p className="nav-heading nav-spaced">HOSPITAL</p><Link className="nav-link" href="/#patients"><span>▧</span><span>Templates</span></Link><Link className="nav-link" href="/#patients"><span>⌂</span><span>Hospital profile</span></Link></nav>
      <div className="sidebar-bottom"><div className="help-card"><strong>Need a hand?</strong><p>Our clinical onboarding team is here to help.</p><a href="mailto:support@dischargesummary.in">Contact support ↗</a></div><div className="profile-row"><div className="profile-avatar">AM</div><div className="profile-copy"><strong>Your account</strong><span>Workspace user</span></div></div></div>
    </aside>
    <main className="main-area">
      <header className="topbar"><div className="breadcrumb"><Link href="/">Workspace</Link><span>/</span><strong>New discharge summary</strong></div><div className="topbar-actions"><span className="system-status"><i/> All systems normal</span><div className="topbar-date">Tuesday, 4 November 2026</div></div></header>
      <div className="content-wrap">
        <div className="create-heading"><div><p className="eyebrow">DOCUMENTATION · NEW WORKFLOW</p><h1>Create discharge summary<span>.</span></h1><p className="welcome-subtitle">Bring the patient&apos;s clinical information together before preparing a draft.</p></div><Link href="/patients" className="secondary-button">← Back to patients</Link></div>
        <div className="workflow-steps"><div className="workflow-step current"><span>1</span><div><strong>Patient & source files</strong><small>Choose the case and add information</small></div></div><div className="workflow-line"/><div className="workflow-step"><span>2</span><div><strong>Review extracted details</strong><small>Verify clinical facts and sources</small></div></div><div className="workflow-line"/><div className="workflow-step"><span>3</span><div><strong>Prepare summary</strong><small>Draft for clinician review</small></div></div></div>
        <div className="create-layout">
          <section className="panel create-main-panel">
            <div className="create-section-heading"><div><p className="eyebrow">STEP 01</p><h2>Patient & documentation</h2></div><span className="required-note">* Required</span></div>
            {patientLoading ? <p>Loading your patients…</p> : patients.length ? <><label className="create-field">Select patient <span>*</span><select value={patient} onChange={e => setPatient(e.target.value)}>{patients.map(p => <option key={p.id} value={p.id}>{p.name} — {p.patient_code}</option>)}</select></label>{selected && <div className="selected-patient-card"><div className="patient-initials">{selected.name.split(" ").map(x => x[0]).slice(0,2).join("")}</div><div><strong>{selected?.name || "No patient selected"}</strong><p>{selected.phone}{selected.email ? " · " + selected.email : ""}</p><small>{selected.patient_code}</small></div><span className="selected-check">✓</span></div>}</> : <div className="intake-feedback">You have no patients yet. <Link href="/patients">Create a patient first ↗</Link></div>}
            <label className="create-field">Discharge summary template <span>*</span><select value={template} onChange={e => setTemplate(e.target.value)}><option>Standard hospital discharge</option><option>Medicine department discharge</option><option>Surgical discharge</option><option>Obstetrics discharge</option></select><small>Hospital templates and custom branding will be managed in Template Settings.</small></label>
            <div className="create-divider"/>
            <div className="upload-section"><div><p className="eyebrow">SOURCE DOCUMENTS</p><h3>Upload reports & records</h3><p>Add investigation reports, prescriptions, progress notes or scanned documents.</p></div><label className="upload-drop"><input type="file" multiple accept=".pdf,.png,.jpg,.jpeg,.doc,.docx" onChange={e => addFiles(e.target.files, "reports")}/><span className="upload-symbol">↑</span><strong>Choose files or drag them here</strong><small>PDF, DOCX, JPG or PNG · multiple files supported</small></label>{files.length > 0 && <div className="selected-files">{files.map((f, i) => <div key={f.name + i}><span>▤</span><span>{f.name}<small>{(f.size / 1024 / 1024).toFixed(2)} MB</small></span><button type="button" onClick={() => setFiles(current => current.filter((_, index) => index !== i))}>×</button></div>)}</div>}</div>
            <div className="create-divider"/>
            <div className="upload-section"><div><p className="eyebrow">VOICE NOTES</p><h3>Add an audio recording</h3><p>Attach a clinician&apos;s recorded handover or case notes for later transcription.</p></div><label className="audio-upload"><input type="file" multiple accept="audio/*" onChange={e => addFiles(e.target.files, "audio")}/><span>＋</span><strong>Upload audio recording</strong><small>MP3, WAV, M4A and other audio formats</small></label>{audio.length > 0 && <div className="selected-files">{audio.map((f, i) => <div key={f.name + i}><span>♫</span><span>{f.name}<small>{(f.size / 1024 / 1024).toFixed(2)} MB</small></span><button type="button" onClick={() => setAudio(current => current.filter((_, index) => index !== i))}>×</button></div>)}</div>}</div>
            <div className="create-divider"/>
            <label className="create-field">Additional clinical notes<textarea rows={5} value={notes} onChange={e => setNotes(e.target.value)} placeholder="Add relevant handover notes, clinical course, pending investigations or other context..."/><small>Do not include information that is not verified in the patient&apos;s clinical record.</small></label>
            <div className="create-actions"><Link href="/patients" className="secondary-button">Cancel</Link><button className="primary-button" onClick={() => setSaved(true)} disabled={!selected}>Save intake details →</button></div>
            {saved && <div className="intake-feedback" role="status">Intake details are staged in this browser session. Secure upload, transcription and AI extraction are not connected yet.</div>}
          </section>
          <aside className="create-aside"><div className="panel safety-panel"><span className="safety-mark">✓</span><h3>Clinical review stays in control</h3><p>Uploaded material will be treated as source evidence. AI-generated content must be checked and approved by an authorized clinician before it becomes a final discharge summary.</p></div><div className="panel intake-overview"><p className="eyebrow">YOUR INTAKE</p><h3>At a glance</h3><div><span>Patient</span><strong>{selected?.name || "No patient selected"}</strong></div><div><span>Template</span><strong>{template}</strong></div><div><span>Report files</span><strong>{files.length}</strong></div><div><span>Audio files</span><strong>{audio.length}</strong></div><div><span>Clinical notes</span><strong>{notes.trim() ? "Added" : "Not added"}</strong></div></div><p className="demo-warning">Intake is still a staging step. Secure file upload, transcription and summary generation are not yet connected.</p></aside>
        </div>
      </div>
    </main>
  </div>;
}
