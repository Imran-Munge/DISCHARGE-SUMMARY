"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { Icon } from "./Icon";
import { authApi } from "./auth-api";
import { BrandLogo } from "./BrandLogo";
import { SignOutButton } from "./SignOutButton";

export function WorkspaceHeader({ active }: { active: "dashboard" | "patients" | "batches" | "create" | "drafts" | "completed" | "settings" }) {
  const [workspaceName, setWorkspaceName] = useState("Loading workspace…");

  useEffect(() => {
    let active = true;
    authApi.me().then((user) => {
      if (active) setWorkspaceName(user.memberships[0]?.tenant_name || "Hospital workspace");
    }).catch(() => {
      if (active) setWorkspaceName("Workspace unavailable");
    });
    return () => { active = false; };
  }, []);

  return (
    <header className="workspace-header workspace-sidebar">
      <Link className="brand workspace-brand" href="/patients" aria-label="Discharge Summary workspace">
        <BrandLogo className="workspace-brand-logo" tagline="CLINICAL WORKSPACE" />
      </Link>
      <nav className="workspace-nav" aria-label="Workspace navigation">
        <Link href="/dashboard" className={active === "dashboard" ? "workspace-nav-link active" : "workspace-nav-link"} aria-current={active === "dashboard" ? "page" : undefined}>
          <Icon name="activity" size={17}/> <span>Dashboard</span>
        </Link>
        <Link href="/patients" className={active === "patients" ? "workspace-nav-link active" : "workspace-nav-link"} aria-current={active === "patients" ? "page" : undefined}>
          <Icon name="users" size={17}/> <span>Patients</span>
        </Link>
        <Link href="/batches/progress" className={active === "batches" ? "workspace-nav-link active" : "workspace-nav-link"} aria-current={active === "batches" ? "page" : undefined}>
          <Icon name="activity" size={17}/> <span>Batches</span>
        </Link>
        <Link href="/create-summary" className={active === "create" ? "workspace-nav-link active" : "workspace-nav-link"} aria-current={active === "create" ? "page" : undefined}>
          <Icon name="file-plus" size={17}/> <span>Create summary</span>
        </Link>
        <Link href="/drafts" className={active === "drafts" ? "workspace-nav-link active" : "workspace-nav-link"} aria-current={active === "drafts" ? "page" : undefined}>
          <Icon name="file-text" size={17}/> <span>Drafts</span>
        </Link>
        <Link href="/completed-summaries" className={active === "completed" ? "workspace-nav-link active" : "workspace-nav-link"} aria-current={active === "completed" ? "page" : undefined}>
          <Icon name="check" size={17}/> <span>Completed Summaries</span>
          <span className="workspace-nav-new">New</span>
        </Link>
        <Link href="/settings" className={active === "settings" ? "workspace-nav-link active" : "workspace-nav-link"} aria-current={active === "settings" ? "page" : undefined}>
          <Icon name="settings" size={17}/> <span>Settings</span>
        </Link>
      </nav>
      <div className="workspace-sidebar-bottom">
        <div className="workspace-tenant" title={workspaceName}>
          <span>Workspace</span>
          <strong>{workspaceName}</strong>
        </div>
        <SignOutButton className="workspace-signout" />
      </div>
    </header>
  );
}
