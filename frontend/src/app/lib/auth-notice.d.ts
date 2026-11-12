export type AuthNoticeKind = "error" | "success" | "info";
export function authNoticeKind(message: string): AuthNoticeKind;
export function authNoticeRole(message: string): "alert" | "status";
