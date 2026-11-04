"use client";

import { FormEvent, useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { authApi } from "../lib/auth-api";

export default function OrganizationAdmin() {
  const router = useRouter();
  const [email, setEmail] = useState("");
  const [code, setCode] = useState("");
  const [error, setError] = useState("");
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    const params = typeof window === "undefined" ? null : new URLSearchParams(window.location.search);
    const invitedEmail = params?.get("email");
    if (invitedEmail) queueMicrotask(() => setEmail(invitedEmail));
  }, []);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setSubmitting(true);
    try {
      await authApi.acceptOrganizationInvitation(email.trim(), code);
      router.replace("/hospital");
      router.refresh();
    } catch (err) {
      const message = err instanceof Error ? err.message : "Unable to activate this workspace.";
      setError(message === "Failed to fetch" ? "Unable to reach the server. Check your connection and try again." : message);
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <main className="management-page">
      <header className="management-header">
        <Link className="brand" href="/"><span className="brand-mark"><span/><span/><span/><span/></span><span className="brand-name">discharge<span>summary</span></span></Link>
        <Link href="/login" className="management-back">Sign in</Link>
      </header>
      <div className="management-content">
        <div className="management-intro">
          <p className="eyebrow">FIRST ADMIN ACTIVATION</p>
          <h1>Activate your <em>workspace.</em></h1>
          <p>Enter the work email and the one-time activation code issued by your platform provider.</p>
        </div>
        <div className="management-grid">
          <section className="management-card onboarding-card">
            <form onSubmit={handleSubmit}>
              <div className="management-card-head"><div><h2>Activate workspace</h2><p>Use the activation code provided by your platform developer.</p></div></div>
              {error && <div className="management-error" role="alert">{error}</div>}
              <label className="management-field">Work email
                <input type="email" value={email} onChange={(event) => setEmail(event.target.value)} required autoComplete="email" />
              </label>
              <label className="management-field">Activation code
                <input value={code} onChange={(event) => setCode(event.target.value.replace(/\D/g, "").slice(0, 6))} inputMode="numeric" autoComplete="off" pattern="[0-9]{6}" required />
              </label>
              <button className="management-primary" type="submit" disabled={submitting}>{submitting ? "Activating..." : "Activate workspace"}</button>
            </form>
          </section>
          <aside className="management-side">
            <div className="management-side-mark">✳</div>
            <h2>Secure by design.</h2>
            <ul><li>Platform administration is restricted to configured platform owners.</li><li>Hospital workspaces remain isolated.</li><li>Activation codes are email-bound, time-limited, and single-use.</li></ul>
          </aside>
        </div>
      </div>
    </main>
  );
}
