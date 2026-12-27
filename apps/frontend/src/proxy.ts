import { NextRequest, NextResponse } from "next/server";

import { AUTH_CSRF_COOKIE_NAME, AUTH_TOKEN_COOKIE_NAME, clearAccountCookies, LOCAL_AUTH_SESSION_COOKIE_NAME } from "@/lib/auth";
import {
  applyGuestSessionToHeaders,
  resolveGuestSessionWithLegacyUpgrade,
  setGuestSessionCookies,
} from "@/lib/guest-session";

const IS_PRODUCTION = process.env.NODE_ENV === "production";
const GUEST_BOOTSTRAP_PREFIXES = ["/account", "/arena", "/builder", "/dashboard", "/projects", "/lessons"];
const DEFAULT_PRODUCTION_API_ORIGIN = "https://api.qantumlearn.academy";
const UPSTREAM_API_BASE_URL =
  process.env.API_BASE_URL ||
  process.env.NEXT_PUBLIC_API_BASE_URL ||
  (IS_PRODUCTION ? DEFAULT_PRODUCTION_API_ORIGIN : "http://127.0.0.1:8000");

function createNonce(): string {
  const bytes = new Uint8Array(16);
  crypto.getRandomValues(bytes);
  return btoa(String.fromCharCode(...bytes));
}

function buildConnectSources(): string {
  const connectSources = new Set(["'self'"]);
  if (!IS_PRODUCTION) {
    connectSources.add("http://127.0.0.1:*");
    connectSources.add("http://localhost:*");
  }

  const candidateOrigins = [process.env.API_BASE_URL, process.env.NEXT_PUBLIC_API_BASE_URL];
  if (IS_PRODUCTION && !candidateOrigins.some(Boolean)) {
    candidateOrigins.push(DEFAULT_PRODUCTION_API_ORIGIN);
  }

  for (const candidate of candidateOrigins) {
    if (!candidate) {
      continue;
    }
    try {
      const parsed = new URL(candidate);
      if (
        IS_PRODUCTION &&
        ["0.0.0.0", "127.0.0.1", "localhost"].includes(parsed.hostname)
      ) {
        continue;
      }
      connectSources.add(parsed.origin);
      connectSources.add(`${parsed.protocol === "https:" ? "wss:" : "ws:"}//${parsed.host}`);
    } catch {
      // Ignore invalid deployment-time URLs and keep the safer defaults.
    }
  }

  return Array.from(connectSources).join(" ");
}

function buildContentSecurityPolicy(request: NextRequest, nonce: string): string {
  const scriptSources = ["'self'", `'nonce-${nonce}'`, "'strict-dynamic'"];
  if (!IS_PRODUCTION) {
    scriptSources.push("'unsafe-eval'");
  }

  return [
    "default-src 'self'",
    "base-uri 'self'",
    "frame-ancestors 'none'",
    "form-action 'self'",
    "object-src 'none'",
    "img-src 'self' data: blob:",
    "media-src 'self' blob:",
    "style-src 'self'",
    "style-src-elem 'self'",
    "style-src-attr 'unsafe-inline'",
    "font-src 'self'",
    `script-src ${scriptSources.join(" ")}`,
    `connect-src ${buildConnectSources()}`,
  ].join("; ");
}

// Every page that is opened gives the guest's cookie, so its first requests cannot each bring another guest. A browser asks
// for a page with this type, and for everything else without it. A link to the API is no page.
function pageRequiresGuestBootstrap(request: NextRequest): boolean {
  const { pathname } = request.nextUrl;
  return (
    ((request.headers.get("accept") ?? "").includes("text/html") && !pathname.startsWith("/api/")) ||
    GUEST_BOOTSTRAP_PREFIXES.some((prefix) => pathname === prefix || pathname.startsWith(`${prefix}/`))
  );
}

// Each sign-in sets one credential and one readable cookie. With more credentials than readable cookies the API refuses writes,
// or one readable cookie stands for two learners, so all of them end. The routes under /auth/ set their own cookies.
function hasUnmatchedCredential(request: NextRequest): boolean {
  const has = (name: string) => Number(Boolean(request.cookies.get(name)?.value));
  return (
    has(LOCAL_AUTH_SESSION_COOKIE_NAME) + has(AUTH_TOKEN_COOKIE_NAME) > has(AUTH_CSRF_COOKIE_NAME) &&
    !request.nextUrl.pathname.startsWith("/auth/")
  );
}

export async function proxy(request: NextRequest) {
  const nonce = createNonce();
  const requestHeaders = new Headers(request.headers);
  requestHeaders.set("x-nonce", nonce);
  requestHeaders.set("Content-Security-Policy", buildContentSecurityPolicy(request, nonce));

  const session = pageRequiresGuestBootstrap(request)
    ? await resolveGuestSessionWithLegacyUpgrade(request, UPSTREAM_API_BASE_URL)
    : null;
  if (session) {
    applyGuestSessionToHeaders(request, requestHeaders, session);
  }

  const response = NextResponse.next({
    request: {
      headers: requestHeaders,
    },
  });
  response.headers.set("Content-Security-Policy", buildContentSecurityPolicy(request, nonce));
  response.headers.set("Cross-Origin-Opener-Policy", "same-origin");
  response.headers.set("Cross-Origin-Resource-Policy", "same-site");
  response.headers.set("x-nonce", nonce);

  if (session) {
    setGuestSessionCookies(response, request, session);
    if (hasUnmatchedCredential(request)) {
      clearAccountCookies(request, response);
    }
  }
  return response;
}

export const config = {
  matcher: [
    "/((?!_next/static|_next/image|favicon.ico|robots.txt|sitemap.xml|.*\\.(?:css|gif|ico|jpeg|jpg|js|map|mp4|pdf|png|svg|txt|webp|xml)$).*)",
  ],
};
