export function summarizeBatch(batch) {
  const items = Array.isArray(batch?.items) ? batch.items : [];
  const total = items.length;
  const completed = items.filter((item) => item.status === "completed").length;
  const processing = items.filter((item) => item.status === "processing").length;
  const queued = items.filter((item) => item.status === "queued").length;
  const failed = items.filter((item) => item.status === "failed").length;
  const cancelled = items.filter((item) => item.status === "cancelled").length;
  const percent = total === 0 ? 0 : Math.round((completed / total) * 100);
  return {
    total,
    completed,
    processing,
    queued,
    failed,
    cancelled,
    percent,
    active: ["queued", "processing"].includes(batch?.status),
    needsAttention: failed > 0 || batch?.status === "partially_failed" || batch?.status === "failed",
  };
}

export function matchesBatchFilter(batch, filter, query = "") {
  const summary = summarizeBatch(batch);
  const normalizedQuery = query.trim().toLowerCase();
  const searchable = [
    batch?.id,
    ...(batch?.items || []).flatMap((item) => [
      item.patient?.name,
      item.patient?.patient_code,
      item.encounter?.encounter_number,
    ]),
  ].filter(Boolean).join(" ").toLowerCase();

  if (normalizedQuery && !searchable.includes(normalizedQuery)) return false;
  if (filter === "active") return summary.active;
  if (filter === "attention") return summary.needsAttention;
  if (filter === "completed") return ["completed", "partially_failed", "failed", "cancelled"].includes(batch?.status);
  if (filter === "ready") return batch?.status === "created";
  return true;
}
