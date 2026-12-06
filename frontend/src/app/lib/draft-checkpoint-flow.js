/**
 * Save/confirm the encounter draft checkpoint and validate the response contract.
 *
 * @param {object} options
 * @param {string} options.apiBase
 * @param {string} options.encounterId
 * @param {typeof fetch} [options.fetchFn]
 * @param {() => void} [options.onUnauthorized]
 */
export async function saveDraftCheckpoint({
  apiBase,
  encounterId,
  fetchFn = fetch,
  onUnauthorized,
}) {
  let response;
  try {
    response = await fetchFn(
      `${apiBase}/v1/encounters/${encodeURIComponent(encounterId)}/doctor-review/draft`,
      {
        method: "POST",
        credentials: "include",
        cache: "no-store",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      }
    );
  } catch {
    return {
      ok: false,
      unauthorized: false,
      message: "Draft checkpoint could not be confirmed. Check your connection and try again.",
    };
  }

  if (response.status === 401) {
    onUnauthorized?.();
    return {
      ok: false,
      unauthorized: true,
      message: "Your session has expired. Sign in again to continue.",
    };
  }

  const data = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = data && typeof data === "object" ? data.detail : null;
    let message = `Draft checkpoint could not be confirmed (HTTP ${response.status}).`;
    if (typeof detail === "string" && detail.trim()) {
      message = detail;
    } else if (Array.isArray(detail)) {
      const messages = detail.map((entry) => entry?.message || entry?.msg).filter(Boolean);
      if (messages.length) message = messages.join(" ");
    }
    return {
      ok: false,
      unauthorized: false,
      message,
    };
  }

  if (
    !data ||
    typeof data !== "object" ||
    data.encounter_id !== encounterId ||
    typeof data.normalized_status !== "string"
  ) {
    return {
      ok: false,
      unauthorized: false,
      message: "Draft checkpoint response did not match this encounter.",
    };
  }

  return {
    ok: true,
    unauthorized: false,
    checkpoint: {
      encounter_id: data.encounter_id,
      normalized_status: data.normalized_status || "partial",
      has_clinical_data: Boolean(data.has_clinical_data),
      normalization_available: Boolean(data.normalization_available),
      source_references: Array.isArray(data.source_references) ? data.source_references : [],
      warnings: Array.isArray(data.warnings) ? data.warnings : [],
      errors: Array.isArray(data.errors) ? data.errors : [],
    },
    message: "Draft checkpoint confirmed. Uncommitted section edits are not saved by this action.",
  };
}
