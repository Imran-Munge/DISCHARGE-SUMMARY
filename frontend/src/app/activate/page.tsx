"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { authApi } from "../lib/auth-api";
import { AuthNotice } from "../lib/AuthNotice";

export default function ActivatePage() {
  const router = useRouter();
  const [email, setEmail] = useState("");
  const [code, setCode] = useState("");
  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    const params = typeof window === "undefined" ? null : new URLSearchParams(window.location.search);
    const invitedEmail = params?.get("email");
    if (invitedEmail) queueMicrotask(() => setEmail(invitedEmail));
  }, []);

  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (password !== confirmPassword) {
      setNotice("Passwords do not match.");
      return;
    }
    setBusy(true);
    setNotice("");
    try {
      await authApi.acceptInvitation(email.trim(), code, password);
      router.push("/login");
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "Invitation could not be activated.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="auth-page">
      <section className="auth-card">
        <div className="auth-card-heading"><p className="eyebrow">INVITATION ACTIVATION</p><h2>Activate your account.</h2><p>Use the email and one-time code included in your hospital invitation.</p></div>
        <form className="auth-form" onSubmit={submit}>
          <label className="auth-field">Invited work email<input required type="email" autoComplete="email" value={email} onChange={event => setEmail(event.target.value)} /></label>
          <label className="auth-field">6-digit invitation code<input required inputMode="numeric" pattern="[0-9]{6}" maxLength={6} value={code} onChange={event => setCode(event.target.value.replace(/\D/g, "").slice(0, 6))} /></label>
          <label className="auth-field">Create password<input required minLength={10} type="password" autoComplete="new-password" value={password} onChange={event => setPassword(event.target.value)} /></label>
          <label className="auth-field">Confirm password<input required minLength={10} type="password" autoComplete="new-password" value={confirmPassword} onChange={event => setConfirmPassword(event.target.value)} /></label>
          <button className="auth-submit" disabled={busy}>{busy ? "Activating…" : "Verify invitation and activate"} <span>↗</span></button>
        </form>
        <AuthNotice message={notice} />
        <Link href="/login">Return to sign in</Link>
      </section>
    </main>
  );
}
