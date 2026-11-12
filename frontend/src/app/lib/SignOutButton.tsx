"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useRouter } from "next/navigation";
import { Icon } from "./Icon";

const API = (process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000").replace(/\/$/, "");

export function SignOutButton({ className }: { className: string }) {
  const router = useRouter();
  const [signingOut, setSigningOut] = useState(false);
  const [showDialog, setShowDialog] = useState(false);
  const buttonRef = useRef<HTMLButtonElement>(null);

  const closeDialog = useCallback(() => {
    setShowDialog(false);
    setTimeout(() => buttonRef.current?.focus(), 0);
  }, []);

  async function signOut() {
    if (signingOut) return;
    setSigningOut(true);
    setShowDialog(false);
    try {
      await fetch(API + "/v1/auth/logout", { method: "POST", credentials: "include", cache: "no-store" });
    } catch {
      // Continue to the sign-in screen even if the session has already expired.
    } finally {
      router.replace("/login");
    }
  }

  useEffect(() => {
    if (!showDialog) return;
    function onKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") closeDialog();
    }
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [closeDialog, showDialog]);

  return (
    <>
      <button
        ref={buttonRef}
        className={className}
        type="button"
        onClick={() => setShowDialog(true)}
        disabled={signingOut || showDialog}
      >
        <Icon name="log-out" size={16} />
        <span>{signingOut ? "Signing out…" : "Sign out"}</span>
      </button>
      {showDialog && typeof document !== "undefined" && createPortal(
        <div className="confirm-backdrop" onClick={closeDialog}>
          <section
            className="confirm-dialog"
            role="dialog"
            aria-modal="true"
            aria-labelledby="confirm-signout-title"
            aria-describedby="confirm-signout-desc"
            onClick={(event) => event.stopPropagation()}
          >
            <div className="confirm-icon danger"><Icon name="shield-alert" size={22} /></div>
            <button type="button" className="confirm-close" onClick={closeDialog} disabled={signingOut} aria-label="Close confirmation">
              <Icon name="x" size={18} />
            </button>
            <p className="eyebrow">SIGN OUT</p>
            <h2 id="confirm-signout-title">Are you sure you want to sign out?</h2>
            <p id="confirm-signout-desc">You will need to sign in again to access your hospital workspace.</p>
            <p className="confirm-warning">
              <Icon name="info" size={16} /> Your session will be cleared. Any unsaved draft changes may be lost.
            </p>
            <div className="confirm-actions">
              <button type="button" className="secondary-button" onClick={closeDialog} disabled={signingOut}>Cancel</button>
              <button type="button" className="confirm-danger" onClick={() => void signOut()} disabled={signingOut}>
                {signingOut ? "Signing out…" : <><Icon name="log-out" size={16} /> Sign out</>}
              </button>
            </div>
          </section>
        </div>,
        document.body,
      )}
    </>
  );
}
