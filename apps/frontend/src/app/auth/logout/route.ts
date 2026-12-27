import { NextRequest, NextResponse } from "next/server";

import { buildAuth0LogoutUrl, clearAccountCookies, isAuth0Configured, resolveAppOrigin } from "@/lib/auth";

export async function GET(request: NextRequest) {
  const appOrigin = resolveAppOrigin(request);
  const target = isAuth0Configured()
    ? buildAuth0LogoutUrl(appOrigin)
    : `${appOrigin}/account?auth=signed-out`;
  const response = NextResponse.redirect(target);
  clearAccountCookies(request, response);
  return response;
}
