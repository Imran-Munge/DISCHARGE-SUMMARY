"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import Script from "next/script";
import { authApi } from "../lib/auth-api";
import { AuthNotice } from "../lib/AuthNotice";

type GoogleIdentityServices = {
  accounts: {
    id: {
      initialize: (options: {
        client_id: string;
        nonce: string;
        auto_select: boolean;
        context: "signin";
        cancel_on_tap_outside: boolean;
        callback: (response: { credential?: string }) => void;
        error_callback?: (error: { type?: string }) => void;
      }) => void;
      renderButton: (parent: HTMLElement, options: {
        type?: "standard"; theme?: "outline"; size?: "large";
        shape?: "rectangular"; text?: "signin_with" | "continue_with"; width?: number;
      }) => void;
    };
  };
};

export default function LoginPage() {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [pin, setPin] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [showActivation, setShowActivation] = useState(false);
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const googleClientId = process.env.NEXT_PUBLIC_GOOGLE_CLIENT_ID;
  const googleButtonRef = useRef<HTMLDivElement>(null);

  useEffect(() => { authApi.me().catch(() => undefined); }, []);

  async function initializeGoogleSignIn() {
    const google = (window as Window & { google?: GoogleIdentityServices }).google;
    const button = googleButtonRef.current;
    if (!googleClientId || !google?.accounts?.id || !button) return;
    try {
      const challenge = await authApi.googleChallenge();
      google.accounts.id.initialize({
        client_id: googleClientId,
        nonce: challenge.nonce,
        auto_select: false,
        context: "signin",
        cancel_on_tap_outside: false,
        callback: async ({ credential }) => {
          if (!credential) { setNotice("Google did not return a sign-in credential. Please try again."); return; }
          setBusy(true);
          try {
            await authApi.googleLogin(credential, challenge.challenge_id, challenge.state);
            setNotice("Signed in. Opening your workspace…");
            window.location.assign("/");
          } catch (error) {
            setNotice(error instanceof Error ? error.message : "Only the configured platform owner can use Google sign-in.");
          } finally { setBusy(false); }
        },
        error_callback: () => setNotice("Google sign-in was not completed. Please try again."),
      });
      button.replaceChildren();
      google.accounts.id.renderButton(button, {
        type: "standard", theme: "outline", size: "large",
        shape: "rectangular", text: "continue_with", width: button.clientWidth || 400,
      });
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "Google sign-in is unavailable.");
    }
  }

  async function signIn(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true); setNotice("");
    try {
      await authApi.passwordLogin(email.trim(), password);
      window.location.assign("/");
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "Email or password is incorrect.");
    } finally { setBusy(false); }
  }

  async function activateInvitation(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (password !== confirmPassword) { setNotice("Your passwords do not match."); return; }
    setBusy(true); setNotice("");
    try {
      await authApi.acceptInvitation(email.trim(), pin, password);
      setNotice("Your account is ready. Opening your hospital workspace…");
      window.location.assign("/");
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "Invitation could not be activated.");
    } finally { setBusy(false); }
  }

  return (
    <main className="auth-page">
      {googleClientId && <Script src="https://accounts.google.com/gsi/client" strategy="afterInteractive" onLoad={() => void initializeGoogleSignIn()} onError={() => setNotice("Google sign-in could not load. Check your network connection.")} />}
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
          <div className="auth-proof"><div className="auth-proof-mark">✳</div><div><strong>Built around clinical trust.</strong><span>Review every detail. Approve every summary.</span></div></div>
          <div className="auth-illustration" aria-hidden="true">
            <div className="auth-orbit orbit-one"/><div className="auth-orbit orbit-two"/>
            <div className="auth-document"><div className="auth-doc-top"><span/><span/><span/></div><div className="auth-doc-seal">+</div><i/><i/><i/><div className="auth-doc-highlight"/></div>
            <div className="auth-float-note"><span>✓</span> Clinician reviewed</div>
            <div className="auth-dot dot-one"/><div className="auth-dot dot-two"/><div className="auth-dot dot-three"/>
          </div>
          <div className="auth-story-footer"><span>01 — SOURCE-LINKED</span><span>02 — HUMAN-APPROVED</span><span>03 — HOSPITAL-READY</span></div>
        </div>

        <section className="auth-card" aria-label="Sign in">
          <div className="auth-card-heading">
            <p className="eyebrow">SECURE WORKSPACE ACCESS</p>
            <h2>{showActivation ? "Activate your invitation." : "Welcome back."}</h2>
            <p>{showActivation ? "Enter the one-time PIN sent to your invited email, then create your personal password." : "Platform owner: continue with Google. Hospital team: use your invited email and password."}</p>
          </div>

          <div className="auth-owner-panel">
            <p className="eyebrow">PLATFORM OWNER</p>
            <div ref={googleButtonRef} className="auth-google auth-google-button" aria-label="Continue with Google">
              {!googleClientId && <span>Continue with Google</span>}
            </div>
            <small>Google access is restricted to the configured platform-owner account.</small>
          </div>

          <div className="auth-divider"><span/> <small>HOSPITAL TEAM ACCESS</small> <span/></div>

          {!showActivation ? (
            <form className="auth-form" onSubmit={signIn}>
              <label className="auth-field">Work email<input required type="email" autoComplete="username" value={email} onChange={e=>setEmail(e.target.value)} placeholder="you@hospital.com"/></label>
              <label className="auth-field">Password<input required type="password" autoComplete="current-password" minLength={8} value={password} onChange={e=>setPassword(e.target.value)} placeholder="Your password"/></label>
              <button className="auth-submit" type="submit" disabled={busy}>{busy ? "Signing in…" : "Sign in to workspace"} <span>↗</span></button>
              <div className="auth-form-meta"><button type="button" onClick={async()=>{if(!email.trim()){setNotice("Enter your email first, then request a reset link.");return;}try{await authApi.requestPasswordReset(email.trim());setNotice("If the account is eligible, a password reset link has been emailed.");}catch(error){setNotice(error instanceof Error?error.message:"Password reset could not be requested.");}}}>Forgot password?</button><button type="button" onClick={()=>{setShowActivation(true);setNotice("");setPassword("");}}>Have an invitation PIN? Activate account</button></div>
            </form>
          ) : (
            <form className="auth-form" onSubmit={activateInvitation}>
              <label className="auth-field">Invited work email<input required type="email" autoComplete="email" value={email} onChange={e=>setEmail(e.target.value)} placeholder="the email your hospital invited"/></label>
              <label className="auth-field">6-digit invitation PIN<input required inputMode="numeric" autoComplete="one-time-code" pattern="[0-9]{6}" maxLength={6} value={pin} onChange={e=>setPin(e.target.value.replace(/\D/g,"").slice(0,6))} placeholder="Enter PIN from your email"/></label>
              <label className="auth-field">Create password or enter your current password<input required type="password" autoComplete="new-password" minLength={8} value={password} onChange={e=>setPassword(e.target.value)} placeholder="New: at least 10 characters"/></label>
              <label className="auth-field">Confirm password<input required type="password" autoComplete="new-password" minLength={8} value={confirmPassword} onChange={e=>setConfirmPassword(e.target.value)} placeholder="Re-enter your password"/></label>
              <button className="auth-submit" type="submit" disabled={busy}>{busy ? "Activating account…" : "Verify PIN & create account"} <span>↗</span></button>
              <div className="auth-form-meta"><button type="button" onClick={()=>{setShowActivation(false);setNotice("");setPin("");setPassword("");setConfirmPassword("");}}>Back to sign in</button></div>
            </form>
          )}

          <AuthNotice message={notice}/>
          <p className="auth-terms">By continuing, you agree to our <a href="#terms">Terms of Service</a> and <a href="#privacy">Privacy Policy</a>.</p>
          <div className="auth-security"><span>⌑</span><p><strong>Your clinical workspace stays protected.</strong><br/>Only invited team members can access hospital information.</p></div>
        </section>
      </section>
      <footer className="auth-footer"><span>© 2026 Discharge Summary</span><span>Clinical decisions stay with clinicians.</span><a href="mailto:blackmintlabs@gmail.com">Need help? Contact support ↗</a></footer>
    </main>
  );
}
