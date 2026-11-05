"use client";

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
  const [choice, setChoice] = useState<"choose" | "admin" | "user">("choose");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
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
    // Google Identity Services is loaded by next/script; re-run when the Admin panel mounts.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [choice]);

  async function signIn(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault(); setBusy(true); setNotice("");
    try {
      await authApi.passwordLogin(username.trim(), password);
      setPassword("");
      setUsername("");
      window.location.assign("/patients");
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "Username or password is incorrect.");
    } finally { setBusy(false); }
  }

  return (
    <main className="auth-page role-auth-page">
      {googleClientId && <Script src="https://accounts.google.com/gsi/client" strategy="afterInteractive" onLoad={() => void initializeGoogleSignIn()} onError={() => setNotice("Google sign-in could not load.")} />}
      <div className="auth-grain" aria-hidden="true" />
      <header className="auth-header">
        <Link className="brand auth-brand" href="/" aria-label="Discharge Summary home">
          <span className="brand-mark"><span/><span/><span/><span/></span>
          <span className="brand-name">discharge<span>summary</span></span>
        </Link>
        <span className="auth-header-note">A calmer way to close the care journey</span>
      </header>
      <section className="role-auth-card">
        <p className="eyebrow">CLINICAL DOCUMENTATION, REIMAGINED</p>
        <h1>{choice === "choose" ? <>One workspace.<br/><em>Two ways in.</em></> : choice === "admin" ? <>Welcome, <em>Admin.</em></> : <>Welcome <em>back.</em></>}</h1>
        <p className="role-auth-copy">{choice === "choose" ? "Choose how you would like to access Discharge Summary." : choice === "admin" ? "Sign in with the authorised platform-owner Google account." : "Sign in with your individual account to access your hospital workspace."}</p>
        {choice === "choose" ? (
          <div className="role-choice-grid">
            <button className="role-choice-pill role-choice-primary" onClick={() => { setChoice("admin"); setNotice(""); }}><span className="role-choice-icon"><Icon name="hospital" size={22}/></span><strong>Admin</strong><small>Create hospital workspaces</small><span className="role-choice-arrow"><Icon name="arrow-up-right" size={19}/></span></button>
            <button className="role-choice-pill" onClick={() => { setChoice("user"); setNotice(""); }}><span className="role-choice-icon"><Icon name="user-round" size={22}/></span><strong>User</strong><small>Manage your patients</small><span className="role-choice-arrow"><Icon name="arrow-up-right" size={19}/></span></button>
          </div>
        ) : choice === "admin" ? (
          <div className="role-auth-panel">
            <div ref={googleButtonRef} className="auth-google auth-google-button" aria-label="Continue with Google">{!googleClientId && <span>Continue with Google</span>}</div>
            <small>Only blackmintlabs@gmail.com is authorised to open platform administration.</small>
          </div>
        ) : (
          <form className="auth-form role-user-form" onSubmit={signIn}>
            <label className="auth-field">Username<input required autoComplete="username" value={username} onChange={e=>setUsername(e.target.value)} placeholder="Your username"/></label>
            <label className="auth-field">Password<input required type="password" autoComplete="current-password" minLength={8} value={password} onChange={e=>setPassword(e.target.value)} placeholder="Your password" autoCapitalize="none" spellCheck={false}/></label>
            <button className="auth-submit" type="submit" disabled={busy}>{busy ? "Signing in…" : "Sign in"} <Icon name="arrow-up-right" size={17}/></button><div className="auth-form-meta"><Link href="/forgot-password">Forgot password?</Link></div>
          </form>
        )}
        <AuthNotice message={notice}/>
        {choice !== "choose" && <button className="role-back" onClick={() => { setChoice("choose"); setNotice(""); }}><Icon name="chevron-left" size={16}/> Back to Admin / User</button>}
        <div className="role-auth-foot"><span>Private by design</span><span>Clinical decisions stay with clinicians.</span></div>
      </section>
      <footer className="auth-footer"><span>© 2026 Discharge Summary</span><a href="mailto:blackmintlabs@gmail.com">Need help? Contact support ↗</a></footer>
    </main>
  );
}
