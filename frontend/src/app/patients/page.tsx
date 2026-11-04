"use client";

import { useMemo, useState } from "react";
import Link from "next/link";

type Patient = { id: string; name: string; age: number; sex: string; bed: string; department: string; diagnosis: string; admitted: string; status: string };
const seed: Patient[] = [
  { id: "SH-2026-0241", name: "Rohan Mehta", age: 54, sex: "Male", bed: "12", department: "General Medicine", diagnosis: "Community-acquired pneumonia", admitted: "29 Oct 2026", status: "Ready for discharge" },
  { id: "SH-2026-0238", name: "Ananya Rao", age: 61, sex: "Female", bed: "07", department: "Endocrinology", diagnosis: "Type 2 diabetes · foot ulcer", admitted: "27 Oct 2026", status: "In care" },
  { id: "SH-2026-0235", name: "Arjun Nair", age: 38, sex: "Male", bed: "03", department: "General Medicine", diagnosis: "Dengue · warning signs", admitted: "25 Oct 2026", status: "Discharged" },
  { id: "SH-2026-0231", name: "Fatima Shaikh", age: 70, sex: "Female", bed: "19", department: "Nephrology", diagnosis: "AKI on CKD stage 3", admitted: "24 Oct 2026", status: "Discharged" },
  { id: "SH-2026-0244", name: "Karan Shah", age: 46, sex: "Male", bed: "21", department: "Cardiology", diagnosis: "Hypertension · chest pain observation", admitted: "01 Nov 2026", status: "In care" },
  { id: "SH-2026-0246", name: "Meera Iyer", age: 32, sex: "Female", bed: "09", department: "Obstetrics", diagnosis: "Postpartum monitoring", admitted: "02 Nov 2026", status: "Ready for discharge" },
];

export default function PatientsPage() {
  const [patients, setPatients] = useState(seed);
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState("All patients");
  const [department, setDepartment] = useState("All departments");
  const [selected, setSelected] = useState<Patient | null>(null);
  const [adding, setAdding] = useState(false);
  const [form, setForm] = useState({ name: "", age: "", sex: "", bed: "", department: "General Medicine", diagnosis: "" });
  const departments = useMemo(() => ["All departments", ...Array.from(new Set(patients.map(p => p.department)))], [patients]);
  const filtered = useMemo(() => patients.filter(p => [p.name, p.id, p.bed, p.diagnosis, p.department].join(" ").toLowerCase().includes(query.toLowerCase()) && (status === "All patients" || p.status === status) && (department === "All departments" || p.department === department)), [patients, query, status, department]);

  function addPatient(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const patient: Patient = { id: "SH-2026-" + String(250 + patients.length).padStart(4, "0"), name: form.name.trim(), age: Number(form.age), sex: form.sex, bed: form.bed, department: form.department, diagnosis: form.diagnosis.trim(), admitted: "04 Nov 2026", status: "In care" };
    setPatients(current => [patient, ...current]);
    setAdding(false);
    setForm({ name: "", age: "", sex: "", bed: "", department: "General Medicine", diagnosis: "" });
  }

  return <div className="app-shell patients-route">
    <aside className="sidebar">
      <Link className="brand" href="/"><span className="brand-mark"><span/><span/><span/><span/></span><span className="brand-name">discharge<span>summary</span></span></Link>
      <div className="hospital-switcher"><div className="hospital-avatar">SH</div><div className="hospital-copy"><strong>Silverline Hospital</strong><span>General Medicine · Unit II</span></div></div>
      <nav className="side-nav" aria-label="Main navigation">
        <p className="nav-heading">WORKSPACE</p>
        <Link className="nav-link" href="/"><span>▦</span><span>Overview</span></Link>
        <Link className="nav-link active" href="/patients"><span>♙</span><span>Patients</span></Link>
        <Link className="nav-link" href="/#patients"><span>▤</span><span>Discharge summaries</span></Link>
        <Link className="nav-link" href="/#patients"><span>◷</span><span>Activity history</span></Link>
        <p className="nav-heading nav-spaced">HOSPITAL</p>
        <Link className="nav-link" href="/#patients"><span>▧</span><span>Templates</span></Link>
        <Link className="nav-link" href="/#patients"><span>⌂</span><span>Hospital profile</span></Link>
        <Link className="nav-link" href="/#patients"><span>♧</span><span>Team & permissions</span></Link>
      </nav>
      <div className="sidebar-bottom"><div className="help-card"><strong>Need a hand?</strong><p>Our clinical onboarding team is here to help.</p><a href="mailto:support@dischargesummary.in">Contact support ↗</a></div><div className="profile-row"><div className="profile-avatar">AM</div><div className="profile-copy"><strong>Dr. A. Mehta</strong><span>Consultant · Doctor</span></div></div></div>
    </aside>
    <main className="main-area">
      <header className="topbar"><div className="breadcrumb"><Link href="/">Workspace</Link><span>/</span><strong>Patients</strong></div><div className="topbar-actions"><span className="system-status"><i/> All systems normal</span><div className="topbar-date">Tuesday, 4 November 2026</div></div></header>
      <div className="content-wrap">
        <div className="patients-page-heading"><div><p className="eyebrow">WORKSPACE · PATIENT DIRECTORY</p><h1>Patients<span>.</span></h1><p className="welcome-subtitle">Find patient records and keep every discharge moving.</p></div><button className="primary-button" onClick={() => setAdding(true)}>＋ Add patient</button></div>
        <section className="patient-summary-strip">
          <div><span className="summary-label">Total patients</span><strong>{patients.length.toString().padStart(2, "0")}</strong><small>In this unit&apos;s workspace</small></div>
          <div><span className="summary-label">In care</span><strong>{patients.filter(p => p.status === "In care").length.toString().padStart(2, "0")}</strong><small>Currently admitted</small></div>
          <div><span className="summary-label">Ready for discharge</span><strong>{patients.filter(p => p.status === "Ready for discharge").length.toString().padStart(2, "0")}</strong><small>Draft can be prepared</small></div>
          <div><span className="summary-label">Discharged</span><strong>{patients.filter(p => p.status === "Discharged").length.toString().padStart(2, "0")}</strong><small>Recently completed</small></div>
        </section>
        <section className="panel directory-panel">
          <div className="directory-title"><div><p className="eyebrow">SILVERLINE HOSPITAL · UNIT II</p><h2>Patient directory</h2><p className="panel-subtitle">Patient information shown here is synthetic demo data.</p></div><span className="directory-count">{filtered.length} records</span></div>
          <div className="directory-toolbar"><label className="search-box"><span>⌕</span><input value={query} onChange={e => setQuery(e.target.value)} placeholder="Search name, patient ID, bed or diagnosis..." aria-label="Search patient directory"/></label><select value={status} onChange={e => setStatus(e.target.value)} aria-label="Filter by status"><option>All patients</option><option>In care</option><option>Ready for discharge</option><option>Discharged</option></select><select value={department} onChange={e => setDepartment(e.target.value)} aria-label="Filter by department">{departments.map(d => <option key={d}>{d}</option>)}</select></div>
          <div className="table-scroll"><table className="patient-table directory-table"><thead><tr><th>PATIENT</th><th>PATIENT ID</th><th>DEPARTMENT / BED</th><th>PRIMARY DIAGNOSIS</th><th>ADMISSION DATE</th><th>STATUS</th><th/></tr></thead><tbody>{filtered.map(p => <tr key={p.id} onClick={() => setSelected(p)} className="clickable-row"><td><div className="patient-cell"><span className="patient-initials">{p.name.split(" ").map(x => x[0]).slice(0,2).join("")}</span><span><strong>{p.name}</strong><small>{p.age} years · {p.sex}</small></span></div></td><td className="patient-id">{p.id}</td><td>{p.department}<small className="cell-subline">Bed {p.bed}</small></td><td className="diagnosis-cell">{p.diagnosis}</td><td>{p.admitted}</td><td><span className={"status-badge " + (p.status === "Discharged" ? "green" : p.status === "Ready for discharge" ? "amber" : "slate")}><i/>{p.status}</span></td><td><button className="row-more" aria-label={"View " + p.name} onClick={e => { e.stopPropagation(); setSelected(p); }}>↗</button></td></tr>)}</tbody></table>{filtered.length === 0 && <div className="empty-state">No patient records match these filters. Try a different search.</div>}</div>
          <div className="table-bottom"><span>Showing {filtered.length} of {patients.length} patient records</span><span>Updated just now</span></div>
        </section>
        <div className="clinical-note"><span>i</span><p>Patient records are scoped to the selected hospital and unit. Access controls and persistent storage will be connected in the backend milestone.</p></div>
        <footer className="page-footer"><span>© 2026 Discharge Summary</span><span>Clinical decisions stay with clinicians.</span><a href="mailto:support@dischargesummary.in">Help & support</a></footer>
      </div>
    </main>
    {selected && <div className="drawer-backdrop" onMouseDown={e => { if (e.target === e.currentTarget) setSelected(null); }}><aside className="patient-drawer" aria-label="Patient details"><button className="drawer-close" onClick={() => setSelected(null)} aria-label="Close details">×</button><p className="eyebrow">PATIENT OVERVIEW</p><div className="drawer-patient-avatar">{selected.name.split(" ").map(x => x[0]).slice(0,2).join("")}</div><h2>{selected.name}</h2><p className="drawer-id">{selected.id}</p><span className={"status-badge " + (selected.status === "Discharged" ? "green" : selected.status === "Ready for discharge" ? "amber" : "slate")}>{selected.status}</span><div className="drawer-section"><h3>Patient information</h3><div className="detail-grid"><div><small>Age / sex</small><strong>{selected.age} years · {selected.sex}</strong></div><div><small>Bed</small><strong>{selected.bed}</strong></div><div><small>Department</small><strong>{selected.department}</strong></div><div><small>Admission date</small><strong>{selected.admitted}</strong></div></div></div><div className="drawer-section"><h3>Primary diagnosis</h3><p className="drawer-diagnosis">{selected.diagnosis}</p></div><div className="drawer-actions"><Link href="/create-summary" className="primary-button">Start discharge summary ↗</Link><button className="secondary-button" onClick={() => setSelected(null)}>Close details</button></div><p className="drawer-disclaimer">Demo record only. Confirm patient identity and clinical information in the hospital record before use.</p></aside></div>}
    {adding && <div className="modal-backdrop" onMouseDown={e => { if (e.target === e.currentTarget) setAdding(false); }}><form className="add-patient-modal" onSubmit={addPatient}><div className="modal-heading"><div><p className="eyebrow">PATIENT DIRECTORY</p><h2>Add a patient</h2><p className="panel-subtitle">Create a temporary demo record for this session.</p></div><button type="button" className="drawer-close" onClick={() => setAdding(false)} aria-label="Close">×</button></div><div className="form-grid"><label className="form-field form-wide">Full name<input required value={form.name} onChange={e => setForm({ ...form, name: e.target.value })} placeholder="Enter patient's name"/></label><label className="form-field">Age<input required type="number" min="0" max="120" value={form.age} onChange={e => setForm({ ...form, age: e.target.value })} placeholder="Age"/></label><label className="form-field">Sex<select required value={form.sex} onChange={e => setForm({ ...form, sex: e.target.value })}><option value="">Select</option><option>Female</option><option>Male</option><option>Other</option><option>Prefer not to say</option></select></label><label className="form-field">Bed / room<input required value={form.bed} onChange={e => setForm({ ...form, bed: e.target.value })} placeholder="e.g. 14"/></label><label className="form-field">Department<select value={form.department} onChange={e => setForm({ ...form, department: e.target.value })}><option>General Medicine</option><option>Cardiology</option><option>Endocrinology</option><option>Nephrology</option><option>Obstetrics</option><option>Orthopaedics</option><option>Paediatrics</option><option>Surgery</option></select></label><label className="form-field form-wide">Primary diagnosis<input required value={form.diagnosis} onChange={e => setForm({ ...form, diagnosis: e.target.value })} placeholder="Enter working diagnosis"/></label></div><div className="modal-footer"><span>Stored in this page session only.</span><button type="button" className="secondary-button" onClick={() => setAdding(false)}>Cancel</button><button type="submit" className="primary-button">＋ Add patient</button></div></form></div>}
  </div>;
}
