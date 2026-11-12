export function authNoticeKind(message) {
  const normalized = message.toLowerCase();
  if (
    normalized.includes("success") ||
    normalized.includes("signed in") ||
    normalized.includes("hospital created") ||
    normalized.includes("invitation created") ||
    normalized.includes("workspace created")
  ) {
    return "success";
  }
  if (
    normalized.includes("failed") ||
    normalized.includes("invalid") ||
    normalized.includes("incorrect") ||
    normalized.includes("expired") ||
    normalized.includes("error") ||
    normalized.includes("unable") ||
    normalized.includes("denied") ||
    normalized.includes("required") ||
    normalized.includes("requires") ||
    normalized.includes("mismatch") ||
    normalized.includes("not completed") ||
    normalized.includes("do not match") ||
    normalized.includes("authentication") ||
    normalized.includes("could not") ||
    normalized.includes("not verified") ||
    normalized.includes("network") ||
    normalized.includes("access denied")
  ) {
    return "error";
  }
  return "info";
}

export function authNoticeRole(message) {
  return authNoticeKind(message) === "error" ? "alert" : "status";
}
