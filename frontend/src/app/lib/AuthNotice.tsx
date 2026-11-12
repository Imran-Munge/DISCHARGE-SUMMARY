import { authNoticeKind, type AuthNoticeKind } from "./auth-notice";

export function AuthNotice({
  message,
  kind,
}: {
  message: string;
  kind?: AuthNoticeKind;
}) {
  if (!message) return null;
  const resolvedKind = kind || authNoticeKind(message);
  const accessibleRole = resolvedKind === "error" ? "alert" : "status";
  return (
    <p
      className={`auth-notice auth-notice-${resolvedKind}`}
      role={accessibleRole}
      aria-live={resolvedKind === "error" ? "assertive" : "polite"}
    >
      {message}
    </p>
  );
}
