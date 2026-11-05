"use client";

import { FormEvent, useEffect, useState } from "react";
import Link from "next/link";

const API = (process.env.NEXT_PUBLIC_API_BASE_URL || "http://127.0.0.1:8000").replace(/\/$/, "");
type Patient = { id: string; patient_code: string; name: string; phone: string; email: string | null; created_at: string };

export default function PatientsPage() {
  const [patients, setPatients] = useState<Patient[]>([]);
  const [adding, setAdding] = useState(false);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [form, setForm] = useState({ name: "", phone: "", email: "" });
  async function load() {
    const response = await fetch(API + "/v1/patients", { credentials: "include" });
    if (response.status === 401) { window.location.assign("/login"); throw new Error("Please sign in to continue."); }
    if (!response.ok) throw new Error("Unable to load your patient records.");
    setPatients(await response.json());
  }
  useEffect(() => { void load().catch(e=>setNotice(e.message)); }, []);
  async function addPatient(event: FormEvent) {
    event.preventDefault(); setBusy(true); setNotice("");
    try {
      const response = await fetch(API + "/v1/patients", { method: "POST", credentials: "include", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name: form.name, phone: form.phone, email: form.email || null }) });
      const data = await response.json(); if (!response.ok) throw new Error(data.detail || "Patient could not be created.");
      setPatients(current=>[data,...current]); setForm({name:"",phone:"",email:""}); setAdding(false);
    } catch(e) { setNotice(e instanceof Error ? e.message : "Could not add patient."); }
    finally { setBusy(false); }
  }
  return <main className="patient-workspace">
    <header className="patient-workspace-header"><Link className="brand" href="/"><span className="brand-mark"><span/><span/><span/><span/></span><span className="brand-name">discharge<span>summary</span></span></Link><button className="role-back" onClick={async()=>{await fetch(API+"/v1/auth/logout",{method:"POST",credentials:"include"});window.location.assign("/login");}}>Sign out ↗</button></header>
    <section className="patient-workspace-content">
      <p className="eyebrow">YOUR PRIVATE WORKSPACE</p><h1>Your patients<span>.</span></h1><p className="patient-workspace-lead">Create a patient record, then open it to prepare their discharge summary.</p>
      <div className="patient-workspace-toolbar"><div><strong>{patients.length.toString().padStart(2,"0")}</strong><span>Patients in your workspace</span></div><button className="primary-button" onClick={()=>setAdding(true)}>＋ Add patient</button></div>
      {notice && <p className="management-notice" role="status">{notice}</p>}
      {patients.length ? <div className="patient-card-grid">{patients.map(patient=><Link href={"/create-summary?patient_id="+patient.id} className="patient-record-card" key={patient.id}><span className="patient-card-mark">{patient.name.split(" ").map(x=>x[0]).slice(0,2).join("").toUpperCase()}</span><span className="patient-card-code">{patient.patient_code}</span><strong>{patient.name}</strong><span>{patient.phone}</span>{patient.email && <span>{patient.email}</span>}<span className="patient-card-action">Create discharge summary <b>↗</b></span></Link>)}</div> : <div className="patient-empty"><span>＋</span><h2>No patients yet</h2><p>Add your first patient to begin a discharge summary.</p><button className="primary-button" onClick={()=>setAdding(true)}>Add first patient</button></div>}
    </section>
    {adding && <div className="modal-backdrop" onMouseDown={e=>{if(e.target===e.currentTarget)setAdding(false);}}><form className="add-patient-modal patient-simple-form" onSubmit={addPatient}><div className="modal-heading"><div><p className="eyebrow">PATIENT RECORD</p><h2>Add a patient</h2><p className="panel-subtitle">Only you can see this patient's record.</p></div><button type="button" className="drawer-close" onClick={()=>setAdding(false)}>×</button></div><label className="form-field">Patient full name<input required value={form.name} onChange={e=>setForm({...form,name:e.target.value})} placeholder="Enter full name"/></label><label className="form-field">Mobile number<input required type="tel" value={form.phone} onChange={e=>setForm({...form,phone:e.target.value})} placeholder="+91 98765 43210"/></label><label className="form-field">Email address<input type="email" value={form.email} onChange={e=>setForm({...form,email:e.target.value})} placeholder="patient@example.com"/></label><div className="modal-footer"><button type="button" className="secondary-button" onClick={()=>setAdding(false)}>Cancel</button><button className="primary-button" disabled={busy}>{busy?"Saving…":"Create patient"}</button></div></form></div>}
  </main>;
}
