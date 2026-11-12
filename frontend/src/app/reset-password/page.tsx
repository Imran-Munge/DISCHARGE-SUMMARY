"use client";

import { useState } from "react";
import Link from "next/link";
import { authApi } from "../lib/auth-api";
import { AuthNotice } from "../lib/AuthNotice";

export default function ResetPasswordPage() {
  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [notice, setNotice] = useState("");

  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const token = new URLSearchParams(window.location.search).get("token");
    if (!token) {
      setNotice("This password reset link is invalid or incomplete.");
      return;
    }
    if (password !== confirmPassword) {
      setNotice("Passwords do not match.");
      return;
    }
    try {
      await authApi.confirmPasswordReset(token, password);
      setNotice("Password reset successfully. Your new session is active.");
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "Password reset failed.");
    }
  }

  return (
    <main className="auth-page">
      <section className="auth-card">
        <div className="auth-card-heading">
          <p className="eyebrow">ACCOUNT RECOVERY</p>
          <h2>Set a new password.</h2>
        </div>
        <form className="auth-form" onSubmit={submit}>
          <label className="auth-field">New password<input required minLength={8} type="password" autoComplete="new-password" value={password} onChange={(event) => setPassword(event.target.value)} /></label>
          <label className="auth-field">Confirm password<input required minLength={8} type="password" autoComplete="new-password" value={confirmPassword} onChange={(event) => setConfirmPassword(event.target.value)} /></label>
          <button className="auth-submit" type="submit">Reset password <span>↗</span></button>
        </form>
        <AuthNotice message={notice} />
        <Link href="/login">Return to sign in</Link>
      </section>
    </main>
  );
}
