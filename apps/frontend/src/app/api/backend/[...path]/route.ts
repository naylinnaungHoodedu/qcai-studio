import { NextRequest, NextResponse } from "next/server";
import { stringifyCookie } from "next/dist/server/web/spec-extension/cookies";

import {
  AUTH_TOKEN_COOKIE_NAME,
  LOCAL_AUTH_SESSION_COOKIE_NAME,
  clearAccountCookies,
  getAuthorizationHeaderFromRequest,
} from "@/lib/auth";
import { claudeTutorReportedGrounded } from "@/lib/claude-tutor-status";
import {
  CLIENT_ADDRESS_HEADER_NAME,
  applyGuestSessionToHeaders,
  clientAddressHeaderValue,
  resolveGuestSession,
  resolveGuestSessionWithLegacyUpgrade,
  routeRequiresGuestSession,
  setGuestSessionCookies,
} from "@/lib/guest-session";

const DEFAULT_PRODUCTION_API_BASE_URL = "https://api.qantumlearn.academy";
const LOCAL_DEV_API_BASE_URL = "http://127.0.0.1:8000";
const API_BASE_URL =
  process.env.API_BASE_URL ||
  process.env.NEXT_PUBLIC_API_BASE_URL ||
  (process.env.NODE_ENV === "production" ? DEFAULT_PRODUCTION_API_BASE_URL : LOCAL_DEV_API_BASE_URL);
const DEMO_USER_ID = "demo-learner";
const DEMO_ROLE = "learner";
const ENABLE_DEMO_AUTH =
  process.env.ENABLE_DEMO_AUTH != null
    ? process.env.ENABLE_DEMO_AUTH === "true"
    : process.env.NEXT_PUBLIC_ENABLE_DEMO_AUTH != null
      ? process.env.NEXT_PUBLIC_ENABLE_DEMO_AUTH === "true"
      : process.env.NODE_ENV !== "production";
const DEFAULT_UPSTREAM_TIMEOUT_MS = 8000;
const SOURCE_ASSET_UPSTREAM_TIMEOUT_MS = 45000;
const PUBLIC_WEB_VITALS_UPSTREAM_TIMEOUT_MS = 15000;
// A tutor turn may wait for Claude (P2-12-D-18) only while the API reports the grounded Claude tutor on its /health
// ("claude_tutor": "grounded"): the API then bounds that call at 40 s (a hard deadline on a worker thread, no SDK retry),
// so the proxy waits a little longer for a tutor turn. Otherwise (the mode off, the field absent, or /health not
// answering) a tutor turn has the default 8 s, exactly as before P2-12-D-18. The report is read at most once a minute,
// with a 2 s bound; a failed read keeps the last report. Still one attempt: a turn is never re-posted.
const TUTOR_TURN_UPSTREAM_TIMEOUT_MS = 45000;
const TUTOR_TURN_PATHS = new Set(["/assistant/chat", "/tutor/turns"]);
const RETRYABLE_UPSTREAM_STATUSES = new Set([500, 502, 503, 504]);
const RETRYABLE_UPSTREAM_DELAY_MS = 150;
const NO_STORE_HEADERS = {
  "Cache-Control": "no-store",
};

function buildTargetUrl(pathParts: string[], request: NextRequest): string {
  const base = API_BASE_URL.replace(/\/$/, "");
  const path = pathParts.join("/");
  const url = new URL(`${base}/${path}`);
  url.search = request.nextUrl.search;
  return url.toString();
}

async function resolveUpstreamTimeoutMs(path: string): Promise<number> {
  if (path.startsWith("/source-assets/")) {
    return SOURCE_ASSET_UPSTREAM_TIMEOUT_MS;
  }
  if (path === "/analytics/public-web-vitals") {
    return PUBLIC_WEB_VITALS_UPSTREAM_TIMEOUT_MS;
  }
  if (TUTOR_TURN_PATHS.has(path) && (await claudeTutorReportedGrounded(API_BASE_URL))) {
    return TUTOR_TURN_UPSTREAM_TIMEOUT_MS;
  }
  return DEFAULT_UPSTREAM_TIMEOUT_MS;
}

function resolveMaxUpstreamAttempts(path: string, method: string): number {
  if (path.startsWith("/source-assets/") && ["GET", "HEAD"].includes(method)) {
    return 2;
  }
  if (path === "/analytics/public-web-vitals" && method === "POST") {
    return 2;
  }
  return 1;
}

function applyGuestSessionCookiesToResponse(
  response: Response,
  request: NextRequest,
  session: ReturnType<typeof resolveGuestSession> | null,
): Response {
  const cookieResponse = new NextResponse(null);
  if (session) {
    setGuestSessionCookies(cookieResponse, request, session);
  }
  // A local sign-in or sign-out ends an external session that another tab has begun meanwhile, as /auth/callback ends a local
  // one. So one readable cookie never stands for two sessions.
  if (response.headers.getSetCookie().some((cookie) => cookie.startsWith(`${LOCAL_AUTH_SESSION_COOKIE_NAME}=`))) {
    clearAccountCookies(request, cookieResponse, [AUTH_TOKEN_COOKIE_NAME]);
  }
  for (const cookie of cookieResponse.cookies.getAll()) {
    response.headers.append("set-cookie", stringifyCookie(cookie));
  }
  return response;
}

function buildUpstreamErrorResponse(
  request: NextRequest,
  method: string,
  error: unknown,
  session: ReturnType<typeof resolveGuestSession> | null,
): Response {
  const isTimeout = error instanceof Error && error.name === "AbortError";
  const status = isTimeout ? 504 : 502;
  const detail = isTimeout
    ? "The frontend proxy timed out while waiting for the API upstream."
    : "The frontend proxy could not reach the API upstream.";
  const response =
    method === "HEAD"
      ? new NextResponse(null, {
          status,
          headers: NO_STORE_HEADERS,
        })
      : NextResponse.json(
          {
            error: isTimeout ? "upstream_timeout" : "upstream_unavailable",
            detail,
          },
          {
            status,
            headers: NO_STORE_HEADERS,
          },
        );
  return applyGuestSessionCookiesToResponse(response, request, session);
}

async function proxyRequest(
  request: NextRequest,
  paramsPromise: Promise<{ path: string[] }>,
): Promise<Response> {
  const { path } = await paramsPromise;
  const normalizedPath = `/${path.join("/")}`;
  const headers = new Headers(request.headers);
  headers.delete("host");
  headers.delete("expect");
  // Only this server vouches for the client's address (task 1.6); a browser's own copy is never passed on.
  headers.delete(CLIENT_ADDRESS_HEADER_NAME);
  const clientAddress = clientAddressHeaderValue(request);
  if (clientAddress) {
    headers.set(CLIENT_ADDRESS_HEADER_NAME, clientAddress);
  }
  const cookieAuthorization = getAuthorizationHeaderFromRequest(request);
  if (cookieAuthorization && !headers.has("authorization")) {
    headers.set("authorization", cookieAuthorization);
  }
  const method = request.method.toUpperCase();
  const hasAuthorization = headers.has("authorization");
  const session =
    !ENABLE_DEMO_AUTH && !hasAuthorization && routeRequiresGuestSession(normalizedPath)
      ? await resolveGuestSessionWithLegacyUpgrade(request, API_BASE_URL)
      : null;

  if (session) {
    applyGuestSessionToHeaders(request, headers, session, {
      ensureCsrfHeader: !["GET", "HEAD", "OPTIONS"].includes(method),
    });
  }

  if (!ENABLE_DEMO_AUTH) {
    headers.delete("x-demo-user");
    headers.delete("x-demo-role");
  } else if (hasAuthorization) {
    headers.delete("x-demo-user");
    headers.delete("x-demo-role");
  } else {
    if (!headers.has("x-demo-user")) {
      headers.set("x-demo-user", DEMO_USER_ID);
    }
    if (!headers.has("x-demo-role")) {
      headers.set("x-demo-role", DEMO_ROLE);
    }
  }

  const body =
    method === "GET" || method === "HEAD" ? undefined : await request.text();
  if (!body) {
    headers.delete("content-length");
  }

  const targetUrl = buildTargetUrl(path, request);
  const upstreamTimeoutMs = await resolveUpstreamTimeoutMs(normalizedPath);
  const maxAttempts = resolveMaxUpstreamAttempts(normalizedPath, method);
  let lastError: unknown;
  let upstream: Response | null = null;

  for (let attempt = 1; attempt <= maxAttempts; attempt += 1) {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), upstreamTimeoutMs);
    try {
      upstream = await fetch(targetUrl, {
        method,
        headers,
        body,
        cache: "no-store",
        signal: controller.signal,
      });
      if (attempt < maxAttempts && RETRYABLE_UPSTREAM_STATUSES.has(upstream.status)) {
        await new Promise((resolve) => setTimeout(resolve, RETRYABLE_UPSTREAM_DELAY_MS));
        continue;
      }
      break;
    } catch (error) {
      lastError = error;
      if (attempt === maxAttempts) {
        return buildUpstreamErrorResponse(request, method, error, session);
      }
      await new Promise((resolve) => setTimeout(resolve, RETRYABLE_UPSTREAM_DELAY_MS));
    } finally {
      clearTimeout(timeout);
    }
  }

  if (!upstream) {
    return buildUpstreamErrorResponse(request, method, lastError, session);
  }

  const responseHeaders = new Headers(upstream.headers);
  responseHeaders.delete("content-encoding");
  responseHeaders.delete("transfer-encoding");
  // Most answers here are a learner's, and the API says nothing about storing them. The course's files are the same for
  // everybody, and a browser may keep the parts of a video that it has.
  if (!responseHeaders.has("cache-control") && !normalizedPath.startsWith("/source-assets/")) {
    responseHeaders.set("Cache-Control", "private, no-store");
  }

  const response = new Response(upstream.body, {
    status: upstream.status,
    headers: responseHeaders,
  });
  return applyGuestSessionCookiesToResponse(response, request, session);
}

export async function GET(
  request: NextRequest,
  context: { params: Promise<{ path: string[] }> },
) {
  return proxyRequest(request, context.params);
}

export async function HEAD(
  request: NextRequest,
  context: { params: Promise<{ path: string[] }> },
) {
  return proxyRequest(request, context.params);
}

export async function POST(
  request: NextRequest,
  context: { params: Promise<{ path: string[] }> },
) {
  return proxyRequest(request, context.params);
}

export async function PUT(
  request: NextRequest,
  context: { params: Promise<{ path: string[] }> },
) {
  return proxyRequest(request, context.params);
}

export async function PATCH(
  request: NextRequest,
  context: { params: Promise<{ path: string[] }> },
) {
  return proxyRequest(request, context.params);
}

export async function DELETE(
  request: NextRequest,
  context: { params: Promise<{ path: string[] }> },
) {
  return proxyRequest(request, context.params);
}
