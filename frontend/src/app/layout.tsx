import type { Metadata } from "next";
import { Zilla_Slab, Hanken_Grotesk, IBM_Plex_Mono, Caveat } from "next/font/google";
import "./globals.css";

const zillaSlab = Zilla_Slab({
  variable: "--font-zilla-slab",
  subsets: ["latin"],
  weight: ["400", "500", "600"],
  display: "swap",
});

const hankenGrotesk = Hanken_Grotesk({
  variable: "--font-hanken-grotesk",
  subsets: ["latin"],
  weight: ["100"],
  display: "swap",
});

const ibmPlexMono = IBM_Plex_Mono({
  variable: "--font-ibm-plex-mono",
  subsets: ["latin"],
  weight: ["400", "500"],
  display: "swap",
});

const caveat = Caveat({
  variable: "--font-caveat",
  subsets: ["latin"],
  weight: ["400"],
  display: "swap",
});

export const metadata: Metadata = {
  title: "Discharge Summary | Clinical Documentation Workspace",
  description: "Prepare source-linked hospital discharge summary drafts for clinician review and approval.",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en" className={`${zillaSlab.variable} ${hankenGrotesk.variable} ${ibmPlexMono.variable} ${caveat.variable}`}>
      <body>{children}</body>
    </html>
  );
}
