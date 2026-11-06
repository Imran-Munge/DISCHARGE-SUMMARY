"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { Icon } from "../lib/Icon";
import { WorkspaceHeader } from "../lib/WorkspaceHeader";

const API = (process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000").replace(/\/$/, "");

type StatCard = { label: string; value: number | string; icon: "users" | "file-text" | "clock" | "activity" };
type TrendPoint = { day: string; count: number };
type RecentPatient = { id: string; patient_code: string; name: string; updated_at: string };
type Filter = "7 Days" | "30 Days" | "90 Days";

function DayLabel(day: string): string {
  const d = new Date(day + "T00:00:00Z");
  return d.toLocaleDateString(undefined, { weekday: "short" });
}

function LineChart({ title, data, activeFilter, onFilterChange, height = 180 }: { title: string; data: TrendPoint[]; activeFilter: Filter | null; onFilterChange: (f: Filter) => void; height?: number }) {
  const clientWidth = typeof window !== "undefined" ? window.innerWidth : 520;
  const viewBoxWidth = clientWidth > 760 ? 520 : 300;
  const padding = { top: 30, right: 24, bottom: 34, left: 36 };
  const plotWidth = viewBoxWidth - padding.left - padding.right;
  const plotHeight = height - padding.top - padding.bottom;

  if (data.length === 0) {
    return (
      <section className="dashboard-card">
        <header className="dashboard-card-header">
          <h3 className="dashboard-card-title">{title}</h3>
          <div className="dashboard-filter" role="group" aria-label={title + " time filter"}>
            {["7 Days", "30 Days", "90 Days"].map((f) => (
              <button
                key={f}
                type="button"
                className={`filter-button ${activeFilter === f ? "filter-button-active" : ""}`}
                onClick={() => onFilterChange(f as Filter)}
                aria-pressed={activeFilter === f}
              >
                {f}
              </button>
            ))}
          </div>
        </header>
        <div className="dashboard-empty-chart" style={{ height }}>
          <p>No data available</p>
        </div>
      </section>
    );
  }

  const maxCount = Math.max(1, ...data.map((d) => d.count));
  const xScale = (i: number) => padding.left + (i / Math.max(1, data.length - 1)) * plotWidth;
  const yScale = (value: number) => padding.top + plotHeight - (value / maxCount) * plotHeight;

  const points = data.map((d, i) => ({ x: xScale(i), y: yScale(d.count), count: d.count, day: d.day }));

  const linePath = points
    .map((p, i) => (i === 0 ? `M${p.x},${p.y}` : `L${p.x},${p.y}`))
    .join("");

  return (
    <section className="dashboard-card">
      <header className="dashboard-card-header">
        <h3 className="dashboard-card-title">{title}</h3>
        <div className="dashboard-filter" role="group" aria-label={title + " time filter"}>
          <button type="button" className="filter-button" aria-label="7 days">7 Days</button>
          <button type="button" className="filter-button" aria-label="30 days">30 Days</button>
          <button type="button" className="filter-button" aria-label="90 days">90 Days</button>
        </div>
      </header>
      <div className="dashboard-chart-wrap" style={{ height }}>
        <svg width="100%" height={height} viewBox={`0 0 ${viewBoxWidth} ${height}`} role="img" aria-label={title}>
          <defs>
            <linearGradient id="lineGradient" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor="#294b3b" stopOpacity="0.7" />
              <stop offset="100%" stopColor="#294b3b" stopOpacity="0.15" />
            </linearGradient>
          </defs>
          {/* Grid lines */}
          {[0, maxCount / 2, maxCount].map((v, i) => {
            if (v === 0) return null;
            const y = yScale(v);
            return (
              <line
                key={i}
                x1={padding.left}
                y1={y}
                x2={padding.left + plotWidth}
                y2={y}
                stroke="#e9e9e1"
                strokeWidth="1"
              />
            );
          })}
          {/* Area fill */}
          {data.length > 1 && (
            <path
              d={`M${padding.left},${padding.top + plotHeight} ${linePath} L${points[points.length - 1].x},${padding.top + plotHeight} Z`}
              fill="url(#lineGradient)"
            />
          )}
          {/* Line */}
          {data.length > 1 && (
            <path d={linePath} fill="none" stroke="#294b3b" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
          )}
          {/* Points */}
          {points.map((p, i) => (
            <circle key={i} cx={p.x} cy={p.y} r={4} fill="#294b3b" stroke="#fff" strokeWidth="2" />
          ))}
          {/* X axis labels */}
          {data.map((d, i) => (
            <text key={i} x={points[i].x} y={padding.top + plotHeight + 20} fontSize="11" fill="#7b8278" textAnchor="middle">
              {DayLabel(d.day)}
            </text>
          ))}
          {/* Y axis labels */}
          {[maxCount / 2, maxCount].map((v, i) => {
            if (v === 0) return null;
            const y = yScale(v);
            return (
              <text
                key={i}
                x={padding.left - 8}
                y={y + 4}
                fontSize="10"
                fill="#7b8278"
                textAnchor="end"
              >
                {Math.round(v)}
              </text>
            );
          })}
        </svg>
      </div>
    </section>
  );
}

export default function DashboardPage() {
  const [stats, setStats] = useState<{ total_patients: number; reports_generated: number; saved_drafts: number; reports_this_month: number } | null>(null);
  const [patientTrend, setPatientTrend] = useState<TrendPoint[]>([]);
  const [reportTrend, setReportTrend] = useState<TrendPoint[]>([]);
  const [recentPatients, setRecentPatients] = useState<RecentPatient[]>([]);
  const [filter, setFilter] = useState<Filter>("30 Days");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");

  const load = useCallback(async () => {
    setBusy(true); setNotice("");
    try {
      const [statsRes, patientRes, reportRes, patientsRes] = await Promise.all([
        fetch(`${API}/v1/dashboard/stats`, { credentials: "include", cache: "no-store" }),
        fetch(`${API}/v1/dashboard/patient-registration-trend?days=${filter === "7 Days" ? 7 : filter === "30 Days" ? 30 : 90}`, { credentials: "include", cache: "no-store" }),
        fetch(`${API}/v1/dashboard/report-generation-trend?days=${filter === "7 Days" ? 7 : filter === "30 Days" ? 30 : 90}`, { credentials: "include", cache: "no-store" }),
        fetch(`${API}/v1/dashboard/recent-patients`, { credentials: "include", cache: "no-store" }),
      ]);
      if (!statsRes.ok) throw new Error("Unable to load dashboard statistics.");
      setStats(await statsRes.json());
      if (patientRes.ok) setPatientTrend(await patientRes.json());
      if (reportRes.ok) setReportTrend(await reportRes.json());
      if (patientsRes.ok) setRecentPatients(await patientsRes.json());
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "Unable to load dashboard data.");
    } finally {
      setBusy(false);
    }
  }, [filter]);

  // eslint-disable-next-line react-hooks/exhaustive-deps, react-hooks/set-state-in-effect
  useEffect(() => { void load().catch(() => {}); }, [filter]);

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
          <div>
            <p className="dashboard-kicker">HOSPITAL WORKSPACE</p>
            <h1>Dashboard</h1>
            <p className="dashboard-lead">An overview of your patient records and discharge summary activity.</p>
          </div>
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

        <div className="dashboard-charts">
          <LineChart
            title="Patients Added Over Time"
            data={patientTrend}
            activeFilter={filter}
            onFilterChange={(f) => setFilter(f)}
          />
          <LineChart
            title="Discharge Reports Generated"
            data={reportTrend}
            activeFilter={filter}
            onFilterChange={(f) => setFilter(f)}
          />
        </div>

        <div className="dashboard-quick-actions">
          <header className="dashboard-section-header">
            <h2>Quick Actions</h2>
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
