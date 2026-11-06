"use client";

/* eslint-disable react-hooks/set-state-in-effect */

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import Script from "next/script";
import { authApi } from "../lib/auth-api";
import { AuthNotice } from "../lib/AuthNotice";
import { Icon } from "../lib/Icon";

type GoogleIdentityServices = {
  accounts: { id: {
    initialize: (options: { client_id: string; nonce: string; auto_select: boolean; context: "signin"; cancel_on_tap_outside: boolean; callback: (response: { credential?: string }) => void; error_callback?: () => void }) => void;
    renderButton: (parent: HTMLElement, options: { type?: "standard"; theme?: "outline"; size?: "large"; shape?: "rectangular"; text?: "continue_with"; width?: number }) => void;
  }};
};

export default function LoginPage() {
  const [choice, setChoice] = useState<"choose" | "admin" | "user">("admin");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [showPassword, setShowPassword] = useState(false);
  const [agreeTerms, setAgreeTerms] = useState(false);
  const googleClientId = process.env.NEXT_PUBLIC_GOOGLE_CLIENT_ID;
  const googleButtonRef = useRef<HTMLDivElement>(null);
  const googleInitialized = useRef(false);

  async function initializeGoogleSignIn() {
    const google = (window as Window & { google?: GoogleIdentityServices }).google;
    const button = googleButtonRef.current;
    if (!googleClientId || !google?.accounts?.id || !button) return;
    try {
      const challenge = await authApi.googleChallenge();
      google.accounts.id.initialize({
        client_id: googleClientId, nonce: challenge.nonce, auto_select: false,
        context: "signin", cancel_on_tap_outside: false,
        callback: async ({ credential }) => {
          if (!credential) { setNotice("Google did not return a sign-in credential."); return; }
          setBusy(true); setNotice("");
          try {
            const result = await authApi.googleLogin(credential, challenge.challenge_id, challenge.state);
            if (!result.user?.is_platform_admin) throw new Error("This Google account is not the configured platform owner.");
            window.location.assign("/admin");
          } catch (error) {
            setNotice(error instanceof Error ? error.message : "Google sign-in failed.");
          } finally { setBusy(false); }
        },
        error_callback: () => setNotice("Google sign-in was not completed."),
      });
      button.replaceChildren();
      google.accounts.id.renderButton(button, { type: "standard", theme: "outline", size: "large", shape: "rectangular", text: "continue_with", width: button.clientWidth || 360 });
      googleInitialized.current = true;
    } catch (error) { setNotice(error instanceof Error ? error.message : "Google sign-in is unavailable."); }
  }

  useEffect(() => {
    if (choice === "admin") void initializeGoogleSignIn();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [choice]);

  async function signIn(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault(); setBusy(true); setNotice("");
    if (!agreeTerms) {
      setNotice("Please accept the Terms &amp; Conditions and Privacy Policy before signing in.");
      setBusy(false);
      return;
    }
    try {
      await authApi.passwordLogin(username.trim(), password);
      setPassword("");
      setUsername("");
      window.location.assign("/dashboard");
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "Username or password is incorrect.");
    } finally { setBusy(false); }
  }

  return (
    <main className="ds-login-page">
      {googleClientId && <Script src="https://accounts.google.com/gsi/client" strategy="afterInteractive" onLoad={() => void initializeGoogleSignIn()} onError={() => setNotice("Google sign-in could not load.")} />}
      <header className="ds-login-header">
        <Link className="brand auth-brand" href="/" aria-label="Discharge Summary home">
          <span className="brand-mark"><span/><span/><span/><span/></span>
          <span className="brand-name">discharge<span>summary</span></span>
        </Link>
        <div className="ds-login-header-actions">
          <span className="ds-header-note">A calmer way to close the care journey</span>
          <button type="button" className="ds-theme-toggle" aria-label="Toggle theme" onClick={() => document.documentElement.classList.toggle("login-dark")}>☾</button>
        </div>
      </header>

      <section className="ds-login-layout">
        <div className="ds-login-hero">
          <div className="ds-hero-image" aria-hidden="true" />
          <div className="ds-hero-content">
            <div className="ds-hero-kicker"><span className="ds-pulse-mark">⌁</span> CLINICAL DOCUMENTATION, REIMAGINED</div>
            <h1>From Patient Data to<br/>Discharge Summary,<br/><em>Faster.</em></h1>
            <p className="ds-hero-description">A secure, AI-assisted workspace for hospitals to create accurate, complete, and clinician-approved discharge summaries.</p>
            <div className="ds-benefits">
              <div><span className="ds-benefit-icon">ϟ</span><strong>Save Time</strong><small>Generate in minutes</small></div>
              <div><span className="ds-benefit-icon">◇</span><strong>Reduce Errors</strong><small>Clinical data checks</small></div>
              <div><span className="ds-benefit-icon">▤</span><strong>Stay Compliant</strong><small>Hospital-ready formats</small></div>
            </div>
          </div>
          <div className="ds-hero-caption">A more considered way to complete the care journey.</div>
        </div>

        <div className="ds-login-card">
          <div className="ds-card-mark"><span/><span/><span/><span/></div>
          <p className="ds-card-eyebrow">YOUR HOSPITAL WORKSPACE</p>
          <h2>Welcome to<br/><span>Discharge Summary</span></h2>
          <p className="ds-card-subtitle">Sign in to access your hospital workspace</p>

          <div className="ds-role-tabs" role="tablist" aria-label="Choose account type">
            <button type="button" role="tab" aria-selected={choice === "admin"} className={choice === "admin" ? "active" : ""} onClick={() => { setChoice("admin"); setNotice(""); }}>
              <Icon name="hospital" size={19}/> Admin
            </button>
            <button type="button" role="tab" aria-selected={choice === "user"} className={choice === "user" ? "active" : ""} onClick={() => { setChoice("user"); setNotice(""); }}>
              <Icon name="user-round" size={19}/> User
            </button>
          </div>

          {choice === "admin" ? (
            <div className="ds-auth-content">
              <form className="auth-form ds-user-form" onSubmit={signIn}>
                <label className="auth-field ds-field">Email address
                  <input required type="email" autoComplete="email" value={username} onChange={e=>setUsername(e.target.value)} placeholder="Enter your email address" autoCapitalize="none" spellCheck={false}/>
                </label>
                <label className="auth-field ds-field">
                  <span className="ds-password-label"><span>Password</span><Link href="/forgot-password">Forgot password?</Link></span>
                  <span className="ds-password-input">
                    <input required type={showPassword ? "text" : "password"} autoComplete="current-password" minLength={8} value={password} onChange={e=>setPassword(e.target.value)} placeholder="Enter your password"/>
                    <button type="button" onClick={() => setShowPassword(value => !value)} aria-label={showPassword ? "Hide password" : "Show password"}>{showPassword ? "◉" : "○"}</button>
                  </span>
                </label>
                <label className="auth-field ds-field legal-agreement">
                  <input type="checkbox" checked={agreeTerms} onChange={(e) => setAgreeTerms(e.target.checked)} required />
                  <span>I agree to the <Link href="/terms" target="_blank" rel="noopener noreferrer">Terms &amp; Conditions</Link> and acknowledge the <Link href="/privacy-policy" target="_blank" rel="noopener noreferrer">Privacy Policy</Link>.</span>
                </label>
                <button className="auth-submit ds-submit" type="submit" disabled={busy || !agreeTerms}>{busy ? "Signing in…" : "Sign In"} <Icon name="arrow-up-right" size={18}/></button>
              </form>
              <div className="ds-auth-divider"><span>or continue with</span></div>
              <div ref={googleButtonRef} className="auth-google auth-google-button ds-google-button" aria-label="Continue with Google">
                {!googleClientId && <span>Google sign-in is not configured</span>}
              </div>
            </div>
          ) : (
            <form className="auth-form ds-user-form" onSubmit={signIn}>
              <label className="auth-field ds-field">Username
                <input required autoComplete="username" value={username} onChange={e=>setUsername(e.target.value)} placeholder="Enter your username"/>
              </label>
              <label className="auth-field ds-field">
                <span className="ds-password-label"><span>Password</span><Link href="/forgot-password">Forgot password?</Link></span>
                <span className="ds-password-input">
                  <input required type={showPassword ? "text" : "password"} autoComplete="current-password" minLength={8} value={password} onChange={e=>setPassword(e.target.value)} placeholder="Enter your password"/>
                  <button type="button" onClick={() => setShowPassword(value => !value)} aria-label={showPassword ? "Hide password" : "Show password"}>{showPassword ? "◉" : "○"}</button>
                </span>
              </label>
                <label className="auth-field ds-field legal-agreement">
                  <input type="checkbox" checked={agreeTerms} onChange={(e) => setAgreeTerms(e.target.checked)} required />
                  <span>I agree to the <Link href="/terms" target="_blank" rel="noopener noreferrer">Terms &amp; Conditions</Link> and acknowledge the <Link href="/privacy-policy" target="_blank" rel="noopener noreferrer">Privacy Policy</Link>.</span>
                </label>
              <button className="auth-submit ds-submit" type="submit" disabled={busy || !agreeTerms}>{busy ? "Signing in…" : "Sign In"} <Icon name="arrow-up-right" size={18}/></button>
            </form>
          )}

          <AuthNotice message={notice}/>
          <div className="ds-security-note"><span>♙</span> Secure access <i/> Private by design <i/> Clinician-led decisions</div>
          <div className="ds-login-legal">
            <Link href="/privacy-policy" target="_blank" rel="noopener noreferrer">Privacy Policy</Link>
            <Link href="/terms" target="_blank" rel="noopener noreferrer">Terms &amp; Conditions</Link>
          </div>
        </div>
      </section>
      <footer className="ds-login-footer"><span>© 2026 Discharge Summary</span><a href="mailto:blackmintlabs@gmail.com">Need help? Contact support ↗</a></footer>
    </main>
  );
}
