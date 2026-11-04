"use client";

import { useState } from "react";
import Link from "next/link";

type Mode = "login" | "signup";
type Method = "email" | "mobile";

export default function LoginPage() {
  const [mode, setMode] = useState<Mode>("login");
  const [method, setMethod] = useState<Method>("email");
  const [notice, setNotice] = useState("");

  function handleSubmit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setNotice("Your account flow is ready for secure authentication setup. No credentials have been sent or stored.");
  }

  return (
    <main className="auth-page">
      <div className="auth-grain" aria-hidden="true" />
      <header className="auth-header">
        <Link className="brand auth-brand" href="/" aria-label="Discharge Summary home">
          <span className="brand-mark"><span/><span/><span/><span/></span>
          <span className="brand-name">discharge<span>summary</span></span>
        </Link>
        <span className="auth-header-note">A calmer way to close the care journey</span>
      </header>

      <section className="auth-layout">
        <div className="auth-story">
          <p className="eyebrow">CLINICAL DOCUMENTATION, REIMAGINED</p>
          <h1>Care comes first.<br/><em>We’ll handle the paperwork.</em></h1>
          <p className="auth-story-copy">Turn patient records into clear, source-linked discharge drafts — with every clinical decision kept in your hands.</p>
          <div className="auth-proof">
            <div className="auth-proof-mark">✳</div>
            <div><strong>Built around clinical trust.</strong><span>Review every detail. Approve every summary.</span></div>
          </div>
          <div className="auth-illustration" aria-hidden="true">
            <div className="auth-orbit orbit-one"/><div className="auth-orbit orbit-two"/>
            <div className="auth-document"><div className="auth-doc-top"><span/><span/><span/></div><div className="auth-doc-seal">+</div><i/><i/><i/><div className="auth-doc-highlight"/></div>
            <div className="auth-float-note"><span>✓</span> Clinician reviewed</div>
            <div className="auth-dot dot-one"/><div className="auth-dot dot-two"/><div className="auth-dot dot-three"/>
          </div>
          <div className="auth-story-footer"><span>01 — SOURCE-LINKED</span><span>02 — HUMAN-APPROVED</span><span>03 — HOSPITAL-READY</span></div>
        </div>

        <section className="auth-card" aria-label={mode === "login" ? "Sign in" : "Create account"}>
          <div className="auth-card-heading">
            <p className="eyebrow">{mode === "login" ? "WELCOME BACK" : "GET STARTED"}</p>
            <h2>{mode === "login" ? "Sign in to your workspace." : "Create your workspace."}</h2>
            <p>{mode === "login" ? "Pick up where your care team left off." : "A better discharge workflow starts here."}</p>
          </div>

          <div className="auth-mode-switch" role="tablist" aria-label="Account access">
            <button type="button" role="tab" aria-selected={mode === "login"} className={mode === "login" ? "active" : ""} onClick={() => { setMode("login"); setNotice(""); }}>Sign in</button>
            <button type="button" role="tab" aria-selected={mode === "signup"} className={mode === "signup" ? "active" : ""} onClick={() => { setMode("signup"); setNotice(""); }}>Create account</button>
          </div>

          <button type="button" className="auth-google" onClick={() => setNotice("Google sign-in will be available after Google OAuth credentials are configured.")}>
            <svg viewBox="0 0 48 48" aria-hidden="true"><path fill="#EA4335" d="M24 9.5c3.54 0 6.71 1.22 9.21 3.6l6.85-6.85C35.9 2.38 30.47 0 24 0 14.62 0 6.51 5.38 2.56 13.22l7.98 6.19C12.43 13.72 17.74 9.5 24 9.5Z"/><path fill="#4285F4" d="M46.98 24.55c0-1.57-.15-3.09-.38-4.55H24v9.02h12.9c-.58 2.96-2.26 5.48-4.73 7.18l7.27 5.64c4.25-3.92 7.54-9.7 7.54-17.29Z"/><path fill="#FBBC05" d="M10.54 28.59A14.4 14.4 0 0 1 9.75 24c0-1.59.27-3.13.76-4.59l-7.98-6.19A23.9 23.9 0 0 0 0 24c0 3.87.93 7.54 2.56 10.78l7.98-6.19Z"/><path fill="#34A853" d="M24 48c6.47 0 11.91-2.13 15.88-5.81l-7.27-5.64c-2.02 1.36-4.61 2.17-8.61 2.17-6.26 0-11.57-4.22-13.46-9.91l-7.98 6.19C6.51 42.62 14.62 48 24 48Z"/></svg>
            Continue with Google
          </button>

          <div className="auth-divider"><span/> <small>OR CONTINUE WITH</small> <span/></div>

          <div className="auth-method-switch">
            <button type="button" className={method === "email" ? "active" : ""} onClick={() => { setMethod("email"); setNotice(""); }}>Email address</button>
            <button type="button" className={method === "mobile" ? "active" : ""} onClick={() => { setMethod("mobile"); setNotice(""); }}>Mobile number</button>
          </div>

          <form className="auth-form" onSubmit={handleSubmit}>
            {mode === "signup" && <label className="auth-field">Full name<input required autoComplete="name" placeholder="e.g. Dr. Aditi Mehta"/></label>}
            {mode === "signup" && <label className="auth-field">Hospital / organisation<input required autoComplete="organization" placeholder="Enter your hospital name"/></label>}
            {method === "email" ? <label className="auth-field">Work email<input required type="email" autoComplete="email" placeholder="you@hospital.com"/></label> : <label className="auth-field">Mobile number<div className="phone-input"><span>🇮🇳 +91</span><input required type="tel" inputMode="numeric" autoComplete="tel-national" pattern="[0-9]{10}" placeholder="10-digit mobile number"/></div></label>}
            <label className="auth-field">Password<input required type="password" autoComplete={mode === "login" ? "current-password" : "new-password"} minLength={8} placeholder="At least 8 characters"/></label>
            {mode === "login" && <div className="auth-form-meta"><label className="auth-remember"><input type="checkbox"/> Remember me</label><button type="button" onClick={() => setNotice("Password recovery will be enabled when the authentication service is connected.")}>Forgot password?</button></div>}
            <button className="auth-submit" type="submit">{mode === "login" ? "Sign in to workspace" : "Create your account"} <span>↗</span></button>
          </form>

          {notice && <p className="auth-notice" role="status">{notice}</p>}
          <p className="auth-terms">By continuing, you agree to our <a href="#terms">Terms of Service</a> and <a href="#privacy">Privacy Policy</a>.</p>
          <div className="auth-security"><span>⌑</span><p><strong>Your clinical workspace stays protected.</strong><br/>Patient information should only be accessed through an authorised hospital account.</p></div>
        </section>
      </section>
      <footer className="auth-footer"><span>© 2026 Discharge Summary</span><span>Clinical decisions stay with clinicians.</span><a href="mailto:support@dischargesummary.in">Need help? Contact support ↗</a></footer>
    </main>
  );
}
