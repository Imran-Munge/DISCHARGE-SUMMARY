"use client";
import { ChangeEvent, FormEvent, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { Icon } from "../lib/Icon";
import { WorkspaceHeader } from "../lib/WorkspaceHeader";
import { apiErrorMessage } from "../lib/api-error.js";
import { PatientPhotoUploadError, createPatientWithOptionalPhoto, uploadPatientPhoto } from "../lib/patient-photo-flow.js";

const API = (process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000").replace(/\/$/, "");
type Patient = { id: string; patient_code: string; name: string; phone: string; email: string | null; created_at: string; photo_url?: string | null };
type PatientEncounter = { id: string; status: string; summary?: { status: string } | null };
type PatientFilter = "all" | "active" | "summaries" | "drafts";
const PHOTO_TYPES = ["image/jpeg", "image/png", "image/webp"];
const PHOTO_MAX_BYTES = 5 * 1024 * 1024;

export default function PatientsPage() {
  const [patients, setPatients] = useState<Patient[]>([]);
  const [archivedPatients, setArchivedPatients] = useState<Patient[]>([]);
  const [showArchived, setShowArchived] = useState(false);
  const [archiveDialog, setArchiveDialog] = useState<{ patient: Patient; action: "archive" | "restore" } | null>(null);
  const [archiveBusy, setArchiveBusy] = useState(false);
  const archiveBusyRef = useRef(false);
  const [encountersByPatient, setEncountersByPatient] = useState<Record<string, PatientEncounter[]>>({});
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState<PatientFilter>("all");
  const [openActions, setOpenActions] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [form, setForm] = useState({ name: "", phone: "", email: "" });
  const [photo, setPhoto] = useState<File | null>(null);
  const [photoPreview, setPhotoPreview] = useState("");
  const photoPreviewUrl = useRef("");
  const [pendingPhotoPatient, setPendingPhotoPatient] = useState<Patient | null>(null);
  const [editingPatient, setEditingPatient] = useState<Patient | null>(null);
  const [editingPhoto, setEditingPhoto] = useState<File | null>(null);
  const [editingPhotoPreview, setEditingPhotoPreview] = useState("");
  const [photoBusy, setPhotoBusy] = useState(false);
  const editingPhotoPreviewUrl = useRef("");
  useEffect(() => () => { if (photoPreviewUrl.current) URL.revokeObjectURL(photoPreviewUrl.current); }, []);
  useEffect(() => () => { if (editingPhotoPreviewUrl.current) URL.revokeObjectURL(editingPhotoPreviewUrl.current); }, []);

  function selectPhoto(event: ChangeEvent<HTMLInputElement>) {
    const selected = event.target.files?.[0];
    event.target.value = "";
    if (!selected) return;
    if (!PHOTO_TYPES.includes(selected.type)) { setNotice("Choose a JPEG, PNG, or WebP photo."); return; }
    if (selected.size > PHOTO_MAX_BYTES) { setNotice("Photo must be 5 MB or smaller."); return; }
    if (photoPreviewUrl.current) URL.revokeObjectURL(photoPreviewUrl.current);
    photoPreviewUrl.current = URL.createObjectURL(selected);
    setNotice(""); setPhoto(selected); setPhotoPreview(photoPreviewUrl.current);
  }

  function clearPhoto() {
    if (photoPreviewUrl.current) URL.revokeObjectURL(photoPreviewUrl.current);
    photoPreviewUrl.current = "";
    setPhoto(null); setPhotoPreview("");
  }
  function closeAddPatient(successful = false) {
    if (pendingPhotoPatient && !successful) {
      setNotice(`${pendingPhotoPatient.name} was created without a photo. Use Add photo on the patient card to upload one later.`);
    } else {
      setNotice("");
    }
    setAdding(false); clearPhoto(); setForm({ name: "", phone: "", email: "" }); setPendingPhotoPatient(null);
  }

  function upsertPatient(patient: Patient) {
    setPatients(current => current.some(item => item.id === patient.id)
      ? current.map(item => item.id === patient.id ? patient : item)
      : [patient, ...current]);
  }

  function openPatientPhoto(patient: Patient) {
    setNotice(""); setEditingPatient(patient); setEditingPhoto(null); setEditingPhotoPreview("");
  }

  function closePatientPhoto() {
    if (editingPhotoPreviewUrl.current) URL.revokeObjectURL(editingPhotoPreviewUrl.current);
    editingPhotoPreviewUrl.current = "";
    setEditingPatient(null); setEditingPhoto(null); setEditingPhotoPreview("");
  }

  function selectExistingPhoto(event: ChangeEvent<HTMLInputElement>) {
    const selected = event.target.files?.[0];
    event.target.value = "";
    if (!selected) return;
    if (!PHOTO_TYPES.includes(selected.type)) { setNotice("Choose a JPEG, PNG, or WebP photo."); return; }
    if (selected.size > PHOTO_MAX_BYTES) { setNotice("Photo must be 5 MB or smaller."); return; }
    if (editingPhotoPreviewUrl.current) URL.revokeObjectURL(editingPhotoPreviewUrl.current);
    editingPhotoPreviewUrl.current = URL.createObjectURL(selected);
    setNotice(""); setEditingPhoto(selected); setEditingPhotoPreview(editingPhotoPreviewUrl.current);
  }

  async function saveExistingPhoto() {
    if (!editingPatient || !editingPhoto || photoBusy) return;
    setPhotoBusy(true); setNotice("");
    try {
      const body = new FormData(); body.append("photo", editingPhoto);
      const response = await fetch(API + "/v1/patients/" + editingPatient.id + "/photo", {
        method: "POST", credentials: "include", cache: "no-store", body,
      });
      if (!response.ok) throw new Error(await apiErrorMessage(response, "Patient photo could not be saved."));
      const updated: Patient = await response.json();
      setPatients(current => current.map(patient => patient.id === updated.id ? updated : patient));
      closePatientPhoto();
    } catch (error) { setNotice(error instanceof Error ? error.message : "Patient photo could not be saved."); }
    finally { setPhotoBusy(false); }
  }

  async function removePatientPhoto(patient: Patient, closeModal = false) {
    if (photoBusy) return;
    setPhotoBusy(true); setNotice("");
    try {
      const response = await fetch(API + "/v1/patients/" + patient.id + "/photo", {
        method: "DELETE", credentials: "include", cache: "no-store",
      });
      if (!response.ok) throw new Error(await apiErrorMessage(response, "Patient photo could not be removed."));
      setPatients(current => current.map(item => item.id === patient.id ? { ...item, photo_url: null } : item));
      if (closeModal) closePatientPhoto();
    } catch (error) { setNotice(error instanceof Error ? error.message : "Patient photo could not be removed."); }
    finally { setPhotoBusy(false); }
  }

  async function load() {
    const response = await fetch(API + "/v1/patients", { credentials: "include", cache: "no-store" });
    if (response.status === 401) { window.location.assign("/login"); throw new Error("Please sign in to continue."); }
    if (!response.ok) throw new Error(await apiErrorMessage(response, "Unable to load your hospital patient records."));
    const loaded: Patient[] = await response.json();
    setPatients(loaded);
    await Promise.all(loaded.map(async patient => {
      try {
        const encounterResponse = await fetch(API + "/v1/patients/" + patient.id + "/encounters", { credentials: "include", cache: "no-store" });
        if (encounterResponse.ok) {
          const encounters: PatientEncounter[] = await encounterResponse.json();
          setEncountersByPatient(current => ({ ...current, [patient.id]: encounters }));
        }
      } catch {
        // Directory cards remain usable when encounter details are temporarily unavailable.
      }
    }));
  }

  async function loadArchivedPatients() {
    const response = await fetch(API + "/v1/patients/archived", { credentials: "include", cache: "no-store" });
    if (response.status === 401) { window.location.assign("/login"); throw new Error("Please sign in to continue."); }
    if (!response.ok) throw new Error(await apiErrorMessage(response, "Unable to load archived patients."));
    setArchivedPatients(await response.json());
  }

  async function confirmPatientArchiveAction() {
    if (!archiveDialog || archiveBusyRef.current) return;
    archiveBusyRef.current = true;
    setArchiveBusy(true);
    setNotice("");
    try {
      const { patient, action } = archiveDialog;
      const response = await fetch(`${API}/v1/patients/${patient.id}/${action}`, {
        method: "POST", credentials: "include", cache: "no-store",
        headers: { "Content-Type": "application/json" },
      });
      if (response.status === 401) { window.location.assign("/login"); throw new Error("Please sign in to continue."); }
      if (!response.ok) throw new Error(await apiErrorMessage(response, `Patient could not be ${action === "archive" ? "archived" : "restored"}.`));
      const updated: Patient = await response.json();
      if (action === "archive") {
        setPatients(current => current.filter(item => item.id !== updated.id));
        setArchivedPatients(current => [updated, ...current.filter(item => item.id !== updated.id)]);
        setNotice(`${updated.name} was archived. Their medical history remains available.`);
      } else {
        setArchivedPatients(current => current.filter(item => item.id !== updated.id));
        setPatients(current => [updated, ...current.filter(item => item.id !== updated.id)]);
        setNotice(`${updated.name} was restored to the active patient directory.`);
      }
      setArchiveDialog(null);
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "Patient record could not be updated.");
    } finally { archiveBusyRef.current = false; setArchiveBusy(false); }
  }
  // eslint-disable-next-line react-hooks/set-state-in-effect
  useEffect(() => { void load().catch(error => setNotice(error.message)); }, []);

  async function addPatient(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    setBusy(true); setNotice("");
    try {
      if (pendingPhotoPatient) {
        if (!photo) throw new Error("Choose a photo to retry the upload. The patient has already been created.");
        const saved = await uploadPatientPhoto(API, pendingPhotoPatient, photo);
        upsertPatient(saved);
        setPendingPhotoPatient(null);
        closeAddPatient(true);
      } else {
        const created = await createPatientWithOptionalPhoto<Patient>(API, {
          name: form.name.trim(), phone: form.phone.trim(), email: form.email.trim() || null,
        }, photo);
        upsertPatient(created);
        closeAddPatient(true);
      }
    } catch (error) {
      if (error instanceof PatientPhotoUploadError) {
        const created = error.patient as Patient;
        upsertPatient(created);
        setPendingPhotoPatient(created);
        setNotice(`Patient created, but the photo was not saved: ${error.message} Choose another image or retry the photo upload. The patient will not be created again.`);
      } else if (pendingPhotoPatient) {
        const reason = error instanceof Error ? error.message : "Photo upload failed.";
        setNotice(`Patient already created. Photo upload failed: ${reason} Retry the photo upload; this will not create another patient.`);
      } else {
        setNotice(error instanceof Error ? error.message : "Could not add patient.");
      }
    }
    finally { setBusy(false); }
  }

  const normalizeSearchValue = (value: string) => value.toLocaleLowerCase().replace(/[^a-z0-9]/g, "");
  const normalizedSearch = normalizeSearchValue(search);
  const isActive = (patient: Patient) => (encountersByPatient[patient.id] || []).some(encounter =>
    !["discharged", "closed", "cancelled"].includes(encounter.status.toLowerCase()));
  const hasSummary = (patient: Patient) => (encountersByPatient[patient.id] || []).some(encounter => Boolean(encounter.summary));
  const hasDraft = (patient: Patient) => (encountersByPatient[patient.id] || []).some(encounter =>
    Boolean(encounter.summary) && ["draft", "in_review"].includes(encounter.summary?.status || ""));
  const activeCount = patients.filter(isActive).length;
  const summaryCount = patients.filter(hasSummary).length;
  const draftCount = patients.filter(hasDraft).length;
  const filterMatches = (patient: Patient) => {
    if (filter === "active") return isActive(patient);
    if (filter === "summaries") return hasSummary(patient);
    if (filter === "drafts") return hasDraft(patient);
    return true;
  };
  const directoryPatients = showArchived ? archivedPatients : patients;
  const visiblePatients = directoryPatients.filter(patient => {
    if (!filterMatches(patient)) return false;
    if (!normalizedSearch) return true;
    const searchable = normalizeSearchValue([patient.name, patient.patient_code, patient.phone, patient.email || ""].join(" "));
    return searchable.includes(normalizedSearch);
  });

  return <main className="patient-workspace patient-directory">
    <WorkspaceHeader active="patients"/>
    <section className="patient-workspace-content">
      <div className="patient-directory-heading">
        <div><p className="patient-directory-kicker">HOSPITAL WORKSPACE</p><h1>Patient Directory</h1><p className="patient-workspace-lead">Manage patient records and discharge summaries.</p></div>
        <div className="patient-directory-tools">
          <label className="patient-directory-search"><Icon name="search" size={17}/><input value={search} onChange={event => setSearch(event.target.value)} placeholder="Search by name, ID, phone, or email..." aria-label="Search patients"/>{search && <button type="button" className="patient-directory-search-clear" onClick={() => setSearch("")} aria-label="Clear patient search"><Icon name="x" size={15}/></button>}</label>
          <button type="button" className="patient-directory-notification" aria-label="Notifications"><Icon name="bell" size={18}/></button>
        </div>
      </div>
      <div className="patient-directory-stats">
        <div className="patient-stat-card"><span className="patient-stat-icon"><Icon name="users" size={20}/></span><div><strong>{patients.length}</strong><span>Total Patients</span></div></div>
        <div className="patient-stat-card"><span className="patient-stat-icon patient-stat-icon-active"><Icon name="activity" size={20}/></span><div><strong>{activeCount}</strong><span>Active Patients</span></div></div>
        <div className="patient-stat-card"><span className="patient-stat-icon"><Icon name="file-text" size={20}/></span><div><strong>{summaryCount}</strong><span>With Summaries</span></div></div>
        <div className="patient-stat-card"><span className="patient-stat-icon patient-stat-icon-draft"><Icon name="clock" size={20}/></span><div><strong>{draftCount}</strong><span>Draft Summaries</span></div></div>
      </div>
      <div className="patient-directory-controls">
        <div className="patient-filter-tabs" role="tablist" aria-label="Patient filters">
          {!showArchived && <>
            <button type="button" role="tab" aria-selected={filter === "all"} className={filter === "all" ? "active" : ""} onClick={() => setFilter("all")}>All Patients <span>{patients.length}</span></button>
            <button type="button" role="tab" aria-selected={filter === "active"} className={filter === "active" ? "active" : ""} onClick={() => setFilter("active")}>Active <span>{activeCount}</span></button>
            <button type="button" role="tab" aria-selected={filter === "summaries"} className={filter === "summaries" ? "active" : ""} onClick={() => setFilter("summaries")}>With Summary <span>{summaryCount}</span></button>
            <button type="button" role="tab" aria-selected={filter === "drafts"} className={filter === "drafts" ? "active" : ""} onClick={() => setFilter("drafts")}>Drafts <span>{draftCount}</span></button>
          </>}
        </div>
        <div className="patient-directory-record-actions">
          <button type="button" className="secondary-button" onClick={() => {
            setFilter("all");
            if (!showArchived) void loadArchivedPatients().then(() => setShowArchived(true)).catch(error => setNotice(error.message));
            else setShowArchived(false);
          }}>{showArchived ? "Active Patients" : "Archived Patients"}</button>
          {!showArchived && <button className="primary-button patient-add-button" onClick={() => setAdding(true)}><Icon name="plus" size={17}/> Add Patient</button>}
        </div>
      </div>
      {showArchived && <p className="management-notice">Archived records are retained and cannot be used to start new encounters.</p>}
      {notice && <p className="management-notice" role="status">{notice}</p>}
      {visiblePatients.length ? <div className="patient-card-grid">{visiblePatients.map(patient => <article className="patient-record-card" key={patient.id}>
        <div className="patient-card-top">
          <span className="patient-card-mark">{patient.photo_url ? <img src={API + patient.photo_url} alt={patient.name + " patient photo"} loading="lazy" decoding="async"/> : patient.name.split(" ").map(x => x[0]).slice(0, 2).join("").toUpperCase()}</span>
          <span className="patient-card-code">{patient.patient_code}</span>
          <div className="patient-card-menu-wrap">
            <button type="button" className="patient-card-menu-button" aria-label={"Actions for " + patient.name} aria-expanded={openActions === patient.id} onClick={() => setOpenActions(openActions === patient.id ? null : patient.id)}><Icon name="more-horizontal" size={19}/></button>
            {openActions === patient.id && <div className="patient-card-menu">
              {showArchived ? <button type="button" onClick={() => { setArchiveDialog({ patient, action: "restore" }); setOpenActions(null); }}><Icon name="rotate-ccw" size={15}/>Restore patient</button> : <>
                <button type="button" onClick={() => { openPatientPhoto(patient); setOpenActions(null); }}><Icon name="camera" size={15}/>{patient.photo_url ? "Change photo" : "Add photo"}</button>
                {patient.photo_url && <button type="button" className="danger" onClick={() => { void removePatientPhoto(patient); setOpenActions(null); }}><Icon name="trash-2" size={15}/>Remove photo</button>}
                <button type="button" className="danger patient-archive-menu-action" onClick={() => { setArchiveDialog({ patient, action: "archive" }); setOpenActions(null); }}><Icon name="trash-2" size={15}/>Remove patient</button>
              </>}
            </div>}
          </div>
        </div>
        <strong>{patient.name}</strong>
        <span className="patient-card-contact"><Icon name="user-round" size={14}/> <b>{patient.phone}</b></span>
        {patient.email && <span><Icon name="mail" size={14}/> {patient.email}</span>}
        <div className="patient-card-actions"><button type="button" className="patient-card-view" onClick={() => openPatientPhoto(patient)}>View</button>{!showArchived && <Link href={"/create-summary?patient_id=" + patient.id} className="patient-card-create">Create Summary <Icon name="arrow-up-right" size={16}/></Link>}</div>
      </article>)}</div> : <div className="patient-empty">
        <span><Icon name="users" size={25}/></span><h2>{directoryPatients.length ? "No matching patients" : showArchived ? "No archived patients" : "No patients yet"}</h2><p>{directoryPatients.length ? "Try another search or patient filter." : showArchived ? "Patients you archive will appear here and can be restored." : "Add the first patient record to this hospital workspace, then start a discharge summary."}</p>
        {!showArchived && !patients.length && <button className="primary-button" onClick={() => setAdding(true)}><Icon name="plus" size={17}/> Add first patient</button>}
      </div>}
    </section>
    {archiveDialog && <div className="confirm-backdrop" onMouseDown={event => { if (event.target === event.currentTarget && !archiveBusy) setArchiveDialog(null); }}>
      <section className="confirm-dialog" role="dialog" aria-modal="true" aria-labelledby="patient-archive-title" aria-describedby="patient-archive-description">
        <div className={`confirm-icon ${archiveDialog.action === "archive" ? "danger" : ""}`}><Icon name={archiveDialog.action === "archive" ? "trash-2" : "rotate-ccw"} size={22}/></div>
        <p className="eyebrow">PATIENT RECORD</p>
        <h2 id="patient-archive-title">{archiveDialog.action === "archive" ? "Remove patient?" : "Restore patient?"}</h2>
        <p id="patient-archive-description"><strong>{archiveDialog.patient.name}</strong></p>
        <p>{archiveDialog.action === "archive" ? "This archives the patient record. All medical history, encounters, documents, summaries and audit history will be retained." : "This restores the patient to the active directory so authorized staff can create new encounters."}</p>
        {notice && <p className="management-notice patient-archive-error" role="alert">{notice}</p>}
        <div className="confirm-actions">
          <button type="button" className="secondary-button" disabled={archiveBusy} onClick={() => { setArchiveDialog(null); setNotice(""); }}>Cancel</button>
          <button type="button" className={archiveDialog.action === "archive" ? "confirm-danger" : "primary-button"} disabled={archiveBusy} onClick={() => void confirmPatientArchiveAction()}>
            {archiveBusy ? (archiveDialog.action === "archive" ? "Removing…" : "Restoring…") : archiveDialog.action === "archive" ? "Remove patient" : "Restore patient"}
          </button>
        </div>
      </section>
    </div>}
    {adding && <div className="modal-backdrop" onMouseDown={event => { if (event.target === event.currentTarget && !busy) closeAddPatient(); }}>
      <form className="add-patient-modal patient-simple-form" onSubmit={addPatient}>
        <div className="modal-heading"><div><p className="eyebrow">PATIENT RECORD</p><h2>Add a patient</h2><p className="panel-subtitle">This record will belong to the current hospital workspace.</p></div>
          <button type="button" className="drawer-close" aria-label="Close dialog" disabled={busy} onClick={() => closeAddPatient()}><Icon name="x" size={18}/></button>
        </div>
        {notice && <p className="management-notice patient-photo-error" role="alert">{notice}</p>}
        {pendingPhotoPatient && <p className="patient-photo-retry-note">The patient record is already saved. Retrying here uploads only the photo.</p>}
        <label className="form-field">Patient full name<input required minLength={2} maxLength={160} disabled={Boolean(pendingPhotoPatient)} value={form.name} onChange={event => setForm({ ...form, name: event.target.value })} placeholder="Enter full name"/></label>
        <label className="form-field">Mobile number<input required type="tel" disabled={Boolean(pendingPhotoPatient)} value={form.phone} onChange={event => setForm({ ...form, phone: event.target.value })} placeholder="+91 98765 43210"/></label>
        <label className="form-field">Email address<input type="email" disabled={Boolean(pendingPhotoPatient)} value={form.email} onChange={event => setForm({ ...form, email: event.target.value })} placeholder="patient@example.com"/></label>
        <div className="form-field patient-photo-field"><span>Patient photo (optional)</span><div className="patient-photo-picker">
          <span className="patient-photo-preview">{photoPreview ? <img src={photoPreview} alt="Selected patient photo preview"/> : form.name.trim().split(/\s+/).filter(Boolean).map(x => x[0]).slice(0, 2).join("").toUpperCase() || "＋"}</span>
          <div><label className="secondary-button patient-photo-select">{photo ? "Replace photo" : "Choose photo"}<input type="file" accept="image/jpeg,image/png,image/webp" onChange={selectPhoto}/></label>{photo && <button type="button" className="text-button" onClick={clearPhoto}>Remove selected photo</button>}<small>JPEG, PNG, or WebP · up to 5 MB</small></div>
        </div></div>
        <div className="modal-footer"><button type="button" className="secondary-button" disabled={busy} onClick={() => closeAddPatient()}>{pendingPhotoPatient ? "Finish later" : "Cancel"}</button><button className="primary-button" disabled={busy || (Boolean(pendingPhotoPatient) && !photo)}>{busy ? "Saving…" : pendingPhotoPatient ? "Retry photo upload" : <><Icon name="check" size={16}/> Create patient</>}</button></div>
      </form>
    </div>}
    {editingPatient && <div className="modal-backdrop" onMouseDown={event => { if (event.target === event.currentTarget && !photoBusy) closePatientPhoto(); }}>
      <section className="add-patient-modal patient-photo-modal" role="dialog" aria-modal="true" aria-labelledby="patient-photo-title">
        <div className="modal-heading"><div><p className="eyebrow">PATIENT PHOTO</p><h2 id="patient-photo-title">{editingPatient.photo_url ? "Change photo" : "Add photo"}</h2><p className="panel-subtitle">{editingPatient.name}</p></div>
          <button type="button" className="drawer-close" aria-label="Close dialog" disabled={photoBusy} onClick={closePatientPhoto}><Icon name="x" size={18}/></button>
        </div>
        {notice && <p className="management-notice patient-photo-error" role="alert">{notice}</p>}
        <div className="patient-existing-photo-preview">{editingPhotoPreview ? <img src={editingPhotoPreview} alt="Selected patient photo preview"/> : editingPatient.photo_url ? <img src={API + editingPatient.photo_url} alt={editingPatient.name + " current photo"} decoding="async"/> : editingPatient.name.split(/\s+/).map(x => x[0]).slice(0, 2).join("").toUpperCase()}</div>
        <div className="patient-photo-modal-actions"><label className="secondary-button patient-photo-select">{editingPhoto ? "Choose another photo" : editingPatient.photo_url ? "Choose replacement photo" : "Choose photo"}<input type="file" accept="image/jpeg,image/png,image/webp" onChange={selectExistingPhoto}/></label><small>JPEG, PNG, or WebP · up to 5 MB</small></div>
        <div className="modal-footer"><button type="button" className="secondary-button" disabled={photoBusy} onClick={closePatientPhoto}>Cancel</button>{editingPatient.photo_url && <button type="button" className="text-button" disabled={photoBusy} onClick={() => void removePatientPhoto(editingPatient, true)}>{photoBusy ? "Saving…" : "Remove photo"}</button>}<button type="button" className="primary-button" disabled={!editingPhoto || photoBusy} onClick={saveExistingPhoto}>{photoBusy ? "Saving…" : editingPatient.photo_url ? "Save photo" : "Add photo"}</button></div>
      </section>
    </div>}
  </main>;
}
