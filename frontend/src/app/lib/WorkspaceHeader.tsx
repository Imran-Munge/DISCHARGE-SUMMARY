"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { Icon } from "./Icon";

const API = (process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000").replace(/\/$/, "");

export function WorkspaceHeader({ active }: { active: "dashboard" | "patients" | "create" | "drafts" | "settings" }) {
  const [signingOut, setSigningOut] = useState(false);
  const [showSignoutDialog, setShowSignoutDialog] = useState(false);
  const signoutRef = useRef<HTMLButtonElement>(null);

  async function signOut() {
    if (signingOut) return;
    setSigningOut(true);
    try {
      await fetch(API + "/v1/auth/logout", { method: "POST", credentials: "include", cache: "no-store" });
    } catch {
      // Continue to the sign-in screen even if the network is unavailable.
    } finally {
      setSigningOut(false);
      window.location.assign("/login");
    }
  }

  function openSignoutDialog() {
    setShowSignoutDialog(true);
  }

  function closeSignoutDialog() {
    setShowSignoutDialog(false);
    setTimeout(() => signoutRef.current?.focus(), 0);
  }

  async function confirmSignout() {
    closeSignoutDialog();
    await signOut();
  }

  useEffect(() => {
    if (!showSignoutDialog) return;
    function onKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") closeSignoutDialog();
    }
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [showSignoutDialog]);

  return (
    <header className="workspace-header workspace-sidebar">
      <Link className="brand workspace-brand" href="/patients" aria-label="Discharge Summary workspace">
        <span className="workspace-brand-mark"><Icon name="activity" size={19}/></span>
        <span className="workspace-brand-copy"><span className="workspace-brand-name">DischargeSummary AI</span><small>CLINICAL WORKSPACE</small></span>
      </Link>
      <nav className="workspace-nav" aria-label="Workspace navigation">
        <Link href="/dashboard" className={active === "dashboard" ? "workspace-nav-link active" : "workspace-nav-link"} aria-current={active === "dashboard" ? "page" : undefined}>
          <Icon name="activity" size={17}/> <span>Dashboard</span>
        </Link>
        <Link href="/patients" className={active === "patients" ? "workspace-nav-link active" : "workspace-nav-link"} aria-current={active === "patients" ? "page" : undefined}>
          <Icon name="users" size={17}/> <span>Patients</span>
        </Link>
        <Link href="/create-summary" className={active === "create" ? "workspace-nav-link active" : "workspace-nav-link"} aria-current={active === "create" ? "page" : undefined}>
          <Icon name="file-plus" size={17}/> <span>Create summary</span>
        </Link>
        <Link href="/drafts" className={active === "drafts" ? "workspace-nav-link active" : "workspace-nav-link"} aria-current={active === "drafts" ? "page" : undefined}>
          <Icon name="file-text" size={17}/> <span>Drafts</span>
        </Link>
        <Link href="/settings" className={active === "settings" ? "workspace-nav-link active" : "workspace-nav-link"} aria-current={active === "settings" ? "page" : undefined}>
          <Icon name="settings" size={17}/> <span>Settings</span>
        </Link>
      </nav>
      <button ref={signoutRef} className="workspace-signout" type="button" onClick={openSignoutDialog} disabled={signingOut || showSignoutDialog}>
        <Icon name="log-out" size={16}/><span>{signingOut ? "Signing out…" : "Sign out"}</span>
      </button>

      {showSignoutDialog && (
        <div className="confirm-backdrop" onClick={closeSignoutDialog}>
          <section className="confirm-dialog" role="dialog" aria-modal="true" aria-labelledby="confirm-signout-title" aria-describedby="confirm-signout-desc" onClick={(e) => e.stopPropagation()}>
            <div className="confirm-icon danger"><Icon name="shield-alert" size={22} /></div>
            <button type="button" className="confirm-close" onClick={closeSignoutDialog} disabled={signingOut} aria-label="Close confirmation">
              <Icon name="x" size={18} />
            </button>
            <p className="eyebrow">SIGN OUT</p>
            <h2 id="confirm-signout-title">Are you sure you want to sign out?</h2>
            <p id="confirm-signout-desc">You will need to sign in again to access your hospital workspace.</p>
            <p className="confirm-warning">
              <Icon name="info" size={16} /> Your session will be cleared. Any unsaved draft changes may be lost.
            </p>
            <div className="confirm-actions">
              <button type="button" className="secondary-button" onClick={closeSignoutDialog} disabled={signingOut}>Cancel</button>
              <button type="button" className="confirm-danger" onClick={confirmSignout} disabled={signingOut}>
                {signingOut ? "Signing out…" : <><Icon name="log-out" size={16} /> Sign out</>}
              </button>
            </div>
          </section>
        </div>
      )}
    </header>
  );
}
