"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import Script from "next/script";
import { authApi } from "../lib/auth-api";
import { AuthNotice } from "../lib/AuthNotice";

type Mode = "login" | "signup";
type Method = "email" | "mobile";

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
      renderButton: (
        parent: HTMLElement,
        options: {
          type?: "standard";
          theme?: "outline";
          size?: "large";
          shape?: "rectangular";
          text?: "signin_with" | "continue_with";
          width?: number;
        },
      ) => void;
    };
  };
};

export default function LoginPage() {
  const [mode, setMode] = useState<Mode>("login");
  const [method, setMethod] = useState<Method>("email");
  const [notice, setNotice] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [bootstrapToken, setBootstrapToken] = useState("");
  const [phone, setPhone] = useState("");
  const [otp, setOtp] = useState("");
  const [challengeId, setChallengeId] = useState("");
  const [phoneReset, setPhoneReset] = useState(false);
  const [phoneResetChallengeId, setPhoneResetChallengeId] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const googleClientId = process.env.NEXT_PUBLIC_GOOGLE_CLIENT_ID;
  const googleButtonRef = useRef<HTMLDivElement>(null);
  const bootstrapTokenRef = useRef("");

  useEffect(() => {
    authApi.me().catch(() => undefined);
  }, []);

  async function initializeGoogleSignIn() {
    const google = (window as Window & { google?: GoogleIdentityServices }).google;
    const button = googleButtonRef.current;
    if (!googleClientId || !google?.accounts?.id || !button) {
      return;
    }
    let challenge;
    try {
      challenge = await authApi.googleChallenge();
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "Google sign-in is unavailable.");
      return;
    }
    google.accounts.id.initialize({
      client_id: googleClientId,
      nonce: challenge.nonce,
      auto_select: false,
      context: "signin",
      cancel_on_tap_outside: false,
      callback: async (response: { credential?: string }) => {
        if (!response.credential) {
          setNotice("Google sign-in did not return a credential. Please try again.");
          return;
        }
        try {
          const invitationCode = new URLSearchParams(window.location.search).get("invitation") || undefined;
          await authApi.googleLogin(
            response.credential,
            challenge.challenge_id,
            challenge.state,
            invitationCode,
            bootstrapTokenRef.current || undefined,
          );
          bootstrapTokenRef.current = "";
          setBootstrapToken("");
          setNotice("Signed in successfully. Opening your workspace…");
          window.location.assign("/");
        } catch (error) {
          setNotice(error instanceof Error ? error.message : "Google sign-in failed.");
        }
      },
      error_callback: () => {
        setNotice("Google sign-in was not completed. Please try again.");
      },
    });
    button.replaceChildren();
    google.accounts.id.renderButton(button, {
      type: "standard",
      theme: "outline",
      size: "large",
      shape: "rectangular",
      text: "continue_with",
      width: button.clientWidth || 400,
    });
  }

  async function submitAuth() {
    try {
      if (phoneReset) {
        if (!phoneResetChallengeId) {
          const sent = await authApi.sendOtp(phone, "phone_password_reset");
          if (sent.challenge_id) {
            setPhoneResetChallengeId(sent.challenge_id);
            setNotice("Enter the 6-digit code sent to your phone.");
          } else {
            setNotice("If the account is eligible, an OTP has been sent.");
          }
          return;
        }
        if (password !== confirmPassword) {
          setNotice("Passwords do not match.");
          return;
        }
        await authApi.resetPhonePassword(phoneResetChallengeId, phone, otp, password);
        setNotice("Password reset. Your new session is active.");
        return;
      }
      if (method === "email") {
        if (mode === "signup") {
          setNotice("Account creation requires a hospital invitation. Please sign in after your invitation is provisioned.");
          return;
        }
        await authApi.passwordLogin(email, password);
        setNotice("Signed in successfully. Opening your workspace…");
        window.location.assign("/");
        return;
      }
      if (!challengeId) {
        const sent = await authApi.sendOtp(phone);
        if (!sent.challenge_id) {
          setNotice("If the account is eligible, an OTP has been sent.");
          return;
        }
        setChallengeId(sent.challenge_id);
        setNotice("Enter the 6-digit code sent to your phone.");
        return;
      }
      await authApi.verifyOtp(challengeId, phone, otp);
      setNotice("Signed in successfully. Opening your workspace…");
      window.location.assign("/");
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "Authentication failed.");
    }
  }

  function handleSubmit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void submitAuth();
  }

  return (
    <main className="auth-page">
      {googleClientId && (
        <Script
          src="https://accounts.google.com/gsi/client"
          strategy="afterInteractive"
          onLoad={() => void initializeGoogleSignIn()}
          onError={() => setNotice("Google sign-in could not load. Check your network connection and try again.")}
        />
      )}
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
            <h2>{mode === "login" ? "Sign in to your workspace." : "Join your hospital workspace."}</h2>
            <p>{mode === "login" ? "Pick up where your care team left off." : "Hospital accounts are created by invitation so every user belongs to an authorised hospital."}</p>
          </div>

          <div className="auth-mode-switch" role="tablist" aria-label="Account access">
            <button type="button" role="tab" aria-selected={mode === "login"} className={mode === "login" ? "active" : ""} onClick={() => { setMode("login"); setNotice(""); }}>Sign in</button>
            <button type="button" role="tab" aria-selected={mode === "signup"} className={mode === "signup" ? "active" : ""} onClick={() => { setMode("signup"); setNotice(""); }}>Create account</button>
          </div>

          <div ref={googleButtonRef} className="auth-google auth-google-button" aria-label="Continue with Google">
            {!googleClientId && <span>Continue with Google</span>}
          </div>

          <details className="auth-bootstrap"><summary>First-time platform administrator setup</summary><p>For the designated initial platform owner only. Enter the one-time setup key supplied by your system operator, then continue with Google.</p><label className="auth-field">One-time administrator setup key<input type="password" autoComplete="off" spellCheck={false} value={bootstrapToken} onChange={(event) => { bootstrapTokenRef.current = event.target.value; setBootstrapToken(event.target.value); }} placeholder="Enter your secure setup key"/></label></details>

          {mode === "signup" && <div className="auth-security"><span>⌑</span><p><strong>Hospital invitation required.</strong><br/>Ask your hospital administrator to invite your work email. Open the invitation link, then continue with Google using that same verified email. For first-time platform setup, the designated platform owner uses the one-time administrator setup key on the Sign in tab.</p></div>}

          {mode === "login" && <>
          <div className="auth-divider"><span/> <small>OR CONTINUE WITH</small> <span/></div>

          <div className="auth-method-switch">
            <button type="button" className={method === "email" ? "active" : ""} onClick={() => { setMethod("email"); setNotice(""); }}>Email address</button>
            <button type="button" className={method === "mobile" ? "active" : ""} onClick={() => { setMethod("mobile"); setNotice(""); }}>Mobile number</button>
          </div>

          <form className="auth-form" onSubmit={handleSubmit}>
            {mode === "signup" && <label className="auth-field">Full name<input required autoComplete="name" placeholder="e.g. Dr. Aditi Mehta"/></label>}
            {mode === "signup" && <label className="auth-field">Hospital / organisation<input required autoComplete="organization" placeholder="Enter your hospital name"/></label>}
            {method === "email" ? <label className="auth-field">Work email<input required type="email" autoComplete="email" placeholder="you@hospital.com" value={email} onChange={(event) => setEmail(event.target.value)}/></label> : <label className="auth-field">Mobile number<div className="phone-input"><span>🇮🇳 +91</span><input required type="tel" inputMode="numeric" autoComplete="tel-national" pattern="[0-9]{10}" placeholder="10-digit mobile number" value={phone} onChange={(event) => { setPhone(event.target.value); setChallengeId(""); setPhoneResetChallengeId(""); }}/></div></label>}
            {(method === "mobile" && challengeId) || (phoneReset && phoneResetChallengeId) ? <label className="auth-field">6-digit code<input required type="text" inputMode="numeric" autoComplete="one-time-code" pattern="[0-9]{6}" value={otp} onChange={(event) => setOtp(event.target.value)} placeholder="Enter OTP"/></label> : null}
            {phoneReset && phoneResetChallengeId && <><label className="auth-field">New password<input required type="password" autoComplete="new-password" minLength={8} value={password} onChange={(event) => setPassword(event.target.value)} placeholder="At least 8 characters"/></label><label className="auth-field">Confirm new password<input required type="password" autoComplete="new-password" minLength={8} value={confirmPassword} onChange={(event) => setConfirmPassword(event.target.value)} placeholder="Confirm new password"/></label></>}
            {method === "email" ? <label className="auth-field">Password<input required type="password" autoComplete={mode === "login" ? "current-password" : "new-password"} minLength={8} placeholder="At least 8 characters" value={password} onChange={(event) => setPassword(event.target.value)}/></label> : null}
            {mode === "login" && <div className="auth-form-meta"><label className="auth-remember"><input type="checkbox"/> Remember me</label><button type="button" onClick={async () => {
              if (!email) { setNotice("Enter your registered email address, then select Forgot password."); return; }
              try {
                await authApi.requestPasswordReset(email);
                setNotice("If the account is registered, a password reset link has been sent.");
              } catch (error) {
                setNotice(error instanceof Error ? error.message : "Password reset request failed.");
              }
            }}>Forgot password?</button><button type="button" onClick={() => { setMethod("mobile"); setPhoneReset(true); setPhoneResetChallengeId(""); setNotice(""); }}>Reset by phone</button></div>}
            <button className="auth-submit" type="submit">{phoneReset ? (phoneResetChallengeId ? "Reset password" : "Send phone reset code") : mode === "login" ? "Sign in to workspace" : "Create your account"} <span>↗</span></button>
          </form>
          </>}

          <AuthNotice message={notice} />
          <p className="auth-terms">By continuing, you agree to our <a href="#terms">Terms of Service</a> and <a href="#privacy">Privacy Policy</a>.</p>
          <div className="auth-security"><span>⌑</span><p><strong>Your clinical workspace stays protected.</strong><br/>Patient information should only be accessed through an authorised hospital account.</p></div>
        </section>
      </section>
      <footer className="auth-footer"><span>© 2026 Discharge Summary</span><span>Clinical decisions stay with clinicians.</span><a href="mailto:support@dischargesummary.in">Need help? Contact support ↗</a></footer>
    </main>
  );
}
