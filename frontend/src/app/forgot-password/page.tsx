"use client";

import { useState } from "react";
import Link from "next/link";
import { authApi } from "../lib/auth-api";
import { AuthNotice } from "../lib/AuthNotice";
import { Icon } from "../lib/Icon";

export default function ForgotPasswordPage() {
  const [email, setEmail] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setNotice("");
    try {
      await authApi.requestPasswordReset(email.trim());
      setNotice("If the account is eligible, a password reset link has been emailed.");
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "Password reset could not be requested.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="auth-page">
      <section className="auth-card">
        <div className="auth-card-heading"><p className="eyebrow">ACCOUNT RECOVERY</p><h2>Reset your password.</h2><p>Enter your work email and we will send a secure reset link when the account is eligible.</p></div>
        <form className="auth-form" onSubmit={submit}>
          <label className="auth-field">Work email<input required type="email" autoComplete="email" value={email} onChange={event => setEmail(event.target.value)} placeholder="you@hospital.com" /></label>
          <button className="auth-submit" disabled={busy}>{busy ? "Sending…" : "Send reset link"} <Icon name="arrow-up-right" size={17}/></button>
        </form>
        <AuthNotice message={notice} />
        <Link className="recovery-back-link" href="/login"><Icon name="chevron-left" size={15}/> Return to sign in</Link>
      </section>
    </main>
  );
}
