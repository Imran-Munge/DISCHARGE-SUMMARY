"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { Icon } from "../lib/Icon";
import { WorkspaceHeader } from "../lib/WorkspaceHeader";

const API = (process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000").replace(/\/$/, "");

type TrendPoint = { day: string; count: number };
type RecentEncounter = {
  id: string;
  encounter_number: string;
  patient_id: string;
  patient_code: string;
  patient_name: string;
  admission_date: string | null;
  summary_status: string | null;
  encounter_status: string;
  updated_at: string;
};

type Stats = {
  total_patients: number;
  total_encounters: number;
  reports_generated: number;
  saved_drafts: number;
};

const PERIODS = [
  { label: "Last 7 Days", days: 7 },
  { label: "Last 30 Days", days: 30 },
  { label: "Last 3 Months", days: 90 },
  { label: "Last 6 Months", days: 180 },
  { label: "This Year", days: 365 },
];

const PERIOD_LABELS = [
  { label: "7D", days: 7 },
  { label: "30D", days: 30 },
  { label: "3M", days: 90 },
  { label: "6M", days: 180 },
  { label: "1Y", days: 365 },
];

const STATUS_COLORS: Record<string, string> = {
  draft: "#9AA39B",
  in_review: "#C5A348",
  finalized: "#315B45",
};

export default function DashboardPage() {
  const [stats, setStats] = useState<Stats | null>(null);
  const [trend, setTrend] = useState<TrendPoint[]>([]);
  const [encounters, setEncounters] = useState<RecentEncounter[]>([]);
  const [currentTime, setCurrentTime] = useState<number | null>(null);
  const [period, setPeriod] = useState(30);
  const [search, setSearch] = useState("");
  const [statusFilter, setStatusFilter] = useState("all");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const loadRequestRef = useRef(0);

  const load = useCallback(async () => {
    const requestId = loadRequestRef.current + 1;
    loadRequestRef.current = requestId;
    setBusy(true);
    setNotice("");
    try {
      const [statsRes, trendRes, encRes] = await Promise.all([
        fetch(`${API}/v1/dashboard/stats`, { credentials: "include", cache: "no-store" }),
        fetch(`${API}/v1/dashboard/report-generation-trend?days=${period}`, {
          credentials: "include",
          cache: "no-store",
        }),
        fetch(`${API}/v1/dashboard/recent-encounters`, { credentials: "include", cache: "no-store" }),
      ]);
      if (loadRequestRef.current !== requestId) return;
      if (!statsRes.ok) throw new Error("Unable to load dashboard statistics.");
      const statsData = await statsRes.json();
      const errors: string[] = [];
      let trendData: TrendPoint[] = [];
      if (trendRes.ok) {
        const parsedTrend = await trendRes.json();
        trendData = Array.isArray(parsedTrend) ? parsedTrend : [];
      } else {
        errors.push("activity trend");
      }
      let encData: RecentEncounter[] | null = null;
      if (encRes.ok) {
        const parsedEnc = await encRes.json();
        encData = Array.isArray(parsedEnc) ? parsedEnc : [];
      } else {
        errors.push("recent encounters");
      }
      if (loadRequestRef.current !== requestId) return;
      setStats(statsData);
      setTrend(trendData);
      if (encData !== null) setEncounters(encData);
      if (errors.length > 0) {
        setNotice(`Unable to refresh ${errors.join(" and ")}.`);
      }
      setCurrentTime(Date.now());
    } catch (error) {
      if (loadRequestRef.current !== requestId) return;
      setNotice(error instanceof Error ? error.message : "Unable to load dashboard data.");
    } finally {
      if (loadRequestRef.current === requestId) {
        setBusy(false);
      }
    }
  }, [period]);

  // eslint-disable-next-line react-hooks/set-state-in-effect
  useEffect(() => { void load(); }, [load]);

  const totalPatients = stats?.total_patients ?? 0;
  const totalEncounters = stats?.total_encounters ?? 0;

  // These summary metrics come from the tenant-scoped dashboard stats endpoint.
  const completedSummaries = stats?.reports_generated ?? 0;
  const pendingSummaries = stats?.saved_drafts ?? 0;

  const weekRange = (a: string, b: string) => {
    const da = new Date(a);
    const db = new Date(b);
    const sameMonth = da.getUTCMonth() === db.getUTCMonth() && da.getUTCFullYear() === db.getUTCFullYear();
    const short = (d: Date) => d.toLocaleDateString(undefined, { month: "short", day: "numeric", timeZone: "UTC" });
    return sameMonth ? `${short(da)}–${db.getUTCDate()}` : `${short(da)}–${short(db)}`;
  };

  const formatDayLabel = (iso: string) => {
    return new Date(iso).toLocaleDateString(undefined, { month: "short", day: "numeric", timeZone: "UTC" });
  };

  const formatMonthLabel = (iso: string) => {
    return new Date(iso).toLocaleDateString(undefined, { month: "short", timeZone: "UTC" });
  };

  // Period-appropriate bucketing of daily trend points.
  // The trend API returns one point per day that had activity, grouped by created_at date.
  // We bucket into periods suited to the selected reporting range.
  const buckets = useMemo(() => {
    if (!trend.length || currentTime === null) return [];
    const end = new Date(currentTime);
    end.setUTCHours(0, 0, 0, 0);
    const start = new Date(end);
    start.setUTCDate(start.getUTCDate() - period + 1);
    const points = new Map(trend.map((point) => [point.day, point.count]));
    const out: { key: string; label: string; year: string; value: number }[] = [];
    const bucketDays = period <= 7 ? 1 : period < 180 ? 7 : 30;
    for (let offset = 0; offset < period; offset += bucketDays) {
      const bucketStart = new Date(start);
      bucketStart.setUTCDate(start.getUTCDate() + offset);
      const bucketEnd = new Date(bucketStart);
      bucketEnd.setUTCDate(bucketEnd.getUTCDate() + Math.min(bucketDays, period - offset) - 1);
      let value = 0;
      for (let cursor = new Date(bucketStart); cursor <= bucketEnd; cursor.setUTCDate(cursor.getUTCDate() + 1)) {
        value += points.get(cursor.toISOString().slice(0, 10)) ?? 0;
      }
      const key = bucketStart.toISOString().slice(0, 10);
      const year = String(bucketStart.getUTCFullYear()).slice(-2);
      const label = bucketDays === 1
        ? formatDayLabel(bucketStart.toISOString())
        : bucketDays === 7
          ? weekRange(bucketStart.toISOString(), bucketEnd.toISOString())
          : formatMonthLabel(bucketStart.toISOString());
      out.push({ key, label, year, value });
    }
    if (bucketDays === 30) {
      const counts = new Map<string, number>();
      for (const bucket of out) {
        counts.set(bucket.label, (counts.get(bucket.label) ?? 0) + 1);
      }
      for (const bucket of out) {
        if ((counts.get(bucket.label) ?? 0) > 1) {
          bucket.label = `${bucket.label} '${bucket.year}`;
        }
      }
    }
    return out;
  }, [trend, period, currentTime]);

  const maxValue = buckets.length ? Math.max(1, ...buckets.map((b) => b.value)) : 1;

  // Activity chart y-axis ticks — "nice" step sizes (1, 2, 5, 10, 20, 50...).
  const niceSteps = [1, 2, 5, 10, 20, 50, 100, 200, 500, 1000];
  const rawStep = maxValue / 3;
  const chartTickStep = niceSteps.find((s) => s >= rawStep) || niceSteps[niceSteps.length - 1];
  const chartTickMax = chartTickStep * 3;
  const chartTicks = [0, chartTickStep, chartTickStep * 2, chartTickStep * 3];
  const chartYBottom = 142;
  const chartYTop = 14;
  const chartBarMax = chartYBottom - chartYTop;
  const chartScaleMax = chartTickMax;
  const showDataLabels = buckets.length <= 12;

  // Count each workflow status from encounter records for the donut chart.
  // Only the four authorized status values exist in the DischargeSummary model:
  //   draft, in_review, approved, finalized
  // "approved" is grouped into "Finalized" (completed state).
  // Status distribution is limited to the API's ten most recent encounters.
  const statusCounts: Record<string, number> = encounters.reduce(
    (acc, e) => {
      const s = e.summary_status || "none";
      if (s === "finalized" || s === "approved") {
        acc.finalized = (acc.finalized || 0) + 1;
      } else if (s === "in_review") {
        acc.in_review = (acc.in_review || 0) + 1;
      } else if (s === "draft") {
        acc.draft = (acc.draft || 0) + 1;
      }
      return acc;
    },
    { finalized: 0, in_review: 0, draft: 0 }
  );

  const distribution = [
    {
      label: "Finalized",
      color: STATUS_COLORS.finalized,
      count: statusCounts.finalized ?? 0,
    },
    {
      label: "Awaiting Approval",
      color: STATUS_COLORS.in_review,
      count: statusCounts.in_review ?? 0,
    },
    {
      label: "Changes Requested",
      color: "#B77C75",
      count: null,
    },
    {
      label: "Draft / In Progress",
      color: STATUS_COLORS.draft,
      count: statusCounts.draft ?? 0,
    },
  ];
  // "approved" statuses are grouped into Finalized for the donut (completed state).
  const known = distribution.filter((d): d is typeof d & { count: number } => d.count != null && d.count > 0);
  const knownTotal = known.reduce((sum, d) => sum + d.count, 0);

  const perf = [
    { label: "Approval Rate", value: "—", sub: "Not available from dashboard data" },
    { label: "Avg. Completion Time", value: "—", sub: "Timestamp data unavailable" },
    { label: "Pending Approval", value: "—", sub: "Not available from dashboard data" },
    { label: "Changes Requested", value: "—", sub: "Not tracked in current workflow" },
  ];

  const attention = [
    { label: "Awaiting Doctor Approval", detail: "Doctor review is pending", count: statusCounts.in_review ?? 0, color: STATUS_COLORS.in_review, action: "Review", href: "/drafts" },
    { label: "Changes Requested", detail: "Not represented in workflow data", count: null, color: "#B77C75", action: null, href: "/drafts" },
    { label: "Drafts In Progress", detail: "Summary needs completion", count: statusCounts.draft ?? 0, color: STATUS_COLORS.draft, action: "Continue", href: "/drafts" },
    { label: "Ready for Download", detail: "Approved summary is available", count: (statusCounts.finalized ?? 0) + (statusCounts.approved ?? 0), color: STATUS_COLORS.finalized, action: "View", href: "/drafts" },
  ];

  const statusMap: Record<string, string> = { "Awaiting Approval": "in_review", "Finalized": "finalized", "In Progress": "draft" };
  const filtered = useMemo(() => {
    const q = search.toLowerCase();
    return encounters.filter((enc) => {
      if (q && !enc.patient_name.toLowerCase().includes(q) && !enc.patient_code.toLowerCase().includes(q) && !enc.encounter_number.toLowerCase().includes(q)) return false;
      if (statusFilter === "all") return true;
      return enc.summary_status === statusMap[statusFilter];
    });
  }, [encounters, search, statusFilter]);

  const formatNumber = (value: number) => new Intl.NumberFormat().format(value);

  const formatDate = (iso: string | null) => {
    if (!iso) return "—";
    return new Date(iso).toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
  };

  const relativeTime = (iso: string) => {
    if (currentTime === null) {
      return new Date(iso).toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
    }
    const secs = (currentTime - new Date(iso).getTime()) / 1000;
    if (secs < 60) return "Just now";
    const hours = Math.floor(secs / 3600);
    if (hours < 24) return `${hours}h ago`;
    const days = Math.floor(secs / 86400);
    return days < 7 ? `${days} days ago` : new Date(iso).toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
  };

  const badgeFor = (status: string | null) => {
    switch (status) {
      case "draft": return { label: "In Progress", className: "in-progress" };
      case "in_review": return { label: "Awaiting Approval", className: "in_review" };
      case "finalized": return { label: "Finalized", className: "finalized" };
      case "approved": return { label: "Approved", className: "approved" };
      default: return { label: "No summary", className: "none" };
    }
  };

  const actionFor = (status: string | null, id: string) => {
    switch (status) {
      case "draft": return { label: "Continue", href: `/review/${id}` };
      case "in_review": return { label: "Review", href: `/review/${id}` };
      case "finalized":
      case "approved": return { label: "View", href: `/review/${id}` };
      default: return null;
    }
  };

  return (
    <main className="patient-workspace dashboard-page">
      <WorkspaceHeader active="dashboard" />
      <section className="patient-workspace-content">
        {/* Header */}
        <header className="dashboard-header">
          <div className="dashboard-header-copy">
            <p className="dashboard-kicker">HOSPITAL OVERVIEW</p>
            <h1>
              Hospital Overview
              <span className="dashboard-active-indicator" aria-hidden="true">
                <span className="dashboard-active-dot" /> <span className="dashboard-active-text">Active</span>
              </span>
            </h1>
            <p className="dashboard-lead">
              A centralized view of patient records and discharge documentation performance.
            </p>
          </div>
          <div className="dashboard-header-actions">
            <div className="dashboard-period-wrap">
              <select
                className="dashboard-period-select"
                value={period}
                onChange={(e) => setPeriod(Number(e.target.value))}
              >
                {PERIODS.map((p) => (
                  <option key={p.days} value={p.days}>
                    {p.label}
                  </option>
                ))}
              </select>
              <svg className="dashboard-period-chevron" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round">
                <path d="m6 9 6 6 6-6" />
              </svg>
            </div>
            <Link href="/create-summary" className="dashboard-primary-action">
              <Icon name="plus" size={17} /> Create Discharge Summary
            </Link>
          </div>
        </header>

        {notice && <p className="dashboard-notice" role="alert">{notice}</p>}

        {/* Metrics */}
        <div className="dashboard-metrics">
          {[
            { label: "Total Patients", value: totalPatients },
            { label: "Total Encounters", value: totalEncounters },
            { label: "Completed Summaries", value: completedSummaries },
            { label: "Pending Summaries", value: pendingSummaries },
          ].map((card) => (
            <div key={card.label} className="dashboard-stat-card">
              <div className="dashboard-stat-value">
                <span>{card.label}</span>
                <strong>{busy ? "–" : formatNumber(card.value)}</strong>
              </div>
            </div>
          ))}
        </div>

        {/* Analytics row */}
        <div className="dashboard-analytics">
          <section className="dashboard-chart-card">
            <div className="dashboard-section-row">
              <div className="dashboard-section-header">
                <div className="dashboard-section-icon"><Icon name="bar-chart" size={16} /></div>
                <div>
                  <h2>Discharge Summary Activity</h2>
                  <p className="dashboard-chart-desc">Monthly trend of discharge summaries</p>
                </div>
              </div>
              <div className="dashboard-period-pills">
                {PERIOD_LABELS.map((p) => (
                  <button
                    key={p.days}
                    type="button"
                    className={`dashboard-period-pill${p.days === period ? " dashboard-period-pill-active" : ""}`}
                    onClick={() => setPeriod(p.days)}
                  >
                    {p.label}
                  </button>
                ))}
              </div>
            </div>
            <div className="dashboard-bar-chart">
              {busy ? (
                <div className="dashboard-chart-skeleton">
                  <div className="dashboard-bar-skeleton" />
                  <div className="dashboard-bar-skeleton" />
                  <div className="dashboard-bar-skeleton" />
                  <div className="dashboard-bar-skeleton" />
                  <div className="dashboard-bar-skeleton" />
                </div>
              ) : buckets.length === 0 ? (
                <div className="dashboard-empty">No activity data for the selected period.</div>
              ) : (
                <svg className="dashboard-bar-svg" viewBox="0 0 760 190" preserveAspectRatio="xMidYMid meet" role="img" aria-label="Discharge summaries created during the selected reporting period">
                  {chartTicks.map((tick) => {
                    const y = chartYBottom - Math.round((tick / chartTickMax) * chartBarMax);
                    return (
                      <g key={`grid-${tick}`}>
                        <line
                          x1={46}
                          x2={750}
                          y1={y}
                          y2={y}
                          stroke="#f0f4f0"
                          strokeWidth={1}
                        />
                        <text
                          x={38}
                          y={y + 2.5}
                          fontSize={8}
                          fill="#9aa095"
                          textAnchor="end"
                        >
                          {tick}
                        </text>
                      </g>
                    );
                  })}
                  {buckets.map((bucket, i) => {
                    const height = Math.max(2, Math.round((bucket.value / chartScaleMax) * chartBarMax));
                    const slot = 704 / buckets.length;
                    const barWidth = Math.min(54, slot * 0.58);
                    const x = 46 + i * slot + (slot - barWidth) / 2;
                    const barY = chartYBottom - height;
                    return (
                      <g key={bucket.key}>
                        <rect
                          x={x}
                          y={barY}
                          width={barWidth}
                          height={height}
                          fill="#7c9c7f"
                          rx={2}
                        />
                        {showDataLabels && bucket.value > 0 && (
                          <text
                            x={x + barWidth / 2}
                            y={barY - 4}
                            fontSize={10}
                            fontWeight={700}
                            fill="#253d2d"
                            textAnchor="middle"
                          >
                            {bucket.value}
                          </text>
                        )}
                        <text
                          x={x + barWidth / 2}
                          y={166}
                          fontSize={9}
                          fill="#6d7d70"
                          textAnchor="middle"
                        >
                          {bucket.label}
                        </text>
                      </g>
                    );
                  })}
                </svg>
              )}
            </div>
          </section>

          <section className="dashboard-chart-card">
            <div className="dashboard-section-row">
              <div className="dashboard-section-header">
                <div className="dashboard-section-icon"><Icon name="pie-chart" size={16} /></div>
                <div>
                  <h2>Summary Status Distribution</h2>
                  <p className="dashboard-chart-desc">Current state across the 10 most recent encounters</p>
                </div>
              </div>
            </div>
            <div className="dashboard-donut-card">
              {knownTotal === 0 ? (
                <div className="dashboard-empty">No distribution data available.</div>
              ) : (
                <div className="dashboard-donut-wrapper">
                  <svg className="dashboard-donut-svg" viewBox="0 0 100 100" style={{ width: "160px", height: "160px" }}>
                    <circle cx="50" cy="50" r="32" fill="none" stroke="#eef3ef" strokeWidth={7} />
                    {(() => {
                      let start = -90;
                      return known.map((entry) => {
                        const sweep = (entry.count / knownTotal) * 360;
                        const end = start + sweep;
                        const x1 = 50 + 32 * Math.cos((start * Math.PI) / 180);
                        const y1 = 50 + 32 * Math.sin((start * Math.PI) / 180);
                        const x2 = 50 + 32 * Math.cos((end * Math.PI) / 180);
                        const y2 = 50 + 32 * Math.sin((end * Math.PI) / 180);
                        const largeArc = sweep > 180 ? 1 : 0;
                        start = end;
                        if (sweep >= 360) {
                          return (
                            <path key={entry.label} d="M 50 18 A 32 32 0 1 1 50 82 A 32 32 0 1 1 50 18" fill={entry.color} />
                          );
                        }
                        return (
                          <path
                            key={entry.label}
                            d={`M 50 50 L ${x1} ${y1} A 32 32 0 ${largeArc} 1 ${x2} ${y2} Z`}
                            fill={entry.color}
                          />
                        );
                      });
                    })()}
                    <circle cx="50" cy="50" r="17" fill="#fff" />
                    <text x="50" y="46" fontSize={14} fontWeight={700} fill="#315B45" textAnchor="middle">
                      {formatNumber(knownTotal)}
                    </text>
                    <text x="50" y="62" fontSize={10} fill="#6d7d70" textAnchor="middle">
                      total
                    </text>
                  </svg>
                  <div className="dashboard-donut-legend">
                    {distribution.map((entry) => {
                      const pct = knownTotal > 0 && entry.count != null ? Math.round((entry.count / knownTotal) * 100) : null;
                      return (
                        <div key={entry.label} className="dashboard-legend-item">
                          <div className="dashboard-legend-marker">
                            <span className="dashboard-legend-dot" style={{ backgroundColor: entry.color }} />
                            <span className="dashboard-legend-label">{entry.label}</span>
                          </div>
                          <div className="dashboard-legend-meta">
                            <span className="dashboard-legend-pct">{pct == null ? "—" : `${pct}%`}</span>
                            <span className="dashboard-legend-count">{entry.count == null ? "—" : formatNumber(entry.count)}</span>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </div>
              )}
            </div>
          </section>
        </div>

        {/* Documentation Performance + Needs Attention — side-by-side row */}
        <section className="dashboard-row-section">
          <div className="dashboard-row-grid">
            {/* LEFT: Documentation Performance (~65%) */}
            <div className="dashboard-performance-col">
              <div className="dashboard-section-row">
                <div className="dashboard-section-header">
                  <div className="dashboard-section-icon"><Icon name="activity" size={16} /></div>
                  <h2>Documentation Performance</h2>
                </div>
              </div>
              <div className="dashboard-perf-row">
                {perf.map((m) => (
                  <div key={m.label} className="dashboard-perf-item">
                    <div className="dashboard-perf-value">{busy ? "–" : m.value}</div>
                    <div className="dashboard-perf-label">{m.label}</div>
                    <div className="dashboard-perf-sub">{m.sub}</div>
                  </div>
                ))}
              </div>
            </div>

            {/* RIGHT: Needs Attention (~35%) */}
            <div className="dashboard-attention-col">
              <div className="dashboard-section-row">
                <div className="dashboard-section-header">
                  <div className="dashboard-section-icon"><Icon name="shield-alert" size={16} /></div>
                  <div>
                    <h2>Needs Attention</h2>
                    <p className="dashboard-chart-desc">Encounters requiring immediate attention</p>
                  </div>
                </div>
                <Link href="/drafts" className="dashboard-view-all">
                  View All <Icon name="arrow-right" size={14} />
                </Link>
              </div>
              <div className="dashboard-attention-list">
                {attention.map((item) => (
                  <div key={item.label} className="dashboard-attention-row">
                    <span className="dashboard-attention-dot" style={{ backgroundColor: item.color }} />
                    <span className="dashboard-attention-copy">
                      <span className="dashboard-attention-label">{item.label}</span>
                      <span className="dashboard-attention-support">{item.detail}</span>
                    </span>
                    <span className="dashboard-attention-count">
                      {busy ? "–" : item.count == null ? "—" : formatNumber(item.count)}
                    </span>
                    {item.count != null && item.count > 0 && item.action && (
                      <Link href={item.href} className="dashboard-attention-action">
                        {item.action} <Icon name="arrow-right" size={12} />
                      </Link>
                    )}
                  </div>
                ))}
              </div>
            </div>
          </div>
        </section>

        {/* Recent Hospital Encounters */}
        <section className="dashboard-encounters">
          <div className="dashboard-section-row dashboard-encounter-header">
            <div className="dashboard-section-header">
              <div className="dashboard-section-icon"><Icon name="file-text" size={16} /></div>
              <h2>Recent Hospital Encounters</h2>
            </div>
            <div className="dashboard-toolbar">
              <div className="dashboard-search-wrap">
                <Icon name="search" size={14} className="dashboard-search-icon" />
                <input
                  className="dashboard-search-input"
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                  placeholder="Search patients or encounter ID..."
                />
              </div>
              <select
                className="dashboard-table-select"
                value={statusFilter}
                onChange={(e) => setStatusFilter(e.target.value)}
              >
                <option value="all">All Statuses</option>
                <option value="Awaiting Approval">Awaiting Approval</option>
                <option value="Finalized">Finalized</option>
                <option value="In Progress">In Progress</option>
              </select>
              <Link href="/patients" className="dashboard-view-all">
                View All <Icon name="arrow-right" size={14} />
              </Link>
            </div>
          </div>
          <div className="dashboard-table-wrap">
            <table className="dashboard-encounter-table">
              <thead>
                <tr>
                  <th style={{ width: "22%" }}>Patient Name</th>
                  <th style={{ width: "12%" }}>Patient ID</th>
                  <th style={{ width: "16%" }}>Encounter ID</th>
                  <th style={{ width: "11%" }}>Admission Date</th>
                  <th style={{ width: "15%" }}>Summary Status</th>
                  <th style={{ width: "13%" }}>Last Updated</th>
                  <th style={{ width: "11%" }}>Action</th>
                </tr>
              </thead>
              <tbody>
                {busy ? (
                  <tr>
                    <td colSpan={7} className="dashboard-table-skeleton" />
                  </tr>
                ) : filtered.length === 0 ? (
                  <tr>
                    <td colSpan={7} className="dashboard-table-empty">No encounters found.</td>
                  </tr>
                ) : (
                  filtered.map((enc) => {
                    const badge = badgeFor(enc.summary_status);
                    const action = actionFor(enc.summary_status, enc.id);
                    return (
                      <tr key={enc.id}>
                        <td className="dashboard-cell-patient">
                          <strong>{enc.patient_name}</strong>
                        </td>
                        <td className="dashboard-cell-muted">{enc.patient_code}</td>
                        <td className="dashboard-cell-muted">{enc.encounter_number}</td>
                        <td className="dashboard-cell-date">{formatDate(enc.admission_date)}</td>
                        <td>
                          <span className={`dashboard-status-badge ${badge.className}`}>{badge.label}</span>
                        </td>
                        <td className="dashboard-cell-muted">{relativeTime(enc.updated_at)}</td>
                        <td>
                          {action ? (
                            <Link href={action.href} className="dashboard-table-action">
                              {action.label}
                            </Link>
                          ) : (
                            <span className="dashboard-table-action dashboard-table-action-none">—</span>
                          )}
                        </td>
                      </tr>
                    );
                  })
                )}
              </tbody>
            </table>
          </div>
        </section>
      </section>
    </main>
  );
}
