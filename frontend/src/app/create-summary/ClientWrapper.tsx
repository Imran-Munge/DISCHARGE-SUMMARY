"use client";

import dynamic from "next/dynamic";

// Dynamically import the heavy client component with no SSR
const CreateSummaryClient = dynamic(
  () => import("./CreateSummaryClient"),
  { ssr: false, loading: () => <div className="patient-workspace create-summary-page" style={{ padding: "2rem" }}><div className="loading-spinner" style={{ margin: "0 auto 1rem" }} /><p>Loading Create Summary…</p></div> }
);

export default function CreateSummaryClientWrapper() {
  return <CreateSummaryClient />;
}
