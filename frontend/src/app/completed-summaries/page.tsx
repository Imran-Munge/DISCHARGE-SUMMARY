"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { Icon } from "../lib/Icon";
import { WorkspaceHeader } from "../lib/WorkspaceHeader";

const API = (process.env.NEXT_PUBLIC_API_BASE_URL || "http://127.0.0.1:8000").replace(/\/$/, "");
const PAGE_SIZE = 5;

type CompletedSummary = {
  encounter_id: string;
  draft_version_id: string;
  encounter_number: string;
  patient_code: string;
  patient_name: string;
  finalized_at: string;
};

type CompletedSummariesResponse = {
  items: CompletedSummary[];
  total: number;
  page: number;
  page_size: number;
};

function messageFrom(data: { detail?: unknown } | null, fallback: string) {
  if (typeof data?.detail === "string") return data.detail;
  if (Array.isArray(data?.detail)) {
    const messages = data.detail.map((entry) => (entry as { msg?: string; message?: string })?.message || (entry as { msg?: string })?.msg).filter(Boolean);
    if (messages.length) return messages.join(" ");
  }
  return fallback;
}

export default function CompletedSummariesPage() {
  const [records, setRecords] = useState<CompletedSummary[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [search, setSearch] = useState("");
  const [query, setQuery] = useState("");
  const [dateRange, setDateRange] = useState("all");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [downloadingId, setDownloadingId] = useState<string | null>(null);
  const requestKeyRef = useRef(0);

  useEffect(() => {
    const timeout = window.setTimeout(() => {
      setQuery(search.trim());
      setPage(1);
    }, 250);
    return () => window.clearTimeout(timeout);
  }, [search]);

  const load = useCallback(async (showLoading: boolean) => {
    const requestId = ++requestKeyRef.current;
    if (showLoading) setLoading(true);
    try {
      const params = new URLSearchParams({ page: String(page), page_size: String(PAGE_SIZE), date_range: dateRange });
      if (query) params.set("q", query);
      const response = await fetch(`${API}/v1/dashboard/completed-summaries?${params.toString()}`, {
        credentials: "include",
        cache: "no-store",
      });
      const data = await response.json().catch(() => null);
      if (response.status === 401) {
        window.dispatchEvent(new Event("summary-auth-required"));
        throw new Error("Your session has expired. Sign in again to continue.");
      }
      if (!response.ok) throw new Error(messageFrom(data, "Completed summaries could not be loaded."));
      const result = data as CompletedSummariesResponse;
      if (requestId !== requestKeyRef.current) return;
      setRecords(result.items);
      setTotal(result.total);
      setError("");
      const lastPage = Math.max(1, Math.ceil(result.total / PAGE_SIZE));
      if (page > lastPage) setPage(lastPage);
    } catch (cause) {
      if (requestId === requestKeyRef.current) setError(cause instanceof Error ? cause.message : "Completed summaries could not be loaded.");
    } finally {
      if (requestId === requestKeyRef.current) setLoading(false);
    }
  }, [dateRange, page, query]);

  useEffect(() => {
    let active = true;
    const refresh = (showLoading: boolean) => {
      if (!active) return;
      void load(showLoading);
    };
    const onFocus = () => refresh(false);
    refresh(true);
    const interval = window.setInterval(() => refresh(false), 30_000);
    window.addEventListener("focus", onFocus);
    return () => {
      active = false;
      window.clearInterval(interval);
      window.removeEventListener("focus", onFocus);
    };
  }, [load]);

  useEffect(() => {
    const redirectToLogin = () => { window.location.href = "/login"; };
    window.addEventListener("summary-auth-required", redirectToLogin);
    return () => window.removeEventListener("summary-auth-required", redirectToLogin);
  }, []);

  async function downloadPdf(record: CompletedSummary) {
    if (downloadingId) return;
    setDownloadingId(record.encounter_id);
    setError("");
    try {
      const params = new URLSearchParams({ draft_version_id: record.draft_version_id });
      const response = await fetch(
        `${API}/v1/encounters/${encodeURIComponent(record.encounter_id)}/pdf/download?${params.toString()}`,
        { credentials: "include", cache: "no-store" },
      );
      const data = await response.json().catch(() => null);
      if (response.status === 401) {
        window.dispatchEvent(new Event("summary-auth-required"));
        throw new Error("Your session has expired. Sign in again to download this PDF.");
      }
      if (
        !response.ok ||
        typeof data?.download_url !== "string" ||
        data?.draft_version_id !== record.draft_version_id
      ) {
        throw new Error(messageFrom(data, "The finalized PDF is currently unavailable."));
      }
      window.location.assign(data.download_url);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "The finalized PDF could not be downloaded.");
    } finally {
      setDownloadingId(null);
    }
  }

  const pageCount = Math.max(1, Math.ceil(total / PAGE_SIZE));
  const firstVisiblePage = Math.max(1, Math.min(page - 2, pageCount - 4));
  const visiblePages = Array.from({ length: Math.min(pageCount, 5) }, (_, index) => firstVisiblePage + index);
  const firstResult = total === 0 ? 0 : (page - 1) * PAGE_SIZE + 1;
  const lastResult = Math.min(page * PAGE_SIZE, total);

  return (
    <main className="patient-workspace completed-summaries-page">
      <WorkspaceHeader active="completed" />
      <section className="patient-workspace-content">
        <header className="completed-page-heading">
          <span className="completed-heading-icon"><Icon name="file-text" size={33} /></span>
          <div>
            <h1>Completed Summaries</h1>
            <p>Find and download finalized hospital discharge summaries.</p>
          </div>
        </header>

        <div className="completed-toolbar">
          <label className="completed-search">
            <Icon name="search" size={21} />
            <input
              type="search"
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              placeholder="Search patient name, ID or encounter ID..."
              aria-label="Search patient name, patient ID or encounter ID"
            />
          </label>
          <label className="completed-date-filter">
            <svg aria-hidden="true" width="23" height="23" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
              <rect x="3" y="5" width="18" height="16" rx="2" /><path d="M16 3v4M8 3v4M3 10h18" />
            </svg>
            <select value={dateRange} onChange={(event) => { setDateRange(event.target.value); setPage(1); }} aria-label="Filter by finalized date">
              <option value="all">All Dates</option>
              <option value="7d">Last 7 Days</option>
              <option value="30d">Last 30 Days</option>
              <option value="90d">Last 90 Days</option>
            </select>
            <span aria-hidden="true" className="completed-select-chevron">⌄</span>
          </label>
        </div>

        {error && <p className="completed-message completed-error" role="alert">{error}</p>}

        <section className="completed-records" aria-labelledby="completed-records-title" aria-busy={loading}>
          <div className="completed-records-heading">
            <h2 id="completed-records-title">Completed Records</h2>
            <span>{total.toLocaleString()} {total === 1 ? "result" : "results"}</span>
          </div>
          <div className="completed-table-frame">
            <div className="completed-table-scroll">
              <table className="completed-table">
                <thead>
                  <tr>
                    <th scope="col">Patient Name</th>
                    <th scope="col">Patient ID</th>
                    <th scope="col">Encounter ID</th>
                    <th scope="col">Finalized Date</th>
                    <th scope="col">Action</th>
                  </tr>
                </thead>
                <tbody>
                  {loading ? (
                    <tr><td colSpan={5} className="completed-empty">Loading completed summaries…</td></tr>
                  ) : records.length === 0 ? (
                    <tr><td colSpan={5} className="completed-empty">{error ? "Records could not be refreshed." : "No completed summaries found."}</td></tr>
                  ) : records.map((record) => (
                    <tr key={`${record.encounter_id}-${record.draft_version_id}`}>
                      <td>{record.patient_name}</td>
                      <td>{record.patient_code}</td>
                      <td>{record.encounter_number}</td>
                      <td>{new Date(record.finalized_at).toLocaleDateString("en-US", { year: "numeric", month: "short", day: "2-digit" })}</td>
                      <td>
                        <button
                          type="button"
                          className="completed-download"
                          onClick={() => void downloadPdf(record)}
                          disabled={downloadingId !== null}
                        >
                          <Icon name="download" size={16} />
                          {downloadingId === record.encounter_id ? "Preparing…" : "Download PDF"}
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
                {!loading && records.length > 0 && (
                  <tfoot>
                    <tr>
                      <td colSpan={3}>Showing {firstResult}–{lastResult} of {total.toLocaleString()} results</td>
                      <td colSpan={2}>
                        <nav className="completed-pagination" aria-label="Completed summaries pages">
                          <button type="button" aria-label="Previous page" onClick={() => setPage((current) => Math.max(1, current - 1))} disabled={page <= 1}>
                            <Icon name="chevron-left" size={17} />
                          </button>
                          {visiblePages.map((pageNumber) => (
                            <button key={pageNumber} type="button" aria-label={`Page ${pageNumber}`} aria-current={page === pageNumber ? "page" : undefined} className={page === pageNumber ? "active" : ""} onClick={() => setPage(pageNumber)}>
                              {pageNumber}
                            </button>
                          ))}
                          <button type="button" aria-label="Next page" onClick={() => setPage((current) => Math.min(pageCount, current + 1))} disabled={page >= pageCount}>
                            <Icon name="arrow-right" size={17} />
                          </button>
                        </nav>
                      </td>
                    </tr>
                  </tfoot>
                )}
              </table>
            </div>
          </div>
        </section>
      </section>
    </main>
  );
}
