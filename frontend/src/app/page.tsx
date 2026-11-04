"use client";

import { useMemo, useState } from "react";
import Link from "next/link";

const patients = [
  { bed: "12", name: "Rohan Mehta", age: "54 M", diagnosis: "Community-acquired pneumonia", unit: "General Medicine", updated: "12 min ago", status: "Needs review", tone: "amber" },
  { bed: "07", name: "Ananya Rao", age: "61 F", diagnosis: "Type 2 diabetes · foot ulcer", unit: "Endocrinology", updated: "28 min ago", status: "Waiting for reports", tone: "slate" },
  { bed: "03", name: "Arjun Nair", age: "38 M", diagnosis: "Dengue · warning signs", unit: "General Medicine", updated: "Today, 09:40", status: "Signed", tone: "green" },
  { bed: "19", name: "Fatima Shaikh", age: "70 F", diagnosis: "AKI on CKD stage 3", unit: "Nephrology", updated: "Today, 09:12", status: "Signed", tone: "green" },
];

const navGroups = [
  { label: "WORKSPACE", items: [{ icon: "grid", label: "Overview", active: true }, { icon: "users", label: "Patients" }, { icon: "file", label: "Discharge summaries", count: "8" }, { icon: "clock", label: "Activity history" }] },
  { label: "HOSPITAL", items: [{ icon: "layout", label: "Templates" }, { icon: "building", label: "Hospital profile" }, { icon: "shield", label: "Team & invitations" }] },
  { label: "PLATFORM", items: [{ icon: "building", label: "Platform administration" }] },
];

function Icon({ name, size = 18 }: { name: string; size?: number }) {
  const paths: Record<string, React.ReactNode> = {
    grid: <><rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/></>,
    users: <><path d="M16 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"/><circle cx="10" cy="7" r="4"/><path d="M20 21v-2a4 4 0 0 0-3-3.87M16 3.13a4 4 0 0 1 0 7.75"/></>,
    file: <><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6M8 13h8M8 17h8"/></>,
    clock: <><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></>,
    layout: <><rect x="3" y="3" width="18" height="18" rx="2"/><path d="M3 9h18M9 21V9"/></>,
    building: <><rect x="4" y="3" width="16" height="18" rx="2"/><path d="M9 21v-4h6v4M8 7h2m4 0h2M8 11h2m4 0h2"/></>,
    shield: <><path d="M12 22s8-4 8-11V5l-8-3-8 3v6c0 7 8 11 8 11Z"/><path d="m9 12 2 2 4-4"/></>,
    search: <><circle cx="11" cy="11" r="7"/><path d="m20 20-4-4"/></>,
    bell: <><path d="M18 8a6 6 0 0 0-12 0c0 7-3 7-3 9h18c0-2-3-2-3-9M10 21h4"/></>,
    plus: <><path d="M12 5v14M5 12h14"/></>,
    arrow: <><path d="M7 17 17 7M7 7h10v10"/></>,
    upload: <><path d="M12 16V4m-4 4 4-4 4 4"/><path d="M4 16v4h16v-4"/></>,
    more: <><circle cx="5" cy="12" r="1"/><circle cx="12" cy="12" r="1"/><circle cx="19" cy="12" r="1"/></>,
    chevron: <path d="m9 18 6-6-6-6"/>,
    check: <path d="m5 12 4 4L19 6"/>,
    activity: <><path d="M3 12h4l3-8 4 16 3-8h4"/></>,
  };
  return <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">{paths[name] ?? paths.file}</svg>;
}

function HospitalWorkspace() {
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState("All");
  const visiblePatients = useMemo(() => patients.filter((patient) => {
    const matchesQuery = [patient.name, patient.bed, patient.diagnosis, patient.unit].join(" ").toLowerCase().includes(query.toLowerCase());
    const matchesFilter = filter === "All" || patient.status === filter;
    return matchesQuery && matchesFilter;
  }), [query, filter]);

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <Link className="brand" href="/" aria-label="Discharge Summary home">
          <span className="brand-mark"><span/><span/><span/><span/></span>
          <span className="brand-name">discharge<span>summary</span></span>
        </Link>
        <div className="hospital-switcher">
          <div className="hospital-avatar">SH</div>
          <div className="hospital-copy"><strong>Silverline Hospital</strong><span>General Medicine · Unit II</span></div>
          <span className="switch-chevron"><Icon name="chevron" size={15}/></span>
        </div>
        <nav className="side-nav" aria-label="Main navigation">
          {navGroups.map((group) => <div className="nav-group" key={group.label}>
            <p className="nav-heading">{group.label}</p>
            {group.items.map((item) => <a key={item.label} className={`nav-link ${item.active ? "active" : ""}`} href={item.label === "Patients" ? "/patients" : item.label === "Team & permissions" || item.label === "Team & invitations" ? "/team" : item.label === "Platform administration" ? "/platform" : item.active ? "#overview" : "#patients"}>
              <Icon name={item.icon} size={17}/><span>{item.label}</span>{item.count && <small>{item.count}</small>}
            </a>)}
          </div>)}
        </nav>
        <div className="sidebar-bottom">
          <div className="help-card"><span className="help-icon"><Icon name="activity" size={17}/></span><strong>Need a hand?</strong><p>Our clinical onboarding team is here to help.</p><a href="mailto:support@dischargesummary.in">Contact support <Icon name="arrow" size={13}/></a></div>
          <div className="profile-row"><div className="profile-avatar">AM</div><div className="profile-copy"><strong>Dr. A. Mehta</strong><span>Consultant · Doctor</span></div><button className="icon-button" aria-label="Profile options"><Icon name="more"/></button></div>
        </div>
      </aside>

      <main className="main-area" id="overview">
        <header className="topbar">
          <div className="breadcrumb">Workspace <span>/</span> <strong>Overview</strong></div>
          <div className="topbar-actions"><span className="system-status"><i/> All systems normal</span><button className="icon-button notification-button" aria-label="Notifications"><Icon name="bell" size={18}/><i/></button><div className="topbar-date">Tuesday, 4 November 2026</div></div>
        </header>
        <div className="content-wrap">
          <section className="welcome-row">
            <div><p className="eyebrow">TUESDAY · GENERAL MEDICINE</p><h1>Good afternoon, Dr. Mehta<span>.</span></h1><p className="welcome-subtitle">Here&apos;s what&apos;s happening across your unit today.</p></div>
            <a className="primary-button" href="/create-summary"><Icon name="plus" size={17}/> Create discharge summary</a>
          </section>

          <section className="stats-grid" aria-label="Today's activity">
            <article className="stat-card"><div className="stat-top"><span>Today's discharges</span><span className="stat-icon sage"><Icon name="users" size={17}/></span></div><div className="stat-value">12 <span className="stat-trend">+3 <span>vs yesterday</span></span></div><div className="stat-foot">Across 4 departments</div></article>
            <article className="stat-card"><div className="stat-top"><span>Drafts in progress</span><span className="stat-icon sand"><Icon name="file" size={17}/></span></div><div className="stat-value">08</div><div className="stat-foot">3 ready for your review</div></article>
            <article className="stat-card"><div className="stat-top"><span>Awaiting sign-off</span><span className="stat-icon peach"><Icon name="clock" size={17}/></span></div><div className="stat-value">03</div><div className="stat-foot">Requires clinician approval</div></article>
            <article className="stat-card"><div className="stat-top"><span>Completed today</span><span className="stat-icon mint"><Icon name="check" size={17}/></span></div><div className="stat-value">09</div><div className="stat-foot">Signed and ready to export</div></article>
          </section>

          <section className="work-grid">
            <div className="panel priority-panel">
              <div className="panel-heading"><div><p className="eyebrow">YOUR ATTENTION</p><h2>Needs your review</h2></div><span className="count-pill">03 pending</span></div>
              <div className="review-item"><div className="review-symbol amber-symbol">!</div><div className="review-content"><strong>Bed 12 · Rohan Mehta</strong><p>2 items need confirmation in the discharge draft.</p><div className="review-tags"><span>Medication check</span><span>Allergies not documented</span></div></div><a className="text-link" href="#patients">Review <Icon name="arrow" size={14}/></a></div>
              <div className="review-item"><div className="review-symbol blue-symbol"><Icon name="upload" size={16}/></div><div className="review-content"><strong>Bed 07 · Ananya Rao</strong><p>One investigation report is still missing.</p><div className="review-tags"><span>Awaiting report</span></div></div><a className="text-link" href="#patients">Open file <Icon name="arrow" size={14}/></a></div>
              <div className="review-item"><div className="review-symbol amber-symbol">!</div><div className="review-content"><strong>Bed 21 · Karan Shah</strong><p>Conflicting values found in two progress notes.</p><div className="review-tags"><span>Source conflict</span></div></div><a className="text-link" href="#patients">Resolve <Icon name="arrow" size={14}/></a></div>
              <div className="panel-footer"><span>Drafts remain unsigned until a clinician approves them.</span><a href="#patients">View all pending <Icon name="arrow" size={13}/></a></div>
            </div>
            <div className="panel quick-panel">
              <div className="panel-heading"><div><p className="eyebrow">GET STARTED</p><h2>Quick actions</h2></div></div>
              <a className="quick-action" href="#patients"><span className="quick-icon"><Icon name="upload" size={18}/></span><span><strong>Upload case file</strong><small>Add photos, PDFs or reports</small></span><Icon name="chevron" size={16}/></a>
              <a className="quick-action" href="/create-summary"><span className="quick-icon"><Icon name="plus" size={18}/></span><span><strong>Start a new summary</strong><small>Choose a patient and template</small></span><Icon name="chevron" size={16}/></a>
              <a className="quick-action" href="#patients"><span className="quick-icon"><Icon name="layout" size={18}/></span><span><strong>Browse templates</strong><small>Use your unit&apos;s house style</small></span><Icon name="chevron" size={16}/></a>
              <div className="quick-note"><span className="note-check"><Icon name="check" size={13}/></span><span>Every clinical line stays linked to its source. You review and sign before it leaves.</span></div>
            </div>
          </section>

          <section className="panel patients-panel" id="patients">
            <div className="panel-heading patients-heading"><div><p className="eyebrow">UNIT II · GENERAL MEDICINE</p><h2>Recent patient summaries</h2><p className="panel-subtitle">A live view of drafts and discharges in your unit.</p></div><a className="secondary-button" href="#patients">View all patients <Icon name="arrow" size={14}/></a></div>
            <div className="table-toolbar"><div className="search-box"><Icon name="search" size={17}/><input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Search patient, bed or diagnosis..." aria-label="Search patients"/></div><div className="filter-tabs">{["All", "Needs review", "Signed"].map((item) => <button key={item} onClick={() => setFilter(item)} className={filter === item ? "selected" : ""}>{item}</button>)}</div></div>
            <div className="table-scroll"><table className="patient-table"><thead><tr><th>PATIENT / BED</th><th>PRIMARY DIAGNOSIS</th><th>DEPARTMENT</th><th>LAST UPDATED</th><th>STATUS</th><th/></tr></thead><tbody>{visiblePatients.map((patient) => <tr key={patient.bed}><td><div className="patient-cell"><span className="bed-number">{patient.bed}</span><span><strong>{patient.name}</strong><small>{patient.age} · Bed {patient.bed}</small></span></div></td><td>{patient.diagnosis}</td><td>{patient.unit}</td><td className="updated-cell">{patient.updated}</td><td><span className={`status-badge ${patient.tone}`}><i/>{patient.status}</span></td><td><button className="row-more" aria-label={`More options for ${patient.name}`}><Icon name="more" size={17}/></button></td></tr>)}</tbody></table>{visiblePatients.length === 0 && <div className="empty-state">No patients match your search.</div>}</div>
            <div className="table-bottom"><span>Showing {visiblePatients.length} of 24 patients</span><a href="#patients">Open patient list <Icon name="arrow" size={13}/></a></div>
          </section>
          <footer className="page-footer"><span>© 2026 Discharge Summary</span><span>Clinical decisions stay with clinicians.</span><a href="mailto:support@dischargesummary.in">Help & support</a></footer>
        </div>
      </main>
    </div>
  );
}

export default HospitalWorkspace;
