"use client";

import Link from "next/link";
import { useState } from "react";
import { Icon } from "../Icon";

export interface LegalSection {
  id: string;
  title: string;
}

export interface LegalPageProps {
  title: string;
  subtitle: string;
  lastUpdated: string;
  sections: LegalSection[];
  children: React.ReactNode;
  toc?: boolean;
}

export function LegalPageLayout({ title, subtitle, lastUpdated, sections, children, toc = true }: LegalPageProps) {
  const [tocOpen, setTocOpen] = useState(false);

  return (
    <main className="legal-page">
      <header className="legal-header">
        <Link href="/" className="legal-back">
          <Icon name="chevron-left" size={16} /> Back to home
        </Link>
        <div className="legal-header-content">
          <h1>{title}</h1>
          <p className="legal-subtitle">{subtitle}</p>
          <p className="legal-updated">Last updated: {lastUpdated}</p>
        </div>
      </header>

      <div className="legal-body">
        {toc && sections.length > 0 && (
          <nav className="legal-toc">
            <button
              type="button"
              className="legal-toc-toggle"
              onClick={() => setTocOpen((open) => !open)}
              aria-expanded={tocOpen}
            >
              <Icon name="menu" size={16} /> Contents
            </button>
            {tocOpen && (
              <ul className="legal-toc-list">
                {sections.map((section) => (
                  <li key={section.id}>
                    <a href={`#${section.id}`} className="legal-toc-link">
                      {section.title}
                    </a>
                  </li>
                ))}
              </ul>
            )}
          </nav>
        )}
        <div className="legal-content">{children}</div>
      </div>

      <footer className="legal-footer">
        <p className="legal-footer-disclaimer">
          This document is provided for informational purposes and does not constitute legal advice.
        </p>
        <div className="legal-footer-links">
          <Link href="/privacy-policy">Privacy Policy</Link>
          <Link href="/terms">Terms &amp; Conditions</Link>
        </div>
      </footer>
    </main>
  );
}
