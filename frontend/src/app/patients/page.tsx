"use client";
import { ChangeEvent, FormEvent, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { Icon } from "../lib/Icon";
import { WorkspaceHeader } from "../lib/WorkspaceHeader";
import { apiErrorMessage } from "../lib/api-error.js";
import { PatientPhotoUploadError, createPatientWithOptionalPhoto, uploadPatientPhoto } from "../lib/patient-photo-flow.js";

const API = (process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000").replace(/\/$/, "");
type Patient = { id: string; patient_code: string; name: string; phone: string; email: string | null; created_at: string; photo_url?: string | null };
const PHOTO_TYPES = ["image/jpeg", "image/png", "image/webp"];
const PHOTO_MAX_BYTES = 5 * 1024 * 1024;

export default function PatientsPage() {
  const [patients, setPatients] = useState<Patient[]>([]);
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
    setPatients(await response.json());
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
        <div className="patient-card-top"><span className="patient-card-mark">{patient.photo_url ? <img src={API + patient.photo_url} alt={patient.name + " patient photo"} loading="lazy"/> : patient.name.split(" ").map(x => x[0]).slice(0, 2).join("").toUpperCase()}</span><span className="patient-card-code">{patient.patient_code}</span></div>
        <strong>{patient.name}</strong>
        <span><Icon name="user-round" size={14}/> {patient.phone}</span>
        {patient.email && <span><Icon name="mail" size={14}/> {patient.email}</span>}
        <div className="patient-card-photo-actions"><button type="button" className="patient-photo-action" onClick={() => openPatientPhoto(patient)}><Icon name="camera" size={15}/>{patient.photo_url ? "Change photo" : "Add patient photo"}</button>{patient.photo_url && <button type="button" className="patient-photo-action patient-photo-action-remove" onClick={() => void removePatientPhoto(patient)}><Icon name="trash-2" size={14}/>Remove photo</button>}</div>
        <div className="patient-card-actions"><Link href={"/create-summary?patient_id=" + patient.id} className="patient-card-action">Create summary <Icon name="arrow-up-right" size={16}/></Link><Link href={"/create-summary?patient_id=" + patient.id} className="patient-card-open" aria-label={"Open summary workflow for " + patient.name}><Icon name="arrow-right" size={17}/></Link></div>
      </article>)}</div> : <div className="patient-empty">
        <span><Icon name="users" size={25}/></span><h2>No patients yet</h2><p>Add the first patient record to this hospital workspace, then start a discharge summary.</p>
        <button className="primary-button" onClick={() => setAdding(true)}><Icon name="plus" size={17}/> Add first patient</button>
      </div>}
    </section>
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
        <div className="patient-existing-photo-preview">{editingPhotoPreview ? <img src={editingPhotoPreview} alt="Selected patient photo preview"/> : editingPatient.photo_url ? <img src={API + editingPatient.photo_url} alt={editingPatient.name + " current photo"}/> : editingPatient.name.split(/\s+/).map(x => x[0]).slice(0, 2).join("").toUpperCase()}</div>
        <div className="patient-photo-modal-actions"><label className="secondary-button patient-photo-select">{editingPhoto ? "Choose another photo" : editingPatient.photo_url ? "Choose replacement photo" : "Choose photo"}<input type="file" accept="image/jpeg,image/png,image/webp" onChange={selectExistingPhoto}/></label><small>JPEG, PNG, or WebP · up to 5 MB</small></div>
        <div className="modal-footer"><button type="button" className="secondary-button" disabled={photoBusy} onClick={closePatientPhoto}>Cancel</button>{editingPatient.photo_url && <button type="button" className="text-button" disabled={photoBusy} onClick={() => void removePatientPhoto(editingPatient, true)}>{photoBusy ? "Saving…" : "Remove photo"}</button>}<button type="button" className="primary-button" disabled={!editingPhoto || photoBusy} onClick={saveExistingPhoto}>{photoBusy ? "Saving…" : editingPatient.photo_url ? "Save photo" : "Add photo"}</button></div>
      </section>
    </div>}
  </main>;
}
