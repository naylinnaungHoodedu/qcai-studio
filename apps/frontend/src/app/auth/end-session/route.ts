import { NextRequest, NextResponse } from "next/server";

import { AUTH_CSRF_COOKIE_NAME, AUTH_CSRF_HEADER, clearAccountCookies } from "@/lib/auth";
import { SITE_URL } from "@/lib/site";

function isOwnOrigin(request: NextRequest): boolean {
  const origin = request.headers.get("origin");
  // The address that the browser has asked for, as the server in front names it, or the site's fixed one. The address that
  // this server has inside its network is nobody's page.
  const scheme = request.headers.get("x-forwarded-proto")?.split(",")[0] ?? request.nextUrl.protocol.slice(0, -1);
  return origin === SITE_URL || origin === `${scheme}://${request.headers.get("host")}`;
}

// A page has found that its account is over on the API (lib/session-change.ts), and asks for the end of its cookies. Another
// tab can have signed in meanwhile, so only the session whose readable cookie the page names is ended.
export function POST(request: NextRequest) {
  const account = request.cookies.get(AUTH_CSRF_COOKIE_NAME)?.value;
  const allowed = account && request.headers.get(AUTH_CSRF_HEADER) === account && isOwnOrigin(request);
  const response = new NextResponse(null, { status: allowed ? 204 : 403, headers: { "Cache-Control": "no-store" } });
  if (allowed) {
    clearAccountCookies(request, response);
  }
  return response;
}
