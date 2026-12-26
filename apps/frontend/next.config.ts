import type { NextConfig } from "next";

const IS_PRODUCTION = process.env.NODE_ENV === "production";
const PUBLIC_PAGE_CACHE_CONTROL = "public, max-age=0, s-maxage=300, stale-while-revalidate=86400";
// Documents only. A browser obeys stale-while-revalidate for the router's own requests (header "RSC") too, and a page that
// streams answers 200 even when its read fails. A second Retry was then answered with the stored failure, not the API's
// new answer. Those requests keep Next.js's own no-store.
const DOCUMENT_REQUESTS_ONLY = [{ type: "header" as const, key: "rsc" }];

const nextConfig: NextConfig = {
  output: "standalone",
  poweredByHeader: false,
  async headers() {
    const securityHeaders = [
      { key: "X-Content-Type-Options", value: "nosniff" },
      { key: "X-Frame-Options", value: "DENY" },
      { key: "X-XSS-Protection", value: "1; mode=block" },
      { key: "Referrer-Policy", value: "same-origin" },
      { key: "Cross-Origin-Opener-Policy", value: "same-origin" },
      { key: "Cross-Origin-Resource-Policy", value: "same-site" },
      {
        key: "Permissions-Policy",
        value: "accelerometer=(), camera=(), geolocation=(), gyroscope=(), microphone=(), payment=(), usb=()",
      },
    ];
    if (IS_PRODUCTION) {
      securityHeaders.push({
        key: "Strict-Transport-Security",
        value: "max-age=31536000; includeSubDomains; preload",
      });
    }
    const publicCacheHeaders = [{ key: "Cache-Control", value: PUBLIC_PAGE_CACHE_CONTROL }];
    return [
      {
        source: "/:path*",
        headers: securityHeaders,
      },
      {
        source: "/",
        missing: DOCUMENT_REQUESTS_ONLY,
        headers: publicCacheHeaders,
      },
      {
        source: "/about",
        missing: DOCUMENT_REQUESTS_ONLY,
        headers: publicCacheHeaders,
      },
      {
        source: "/attribution",
        missing: DOCUMENT_REQUESTS_ONLY,
        headers: publicCacheHeaders,
      },
      {
        source: "/modules",
        missing: DOCUMENT_REQUESTS_ONLY,
        headers: publicCacheHeaders,
      },
      {
        source: "/modules/:path*",
        missing: DOCUMENT_REQUESTS_ONLY,
        headers: publicCacheHeaders,
      },
      {
        source: "/lessons/:path*",
        missing: DOCUMENT_REQUESTS_ONLY,
        headers: publicCacheHeaders,
      },
      {
        source: "/simulations",
        missing: DOCUMENT_REQUESTS_ONLY,
        headers: publicCacheHeaders,
      },
      {
        source: "/syllabus",
        missing: DOCUMENT_REQUESTS_ONLY,
        headers: publicCacheHeaders,
      },
      {
        source: "/privacy",
        missing: DOCUMENT_REQUESTS_ONLY,
        headers: publicCacheHeaders,
      },
      {
        source: "/terms",
        missing: DOCUMENT_REQUESTS_ONLY,
        headers: publicCacheHeaders,
      },
      {
        source: "/support",
        missing: DOCUMENT_REQUESTS_ONLY,
        headers: publicCacheHeaders,
      },
      {
        source: "/status",
        missing: DOCUMENT_REQUESTS_ONLY,
        headers: publicCacheHeaders,
      },
      {
        source: "/accessibility",
        missing: DOCUMENT_REQUESTS_ONLY,
        headers: publicCacheHeaders,
      },
      {
        source: "/whats-new",
        missing: DOCUMENT_REQUESTS_ONLY,
        headers: publicCacheHeaders,
      },
      {
        source: "/security.txt",
        missing: DOCUMENT_REQUESTS_ONLY,
        headers: publicCacheHeaders,
      },
      {
        source: "/.well-known/security.txt",
        missing: DOCUMENT_REQUESTS_ONLY,
        headers: publicCacheHeaders,
      },
      {
        source: "/robots.txt",
        missing: DOCUMENT_REQUESTS_ONLY,
        headers: publicCacheHeaders,
      },
      {
        source: "/sitemap.xml",
        missing: DOCUMENT_REQUESTS_ONLY,
        headers: publicCacheHeaders,
      },
    ];
  },
};

export default nextConfig;
