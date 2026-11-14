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

let currentUserPromise: Promise<CurrentUser> | null = null;

function clearCurrentUserCache(): void {
  currentUserPromise = null;
}

function fetchCurrentUser(): Promise<CurrentUser> {
  if (!currentUserPromise) {
    currentUserPromise = authFetch<CurrentUser>("/v1/auth/me").catch((error) => {
      currentUserPromise = null;
      throw error;
    });
  }
  return currentUserPromise;
}

async function authFetch<T>(path: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers);
  // JSON content types are only needed when sending a JSON body. Setting this
  // on GET requests causes an avoidable CORS preflight on cross-origin APIs.
  if (options.body != null && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  const response = await fetch(`${API_BASE_URL}${path}`, {
    ...options,
    credentials: "include",
    headers,
  });
  if (!response.ok) {
    if (response.status === 401) clearCurrentUserCache();
    throw new Error(await apiErrorMessage(response, "Authentication request failed"));
  }
  if (response.status === 204) return undefined as T;
  return response.json();
}

export const authApi = {
  me: fetchCurrentUser,
  logout: async () => {
    try {
      return await authFetch<void>("/v1/auth/logout", { method: "POST" });
    } finally {
      clearCurrentUserCache();
    }
  },
  passwordLogin: async (username: string, password: string) => {
    const result = await authFetch<LoginResult>("/v1/auth/password/login", {
      method: "POST",
      body: JSON.stringify({ username, password }),
    });
    clearCurrentUserCache();
    return result;
  },
  requestPasswordReset: (email: string) =>
    authFetch("/v1/auth/password-reset/request", { method: "POST", body: JSON.stringify({ email }) }),
  confirmPasswordReset: async (token: string, password: string) => {
    const result = await authFetch("/v1/auth/password-reset/confirm", {
      method: "POST",
      body: JSON.stringify({ token, password }),
    });
    clearCurrentUserCache();
    return result;
  },
  sendOtp: (phone: string, purpose: "login" | "phone_password_reset" = "login") =>
    authFetch<{ challenge_id: string | null; retry_after_seconds: number }>("/v1/auth/otp/send", {
      method: "POST",
      body: JSON.stringify({ phone, purpose }),
    }),
  verifyOtp: async (challengeId: string, phone: string, code: string) => {
    const result = await authFetch("/v1/auth/otp/verify", {
      method: "POST",
      body: JSON.stringify({ challenge_id: challengeId, phone, code }),
    });
    clearCurrentUserCache();
    return result;
  },
  googleChallenge: () =>
    authFetch<{ challenge_id: string; nonce: string; state: string }>("/v1/auth/challenges/google", { method: "POST" }),
  googleLogin: async (idToken: string, challengeId: string, state: string) => {
    const result = await authFetch<LoginResult>("/v1/auth/google", {
      method: "POST",
      body: JSON.stringify({ id_token: idToken, challenge_id: challengeId, state }),
    });
    clearCurrentUserCache();
    return result;
  },
  acceptInvitation: async (email: string, pin: string, password: string) => {
    const result = await authFetch("/v1/auth/invitations/accept", {
      method: "POST",
      body: JSON.stringify(invitationAcceptPayload(email, pin, password)),
    });
    clearCurrentUserCache();
    return result;
  },
  acceptOrganizationInvitation: async (email: string, pin: string, organizationName?: string) => {
    const result = await authFetch("/v1/auth/invitations/accept", {
      method: "POST",
      body: JSON.stringify({ email: email.trim(), pin, organization_name: organizationName?.trim() }),
    });
    clearCurrentUserCache();
    return result;
  },
  resetPhonePassword: async (challengeId: string, phone: string, code: string, password: string) => {
    const result = await authFetch("/v1/auth/phone-password-reset/verify", {
      method: "POST",
      body: JSON.stringify({ challenge_id: challengeId, phone, code, password }),
    });
    clearCurrentUserCache();
    return result;
  },
};
