const API_BASE_URL = (process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000").replace(/\/$/, "");
import { apiErrorMessage } from "./api-error.js";
import { invitationAcceptPayload } from "./invitation-flow.js";

type LoginResult = { status: "authenticated" | "onboarding_required"; user: { is_platform_admin: boolean } | null };
export type CurrentUser = {
  user_id: string;
  email: string | null;
  memberships: { tenant_id: string; tenant_name: string; role: string }[];
  is_platform_admin: boolean;
};

async function authFetch<T>(path: string, options: RequestInit = {}): Promise<T> {
  const response = await fetch(`${API_BASE_URL}${path}`, {
    ...options,
    credentials: "include",
    headers: {
      "Content-Type": "application/json",
      ...(options.headers || {}),
    },
  });
  if (!response.ok) {
    throw new Error(await apiErrorMessage(response, "Authentication request failed"));
  }
  if (response.status === 204) return undefined as T;
  return response.json();
}

export const authApi = {
  me: () => authFetch<CurrentUser>("/v1/auth/me"),
  logout: () => authFetch<void>("/v1/auth/logout", { method: "POST" }),
  passwordLogin: (username: string, password: string) =>
    authFetch<LoginResult>("/v1/auth/password/login", { method: "POST", body: JSON.stringify({ username, password }) }),
  requestPasswordReset: (email: string) =>
    authFetch("/v1/auth/password-reset/request", { method: "POST", body: JSON.stringify({ email }) }),
  confirmPasswordReset: (token: string, password: string) =>
    authFetch("/v1/auth/password-reset/confirm", { method: "POST", body: JSON.stringify({ token, password }) }),
  sendOtp: (phone: string, purpose: "login" | "phone_password_reset" = "login") =>
    authFetch<{ challenge_id: string | null; retry_after_seconds: number }>("/v1/auth/otp/send", {
      method: "POST",
      body: JSON.stringify({ phone, purpose }),
    }),
  verifyOtp: (challengeId: string, phone: string, code: string) =>
    authFetch("/v1/auth/otp/verify", {
      method: "POST",
      body: JSON.stringify({ challenge_id: challengeId, phone, code }),
    }),
  googleChallenge: () =>
    authFetch<{ challenge_id: string; nonce: string; state: string }>("/v1/auth/challenges/google", { method: "POST" }),
  googleLogin: (idToken: string, challengeId: string, state: string) =>
    authFetch<LoginResult>("/v1/auth/google", {
      method: "POST",
      body: JSON.stringify({ id_token: idToken, challenge_id: challengeId, state }),
    }),
  acceptInvitation: (email: string, pin: string, password: string) =>
    authFetch("/v1/auth/invitations/accept", { method: "POST", body: JSON.stringify(invitationAcceptPayload(email, pin, password)) }),
  acceptOrganizationInvitation: (email: string, pin: string, organizationName?: string) =>
    authFetch("/v1/auth/invitations/accept", {
      method: "POST",
      body: JSON.stringify({ email: email.trim(), pin, organization_name: organizationName?.trim() }),
    }),
  resetPhonePassword: (challengeId: string, phone: string, code: string, password: string) =>
    authFetch("/v1/auth/phone-password-reset/verify", {
      method: "POST",
      body: JSON.stringify({ challenge_id: challengeId, phone, code, password }),
    }),
};
