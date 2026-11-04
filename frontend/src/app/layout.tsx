import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "Discharge Summary | Hospital Workspace",
  description: "A clinician-reviewed discharge summary documentation workspace.",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
