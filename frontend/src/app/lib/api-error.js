export async function apiErrorMessage(response, fallback) {
  // Read a clone so callers can still consume the original response body.
  const body = await response.clone().json().catch(() => null);
  const detail = body?.detail;

  if (typeof detail === "string") return detail;
  if (typeof detail?.message === "string") return detail.message;

  if (Array.isArray(detail)) {
    const messages = detail
      .map((item) => {
        const field = item?.field || (Array.isArray(item?.loc) ? item.loc[item.loc.length - 1] : "");
        const message = item?.message || item?.msg;
        return message ? (field ? `${field}: ${message}` : message) : "";
      })
      .filter(Boolean);

    if (messages.length) return messages.join(" ");
  }

  return fallback;
}
