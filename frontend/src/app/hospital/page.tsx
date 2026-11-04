"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";

export default function HospitalRoute() {
  const router = useRouter();
  const [state, setState] = useState<"loading" | "authorized" | "unauthorized">("loading");

  useEffect(() => {
    fetch(`${process.env.NEXT_PUBLIC_API_BASE_URL || "http://127.0.0.1:8000"}/v1/auth/me`, { credentials: "include" })
      .then(response => response.ok ? response.json() : Promise.reject(new Error("unauthorized")))
      .then(data => {
        const authorized = Array.isArray(data.memberships) && data.memberships.length > 0;
        setState(authorized ? "authorized" : "unauthorized");
      })
      .catch(() => setState("unauthorized"));
  }, []);

  if (state === "loading") return <main className="management-page"><section className="management-card"><p role="status">Loading workspace…</p></section></main>;
  if (state === "unauthorized") return <main className="management-page"><section className="management-card"><h1>Hospital access required</h1><p>Sign in with an account that belongs to an active hospital workspace.</p><Link className="management-primary" href="/login">Go to sign in</Link></section></main>;
  if (state === "authorized") {
    router.replace("/");
    return <main className="management-page"><section className="management-card"><p role="status">Opening hospital workspace…</p></section></main>;
  }
  return null;
}
