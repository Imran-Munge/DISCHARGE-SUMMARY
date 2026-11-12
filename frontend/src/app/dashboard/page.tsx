"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { Icon } from "../lib/Icon";
import { WorkspaceHeader } from "../lib/WorkspaceHeader";

const API = (process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000").replace(/\/$/, "");

type StatCard = { label: string; value: number | string; icon: "users" | "file-text" | "clock" | "activity" };
type RecentPatient = { id: string; patient_code: string; name: string; updated_at: string };

export default function DashboardPage() {
  const [stats, setStats] = useState<{ total_patients: number; reports_generated: number; saved_drafts: number; reports_this_month: number } | null>(null);
  const [recentPatients, setRecentPatients] = useState<RecentPatient[]>([]);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");

  const load = useCallback(async () => {
    setBusy(true); setNotice("");
    try {
      const [statsRes, patientsRes] = await Promise.all([
        fetch(`${API}/v1/dashboard/stats`, { credentials: "include", cache: "no-store" }),
        fetch(`${API}/v1/dashboard/recent-patients`, { credentials: "include", cache: "no-store" }),
      ]);
      if (!statsRes.ok) throw new Error("Unable to load dashboard statistics.");
      setStats(await statsRes.json());
      if (patientsRes.ok) setRecentPatients(await patientsRes.json());
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "Unable to load dashboard data.");
    } finally {
      setBusy(false);
    }
  }, []);

  // eslint-disable-next-line react-hooks/exhaustive-deps, react-hooks/set-state-in-effect
  useEffect(() => { void load().catch(() => {}); }, []);

  const statCards: StatCard[] = [
    { label: "Total Patients", value: stats?.total_patients ?? 0, icon: "users" },
    { label: "Reports Generated", value: stats?.reports_generated ?? 0, icon: "file-text" },
    { label: "Saved Drafts", value: stats?.saved_drafts ?? 0, icon: "clock" },
    { label: "Reports This Month", value: stats?.reports_this_month ?? 0, icon: "activity" },
  ];

  return (
    <main className="patient-workspace dashboard-page">
      <WorkspaceHeader active="dashboard" />
      <section className="patient-workspace-content">
        <div className="dashboard-heading">
          <div className="dashboard-heading-copy">
            <p className="dashboard-kicker">HOSPITAL WORKSPACE</p>
            <h1>Clinical workspace</h1>
            <p className="dashboard-lead">A clear overview of your hospital&apos;s patient records and discharge documentation.</p>
          </div>
          <Link href="/create-summary" className="dashboard-primary-action">
            <Icon name="plus" size={17} /> Create discharge summary
          </Link>
        </div>

        {notice && <p className="dashboard-notice" role="alert">{notice}</p>}

        <div className="dashboard-stats">
          {statCards.map((card) => (
            <div key={card.label} className="dashboard-stat-card">
              <div className="dashboard-stat-icon">
                <Icon name={card.icon} size={20} />
              </div>
              <div className="dashboard-stat-value">
                <strong>{busy ? "–" : card.value}</strong>
                <span>{card.label}</span>
              </div>
            </div>
          ))}
        </div>

        <div className="dashboard-quick-actions">
          <header className="dashboard-section-header">
            <div><p className="dashboard-section-kicker">GET STARTED</p><h2>What would you like to do?</h2></div>
          </header>
          <div className="dashboard-action-grid">
            <Link href="/patients" className="dashboard-action-link">
              <div className="dashboard-action-icon"><Icon name="users" size={20} /></div>
              <div>
                <strong>Add Patient</strong>
                <p>Create a new patient record</p>
              </div>
              <span>→</span>
            </Link>
            <Link href="/create-summary" className="dashboard-action-link">
              <div className="dashboard-action-icon"><Icon name="file-plus" size={20} /></div>
              <div>
                <strong>Create Discharge Summary</strong>
                <p>Start a new discharge summary</p>
              </div>
              <span>→</span>
            </Link>
            <Link href="/drafts" className="dashboard-action-link">
              <div className="dashboard-action-icon"><Icon name="file-text" size={20} /></div>
              <div>
                <strong>View Drafts</strong>
                <p>Continue saved draft summaries</p>
              </div>
              <span>→</span>
            </Link>
          </div>
        </div>

        <div className="dashboard-recent-patients">
          <div className="dashboard-section-row">
            <header className="dashboard-section-header">
              <h2>Recently Updated Patients</h2>
            </header>
            <Link href="/patients" className="dashboard-view-all">View All Patients →</Link>
          </div>
          <div className="dashboard-patient-list">
            {recentPatients.length === 0 ? (
              <div className="dashboard-empty">
                <p>No patient records yet.</p>
              </div>
            ) : (
              recentPatients.map((patient) => (
                <div key={patient.id} className="dashboard-patient-row">
                  <div className="dashboard-patient-info">
                    <strong>{patient.name}</strong>
                    <span>{patient.patient_code}</span>
                  </div>
                  <div className="dashboard-patient-updated">
                    <time>{new Date(patient.updated_at).toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" })}</time>
                  </div>
                </div>
              ))
            )}
          </div>
        </div>
      </section>
    </main>
  );
}
