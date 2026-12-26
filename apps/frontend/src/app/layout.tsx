import type { Metadata, Viewport } from "next";
import { ReactNode } from "react";
import { headers } from "next/headers";
import { Space_Grotesk } from "next/font/google";

import { AppShell } from "@/components/app-shell";
import { Providers } from "@/components/providers";
import { WebVitalsReporter } from "@/components/web-vitals-reporter";
import { PageAnswerHold } from "@/lib/page-answer";
import { SITE_URL } from "@/lib/site";

import "./globals.css";

const spaceGrotesk = Space_Grotesk({
  subsets: ["latin"],
  display: "swap",
  variable: "--font-ui",
});

export const metadata: Metadata = {
  metadataBase: new URL(SITE_URL),
  title: {
    default: "QC+AI Studio",
    template: "%s | QC+AI Studio",
  },
  description:
    "Interactive learning environment for quantum computing and artificial intelligence under hardware constraints.",
  openGraph: {
    title: "QC+AI Studio",
    description:
      "Interactive learning environment for quantum computing and artificial intelligence under hardware constraints.",
    url: SITE_URL,
    siteName: "QC+AI Studio",
    type: "website",
    images: [
      {
        url: "/opengraph-image",
        width: 1200,
        height: 630,
        alt: "QC+AI Studio social preview",
      },
    ],
  },
  twitter: {
    card: "summary_large_image",
    title: "QC+AI Studio",
    description:
      "Interactive learning environment for quantum computing and artificial intelligence under hardware constraints.",
    images: ["/twitter-image"],
  },
};

// Phase 11 slice 11-C (plan C8, SC-11C-13): the page may be zoomed (no maximum scale), and the on-screen keyboard
// resizes the layout, so the tutor's message field stays above it on phones.
export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  interactiveWidget: "resizes-content",
};

export default async function RootLayout({ children }: Readonly<{ children: ReactNode }>) {
  const nonce = (await headers()).get("x-nonce") ?? undefined;
  return (
    <html lang="en" suppressHydrationWarning>
      <head>
        {/* Apply the saved theme before paint so there is no light/dark flash.
            Nonce'd so it satisfies the strict CSP. Defaults to dark. */}
        <script
          nonce={nonce}
          dangerouslySetInnerHTML={{
            __html:
              "(function(){try{var t=localStorage.getItem('qcai-theme');if(t!=='light'&&t!=='dark'){t='dark';}document.documentElement.dataset.theme=t;}catch(e){document.documentElement.dataset.theme='dark';}})();",
          }}
        />
        <link href="https://api.qantumlearn.academy" rel="preconnect" crossOrigin="" />
        <link href="https://api.qantumlearn.academy" rel="dns-prefetch" />
      </head>
      <body className={spaceGrotesk.variable} nonce={nonce}>
        <Providers>
          <WebVitalsReporter />
          <AppShell>{children}</AppShell>
          <PageAnswerHold />
        </Providers>
      </body>
    </html>
  );
}
