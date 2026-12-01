import type { Metadata } from "next";
import Link from "next/link";
import { APP_ENABLED } from "@/lib/api";
import "./globals.css";

export const metadata: Metadata = {
  title: "VideoFactory — hours of training video from your docs",
  description:
    "Upload manuals, product photos and screenshots. Get modular, captioned 1080p training videos — no editing.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>
        <header className="border-b border-slate-200 bg-white">
          <nav className="mx-auto flex max-w-6xl items-center justify-between px-4 py-3">
            <Link href="/" className="font-semibold tracking-tight">
              VideoFactory
            </Link>
            {APP_ENABLED && (
              <div className="flex gap-4 text-sm text-slate-600">
                <Link href="/projects">Projects</Link>
                <Link href="/connect">API key</Link>
              </div>
            )}
          </nav>
        </header>
        <main className="mx-auto max-w-6xl px-4 py-8">{children}</main>
      </body>
    </html>
  );
}
