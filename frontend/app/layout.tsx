import type { Metadata } from "next";
import { Fraunces, Mukta } from "next/font/google";

import { LanguageProvider } from "@/components/LanguageProvider";
import { SampleDataBanner } from "@/components/SampleDataBanner";
import { SiteNav } from "@/components/SiteNav";

import "./globals.css";

const fraunces = Fraunces({
  subsets: ["latin"],
  variable: "--font-fraunces",
  display: "swap",
});

const mukta = Mukta({
  subsets: ["latin", "devanagari"],
  weight: ["400", "500", "600", "700"],
  variable: "--font-mukta",
  display: "swap",
});

export const metadata: Metadata = {
  title: "MandiMitra",
  description:
    "Mandi price advisor for Indian farmers — sell today or wait, with clear numbers.",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en" className={`${fraunces.variable} ${mukta.variable}`}>
      <body className="min-h-screen bg-cream font-body text-ink antialiased">
        <LanguageProvider>
          <div className="flex min-h-screen flex-col">
            <SiteNav />
            <SampleDataBanner />
            <main className="mx-auto w-full max-w-5xl flex-1 px-4 py-6 sm:px-6 sm:py-8">
              {children}
            </main>
          </div>
        </LanguageProvider>
      </body>
    </html>
  );
}
