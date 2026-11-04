const API_BASE_URL = (process.env.NEXT_PUBLIC_API_BASE_URL || "http://127.0.0.1:8000").replace(/\/$/, "");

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
    const body = await response.json().catch(() => null);
    if (typeof body?.detail === "string") throw new Error(body.detail);
    if (typeof body?.detail?.message === "string") throw new Error(body.detail.message);
    throw new Error("Authentication request failed");
  }
  if (response.status === 204) return undefined as T;
  return response.json();
}

export const authApi = {
  me: () => authFetch("/v1/auth/me"),
  logout: () => authFetch<void>("/v1/auth/logout", { method: "POST" }),
  passwordLogin: (email: string, password: string) =>
    authFetch("/v1/auth/password/login", { method: "POST", body: JSON.stringify({ email, password }) }),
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
    authFetch("/v1/auth/google", {
      method: "POST",
      body: JSON.stringify({ id_token: idToken, challenge_id: challengeId, state }),
    }),
  acceptInvitation: (email: string, pin: string, password: string) =>
    authFetch("/v1/auth/invitations/accept", { method: "POST", body: JSON.stringify({ email, pin, password }) }),
  resetPhonePassword: (challengeId: string, phone: string, code: string, password: string) =>
    authFetch("/v1/auth/phone-password-reset/verify", {
      method: "POST",
      body: JSON.stringify({ challenge_id: challengeId, phone, code, password }),
    }),
};
