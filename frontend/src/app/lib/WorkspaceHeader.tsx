"use client";

import Link from "next/link";
import { useState } from "react";
import { Icon } from "./Icon";

const API = (process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000").replace(/\/$/, "");

export function WorkspaceHeader({ active }: { active: "patients" | "create" | "drafts" }) {
  const [signingOut, setSigningOut] = useState(false);

  async function signOut() {
    if (signingOut) return;
    setSigningOut(true);
    try {
      await fetch(API + "/v1/auth/logout", { method: "POST", credentials: "include", cache: "no-store" });
    } catch {
      // Continue to the sign-in screen even if the network is unavailable.
    } finally {
      window.location.assign("/login");
    }
  }

  return (
    <header className="workspace-header">
      <Link className="brand workspace-brand" href="/patients" aria-label="Discharge Summary workspace">
        <span className="brand-mark"><span/><span/><span/><span/></span>
        <span className="brand-name">discharge<span>summary</span></span>
      </Link>
      <nav className="workspace-nav" aria-label="Workspace navigation">
        <Link href="/patients" className={active === "patients" ? "workspace-nav-link active" : "workspace-nav-link"} aria-current={active === "patients" ? "page" : undefined}>
          <Icon name="users" size={17}/> <span>Patients</span>
        </Link>
        <Link href="/create-summary" className={active === "create" ? "workspace-nav-link active" : "workspace-nav-link"} aria-current={active === "create" ? "page" : undefined}>
          <Icon name="file-plus" size={17}/> <span>Create summary</span>
        </Link>
        <Link href="/drafts" className={active === "drafts" ? "workspace-nav-link active" : "workspace-nav-link"} aria-current={active === "drafts" ? "page" : undefined}>
          <Icon name="file-text" size={17}/> <span>Drafts</span>
        </Link>
      </nav>
      <button className="workspace-signout" type="button" onClick={() => void signOut()} disabled={signingOut}>
        <Icon name="log-out" size={16}/><span>{signingOut ? "Signing out…" : "Sign out"}</span>
      </button>
    </header>
  );
}
