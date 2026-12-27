import assert from "node:assert/strict";
import test from "node:test";

import { NextRequest, NextResponse } from "next/server";

import { GET as backendProxyGet } from "../src/app/api/backend/[...path]/route";
import { POST as backendProxyPost } from "../src/app/api/backend/[...path]/route";
import { GET as frontendHealthRoute } from "../src/app/health/route";
import { GET as frontendReadyRoute } from "../src/app/ready/route";
import { GET as authCallbackRoute } from "../src/app/auth/callback/route";
import { GET as authLoginRoute } from "../src/app/auth/login/route";
import { POST as endSession } from "../src/app/auth/end-session/route";
import { GET as authLogoutRoute } from "../src/app/auth/logout/route";
import { proxy } from "../src/proxy";
import {
  AUTH_CSRF_COOKIE_NAME,
  AUTH_RETURN_TO_COOKIE_NAME,
  AUTH_STATE_COOKIE_NAME,
  AUTH_TOKEN_COOKIE_NAME,
  AUTH_VERIFIER_COOKIE_NAME,
  LOCAL_AUTH_SESSION_COOKIE_NAME,
  resolveAppOrigin,
} from "../src/lib/auth";
import { issueGuestToken, verifyGuestToken } from "../src/lib/guest-session";

const SIGNED_GUEST_TOKEN_PATTERN = /^g1\.guest-[0-9a-f-]+\.\d+\.[0-9a-f]{64}$/;
const LEGACY_GUEST_ID = "guest-123e4567-e89b-12d3-a456-426614174000";

const AUTH_ENV_KEYS = [
  "NEXT_PUBLIC_AUTH0_DOMAIN",
  "NEXT_PUBLIC_AUTH0_CLIENT_ID",
  "NEXT_PUBLIC_AUTH0_AUDIENCE",
  "NEXT_PUBLIC_AUTH0_SCOPE",
] as const;

function setAuthEnv() {
  process.env.NEXT_PUBLIC_AUTH0_DOMAIN = "qcai-demo.us.auth0.com";
  process.env.NEXT_PUBLIC_AUTH0_CLIENT_ID = "client-123";
  process.env.NEXT_PUBLIC_AUTH0_AUDIENCE = "https://api.qantumlearn.academy";
  process.env.NEXT_PUBLIC_AUTH0_SCOPE = "openid profile email";
}

function clearAuthEnv() {
  for (const key of AUTH_ENV_KEYS) {
    delete process.env[key];
  }
}

function cookieHeader(cookies: Record<string, string>): string {
  return Object.entries(cookies)
    .map(([key, value]) => `${key}=${encodeURIComponent(value)}`)
    .join("; ");
}

function getSetCookieHeader(response: Response): string {
  const values = response.headers.getSetCookie?.() ?? [];
  return values.join("\n");
}

test("auth login route redirects to account when Auth0 is unavailable", async () => {
  clearAuthEnv();

  const response = await authLoginRoute(new NextRequest("https://qantumlearn.academy/auth/login"));

  assert.equal(response.status, 307);
  assert.equal(response.headers.get("location"), "https://qantumlearn.academy/account?auth=unavailable");
});

test("auth helpers fall back to the configured site origin when the request host is internal", () => {
  const request = new NextRequest("https://0.0.0.0:3000/auth/login");
  assert.equal(resolveAppOrigin(request), "https://qantumlearn.academy");
});

test("auth login route issues PKCE cookies and redirects to Auth0", async () => {
  setAuthEnv();

  const response = await authLoginRoute(
    new NextRequest("https://qantumlearn.academy/auth/login?returnTo=/dashboard"),
  );

  assert.equal(response.status, 307);
  const location = response.headers.get("location");
  assert.ok(location);
  assert.match(location, /^https:\/\/qcai-demo\.us\.auth0\.com\/authorize\?/);
  assert.equal(response.cookies.get(AUTH_RETURN_TO_COOKIE_NAME)?.value, "/dashboard");
  assert.ok(response.cookies.get(AUTH_STATE_COOKIE_NAME)?.value);
  assert.ok(response.cookies.get(AUTH_VERIFIER_COOKIE_NAME)?.value);
});

test("auth callback route exchanges code and stores the access token", async () => {
  setAuthEnv();
  const originalFetch = global.fetch;
  global.fetch = async (input, init) => {
    assert.match(String(input), /^https:\/\/qcai-demo\.us\.auth0\.com\/oauth\/token$/);
    assert.equal(init?.method, "POST");
    return new Response(JSON.stringify({ access_token: "token-abc", expires_in: 900 }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  };

  try {
    const request = new NextRequest(
      "https://qantumlearn.academy/auth/callback?code=auth-code&state=expected-state",
      {
        headers: {
          cookie: cookieHeader({
            [AUTH_STATE_COOKIE_NAME]: "expected-state",
            [AUTH_VERIFIER_COOKIE_NAME]: "verifier-token",
            [AUTH_RETURN_TO_COOKIE_NAME]: "/dashboard",
          }),
        },
      },
    );

    const response = await authCallbackRoute(request);

    assert.equal(response.status, 307);
    assert.equal(response.headers.get("location"), "https://qantumlearn.academy/dashboard?auth=signed-in");
    assert.equal(response.cookies.get(AUTH_TOKEN_COOKIE_NAME)?.value, "token-abc");
    const setCookie = getSetCookieHeader(response);
    assert.match(setCookie, new RegExp(`${AUTH_STATE_COOKIE_NAME}=;`));
    assert.match(setCookie, new RegExp(`${AUTH_VERIFIER_COOKIE_NAME}=;`));
  } finally {
    global.fetch = originalFetch;
  }
});

test("auth callback route sets a new readable account cookie each time and ends a local session", async (t) => {
  setAuthEnv();
  t.mock.method(globalThis, "fetch", async () => Response.json({ access_token: "token-abc", expires_in: 900 }));
  const cookie = cookieHeader({ [AUTH_STATE_COOKIE_NAME]: "expected-state", [AUTH_VERIFIER_COOKIE_NAME]: "verifier-token" });
  const request = new NextRequest("https://qantumlearn.academy/auth/callback?code=auth-code&state=expected-state", { headers: { cookie } });
  const response = await authCallbackRoute(request);
  // The pages can read this one, it is new each time, and it ends with the token. A local session ends here.
  const readable = response.cookies.get(AUTH_CSRF_COOKIE_NAME);
  assert.match(readable?.value ?? "", /^[0-9a-f-]{36}$/);
  assert.deepEqual([readable?.httpOnly ?? false, readable?.maxAge, readable?.path], [false, 900, "/"]);
  assert.notEqual((await authCallbackRoute(request)).cookies.get(AUTH_CSRF_COOKIE_NAME)?.value, readable?.value);
  assert.match(getSetCookieHeader(response), new RegExp(`${LOCAL_AUTH_SESSION_COOKIE_NAME}=;`));
});

test("auth callback route fails closed when state validation breaks", async () => {
  setAuthEnv();

  const response = await authCallbackRoute(
    new NextRequest("https://qantumlearn.academy/auth/callback?code=auth-code&state=wrong-state", {
      headers: {
        cookie: cookieHeader({
          [AUTH_STATE_COOKIE_NAME]: "expected-state",
          [AUTH_VERIFIER_COOKIE_NAME]: "verifier-token",
          [AUTH_RETURN_TO_COOKIE_NAME]: "/dashboard",
        }),
      },
    }),
  );

  assert.equal(response.status, 307);
  assert.equal(response.headers.get("location"), "https://qantumlearn.academy/account?auth=failed");
});

test("auth logout route clears cookies and redirects to Auth0 logout", async () => {
  setAuthEnv();

  const response = await authLogoutRoute(new NextRequest("https://qantumlearn.academy/auth/logout"));

  assert.equal(response.status, 307);
  assert.match(
    response.headers.get("location") ?? "",
    /^https:\/\/qcai-demo\.us\.auth0\.com\/v2\/logout\?/,
  );
  const setCookie = getSetCookieHeader(response);
  assert.match(setCookie, new RegExp(`${AUTH_TOKEN_COOKIE_NAME}=;`));
  assert.match(setCookie, new RegExp(`${AUTH_STATE_COOKIE_NAME}=;`));
  assert.match(setCookie, new RegExp(`${LOCAL_AUTH_SESSION_COOKIE_NAME}=;`));
  assert.match(setCookie, new RegExp(`${AUTH_CSRF_COOKIE_NAME}=;`));
});

test("proxy adds nonce-based CSP without issuing guest cookies on public pages", async () => {
  const response = await proxy(new NextRequest("https://qantumlearn.academy/"));

  const csp = response.headers.get("content-security-policy") ?? "";
  assert.match(csp, /script-src 'self' 'nonce-[^']+'/);
  assert.doesNotMatch(csp, /script-src[^;]*'unsafe-inline'/);
  assert.match(csp, /style-src 'self'/);
  assert.match(csp, /style-src-elem 'self'/);
  assert.match(csp, /style-src-attr 'unsafe-inline'/);
  assert.doesNotMatch(csp, /0\.0\.0\.0:3000/);
  assert.equal(response.headers.get("cross-origin-opener-policy"), "same-origin");
  assert.equal(response.headers.get("cross-origin-resource-policy"), "same-site");
  assert.ok(response.headers.get("x-nonce"));
  assert.equal(response.cookies.get("qcai_guest_token"), undefined);
  assert.equal(response.cookies.get("qcai_guest_csrf"), undefined);
});

test("proxy bootstraps a signed guest token and its bound CSRF value for private account pages", async () => {
  const response = await proxy(new NextRequest("https://qantumlearn.academy/account"));

  const token = response.cookies.get("qcai_guest_token")?.value ?? "";
  assert.match(token, SIGNED_GUEST_TOKEN_PATTERN);
  assert.equal(response.cookies.get("qcai_guest_csrf")?.value, verifyGuestToken(token)?.csrf);
});

test("proxy also bootstraps guest cookies for lesson pages so media assets can stream", async () => {
  const response = await proxy(
    new NextRequest("https://qantumlearn.academy/lessons/nisq-reality-overview"),
  );

  assert.match(response.cookies.get("qcai_guest_token")?.value ?? "", SIGNED_GUEST_TOKEN_PATTERN);
  assert.ok(response.cookies.get("qcai_guest_csrf")?.value);
});

test("a page that is opened brings the guest cookie, whatever page it is, and what is no page brings none", async () => {
  const made = async (path: string, kind?: string, cookie?: string) => {
    const headers = { ...(kind ? { accept: kind } : {}), ...(cookie ? { cookie } : {}) };
    return (await proxy(new NextRequest(`https://qantumlearn.academy${path}`, { headers }))).cookies.getAll().map((item) => item.name).sort();
  };
  const guest = ["qcai_guest_csrf", "qcai_guest_token"];
  const page = "text/html,application/xhtml+xml,*/*;q=0.8";
  for (const path of ["/", "/search", "/syllabus", "/support", "/lessons/l1"]) assert.deepEqual(await made(path, page), guest, path);
  const { token, csrf } = issueGuestToken(LEGACY_GUEST_ID, Math.floor(Date.now() / 1000));
  assert.deepEqual(await made("/", page, cookieHeader({ qcai_guest_token: token, qcai_guest_csrf: csrf })), [], "a guest stays the same one");
  for (const [path, kind] of [["/", undefined], ["/search", "*/*"], ["/api/backend/spans/x", page]] as const) assert.deepEqual(await made(path, kind), [], path);
});

test("proxy also bootstraps guest cookies for the arena, whose two first reads would each make a guest", async () => {
  const response = await proxy(new NextRequest("https://qantumlearn.academy/arena"));

  assert.match(response.cookies.get("qcai_guest_token")?.value ?? "", SIGNED_GUEST_TOKEN_PATTERN);
  assert.ok(response.cookies.get("qcai_guest_csrf")?.value);
});

test("proxy preserves a valid signed guest session without reissuing cookies", async () => {
  const issued = issueGuestToken("guest-0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0", Math.floor(Date.now() / 1000));
  const response = await proxy(
    new NextRequest("https://qantumlearn.academy/account", {
      headers: {
        cookie: cookieHeader({ qcai_guest_token: issued.token, qcai_guest_csrf: issued.csrf }),
      },
    }),
  );

  assert.equal(response.cookies.get("qcai_guest_token"), undefined);
  assert.equal(response.cookies.get("qcai_guest_csrf"), undefined);
  assert.ok(response.headers.get("x-nonce"));
});

test("proxy replaces a guest token whose MAC does not verify", async () => {
  const issued = issueGuestToken("guest-0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0", Math.floor(Date.now() / 1000));
  const forged = `${issued.token.slice(0, -4)}0000`;
  const response = await proxy(
    new NextRequest("https://qantumlearn.academy/account", {
      headers: { cookie: cookieHeader({ qcai_guest_token: forged, qcai_guest_csrf: issued.csrf }) },
    }),
  );

  const replacement = response.cookies.get("qcai_guest_token")?.value ?? "";
  assert.match(replacement, SIGNED_GUEST_TOKEN_PATTERN);
  assert.notEqual(verifyGuestToken(replacement)?.guestId, "guest-0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0");
});

test("a guest token whose issue time is not canonical is refused here as the API refuses it", () => {
  const guestId = "guest-0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0";
  const issuedAt = Math.floor(Date.now() / 1000);
  const issued = issueGuestToken(guestId, issuedAt);
  assert.equal(verifyGuestToken(issued.token)?.guestId, guestId);
  // The MAC is over the number, so a zero-padded spelling carries a valid MAC; the API refuses it (R1.1).
  const [version, id, issuedText, signature] = issued.token.split(".");
  for (const spelling of [`0${issuedText}`, `00${issuedText}`, "1".repeat(13), "²"]) {
    assert.equal(verifyGuestToken([version, id, spelling, signature].join(".")), null, spelling);
  }
});

async function withLegacyUpgrade<T>(
  enabled: boolean,
  apiReply: (body: { legacy_guest_id: string }) => Record<string, unknown>,
  run: (calls: string[]) => Promise<T>,
): Promise<T> {
  const originalFetch = global.fetch;
  const originalFlag = process.env.GUEST_LEGACY_UPGRADE_ENABLED;
  const calls: string[] = [];
  global.fetch = async (input, init) => {
    calls.push(String(input));
    return Response.json(apiReply(JSON.parse(String(init?.body ?? "{}"))));
  };
  if (enabled) {
    process.env.GUEST_LEGACY_UPGRADE_ENABLED = "true";
  } else {
    delete process.env.GUEST_LEGACY_UPGRADE_ENABLED;
  }
  try {
    return await run(calls);
  } finally {
    global.fetch = originalFetch;
    if (originalFlag === undefined) {
      delete process.env.GUEST_LEGACY_UPGRADE_ENABLED;
    } else {
      process.env.GUEST_LEGACY_UPGRADE_ENABLED = originalFlag;
    }
  }
}

function legacyAccountRequest() {
  return new NextRequest("https://qantumlearn.academy/account", {
    headers: {
      cookie: cookieHeader({ qcai_guest_id: LEGACY_GUEST_ID, qcai_guest_csrf: "3b1f2f40-7132-4778-8df5-44c1c5cf6bb0" }),
    },
  });
}

test("with the migration window enabled, an upgrade the API grants keeps the legacy guest id", async () => {
  await withLegacyUpgrade(
    true,
    (body) => {
      // Stands in for the API, which signs with the same development secret.
      const issued = issueGuestToken(body.legacy_guest_id, Math.floor(Date.now() / 1000));
      return { upgraded: true, guest_token: issued.token, csrf: issued.csrf };
    },
    async (calls) => {
      const response = await proxy(legacyAccountRequest());
      const token = response.cookies.get("qcai_guest_token")?.value ?? "";
      assert.equal(calls.length, 1);
      assert.match(calls[0], /\/auth\/guest-upgrade$/);
      assert.equal(verifyGuestToken(token)?.guestId, LEGACY_GUEST_ID);
      assert.equal(response.cookies.get("qcai_guest_csrf")?.value, verifyGuestToken(token)?.csrf);
      assert.equal(response.cookies.get("qcai_guest_id")?.value, "");
    },
  );
});

test("with the migration window enabled, a refused or mismatched upgrade falls back to a fresh identity", async () => {
  const otherId = "guest-0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0";
  for (const reply of [
    () => ({ upgraded: false, guest_token: null, csrf: null }),
    () => ({ upgraded: true, guest_token: issueGuestToken(otherId, Math.floor(Date.now() / 1000)).token }),
  ]) {
    await withLegacyUpgrade(true, reply, async () => {
      const response = await proxy(legacyAccountRequest());
      const guestId = verifyGuestToken(response.cookies.get("qcai_guest_token")?.value)?.guestId;
      assert.ok(guestId);
      assert.notEqual(guestId, LEGACY_GUEST_ID);
      assert.notEqual(guestId, otherId);
    });
  }
});

test("proxy never upgrades a legacy unsigned guest id: it issues a fresh identity and clears the old cookie", async () => {
  const calls: string[] = [];
  const originalFetch = global.fetch;
  global.fetch = async (input) => {
    calls.push(String(input));
    return Response.json({});
  };
  const response = await proxy(
    new NextRequest("https://qantumlearn.academy/account", {
      headers: { cookie: cookieHeader({ qcai_guest_id: LEGACY_GUEST_ID }) },
    }),
  );

  const token = response.cookies.get("qcai_guest_token")?.value ?? "";
  assert.match(token, SIGNED_GUEST_TOKEN_PATTERN);
  global.fetch = originalFetch;
  assert.notEqual(verifyGuestToken(token)?.guestId, LEGACY_GUEST_ID);
  assert.equal(response.cookies.get("qcai_guest_id")?.value, "");
  assert.equal(calls.length, 0);
});

test("asset proxy full GET uses a plain streamed response when guest cookies already exist", async () => {
  const originalFetch = global.fetch;
  const payload = new TextEncoder().encode("video-stream-payload");
  global.fetch = async () =>
    new Response(payload, {
      status: 200,
      headers: {
        "Content-Type": "video/mp4",
        "Content-Length": String(payload.byteLength),
        "Accept-Ranges": "bytes",
      },
    });

  try {
    const response = await backendProxyGet(
      new NextRequest("https://qantumlearn.academy/api/backend/source-assets/by-id/industry-use-cases", {
        headers: {
          cookie: cookieHeader({
            qcai_guest_id: "guest-123e4567-e89b-12d3-a456-426614174000",
            qcai_guest_csrf: "3b1f2f40-7132-4778-8df5-44c1c5cf6bb0",
          }),
        },
      }),
      {
        params: Promise.resolve({ path: ["source-assets", "by-id", "industry-use-cases"] }),
      },
    );

    assert.equal(response.status, 200);
    assert.equal(response.headers.get("content-type"), "video/mp4");
    assert.equal(response.headers.get("content-length"), String(payload.byteLength));
    assert.equal(response.headers.get("accept-ranges"), "bytes");
    assert.equal(response.headers.get("set-cookie"), null);
    assert.equal(response instanceof NextResponse, false);
  } finally {
    global.fetch = originalFetch;
  }
});

test("an answer of the API that says nothing about storing it is private and not stored, and what the API says stays", async (t) => {
  const cookie = cookieHeader({ qcai_guest_id: "guest-123e4567-e89b-12d3-a456-426614174000", qcai_guest_csrf: "3b1f2f40-7132-4778-8df5-44c1c5cf6bb0" });
  const relay = async (path: string, answer: Response, headers: Record<string, string> = {}) => {
    t.mock.method(globalThis, "fetch", async () => answer);
    const response = await backendProxyGet(new NextRequest(`https://qantumlearn.academy/api/backend${path}`, { headers: { cookie, ...headers } }), {
      params: Promise.resolve({ path: path.slice(1).split("/") }),
    });
    t.mock.restoreAll();
    return response;
  };
  for (const [name, path, status, headers, expected] of [
    ["a learner's answer", "/insights/dashboard", 200, {}, "private, no-store"],
    ["an error", "/insights/dashboard", 404, {}, "private, no-store"],
    ["nothing changed", "/content/progress", 304, { ETag: '"a"' }, "private, no-store"],
    ["no content", "/content/progress", 204, {}, "private, no-store"],
    ["the public course", "/content/course", 200, { "Cache-Control": "public, max-age=300" }, "public, max-age=300"],
    ["not stored already", "/auth/me", 200, { "Cache-Control": "no-store" }, "no-store"],
    // The same file for everybody. A video would else be loaded again for each step back in it.
    ["a file of the course", "/source-assets/by-id/a", 200, { ETag: '"v"' }, null],
    ["a part of it", "/source-assets/by-id/a", 206, { "Content-Range": "bytes 0-1/9", "Accept-Ranges": "bytes" }, null],
    ["a part that is not there", "/source-assets/by-id/a", 416, { "Content-Range": "bytes */9" }, null],
  ] as const) {
    await t.test(name, async () => {
      const response = await relay(path, new Response(status === 204 || status === 304 ? null : "{}", { status, headers }));
      assert.equal(response.status, status);
      assert.equal(response.headers.get("cache-control"), expected);
      assert.equal(response.headers.get("set-cookie"), null, "the browser had its guest");
      for (const [key, value] of Object.entries(headers)) assert.equal(response.headers.get(key), value);
      assert.equal(await response.text(), status === 204 || status === 304 ? "" : "{}");
    });
  }
  const several = new Response("{}");
  several.headers.append("Set-Cookie", "a=1; Path=/");
  several.headers.append("Set-Cookie", "b=2; Path=/");
  assert.deepEqual((await relay("/auth/me", several)).headers.getSetCookie(), ["a=1; Path=/", "b=2; Path=/"]);
});

test("backend proxy returns a structured bad-gateway response when the upstream is unreachable", async () => {
  const originalFetch = global.fetch;
  global.fetch = async () => {
    throw new TypeError("fetch failed");
  };

  try {
    const response = await backendProxyGet(
      new NextRequest("https://qantumlearn.academy/api/backend/health"),
      {
        params: Promise.resolve({ path: ["health"] }),
      },
    );
    const payload = await response.json();

    assert.equal(response.status, 502);
    assert.equal(response.headers.get("cache-control"), "no-store");
    assert.equal(payload.error, "upstream_unavailable");
  } finally {
    global.fetch = originalFetch;
  }
});

test("asset proxy retries one transient upstream 500 before returning the media response", async () => {
  const originalFetch = global.fetch;
  const payload = new TextEncoder().encode("video-range-payload");
  let attempts = 0;
  global.fetch = async () => {
    attempts += 1;
    if (attempts === 1) {
      return new Response(JSON.stringify({ detail: "temporary media failure" }), {
        status: 500,
        headers: {
          "Content-Type": "application/json",
        },
      });
    }
    return new Response(payload, {
      status: 206,
      headers: {
        "Content-Type": "video/mp4",
        "Content-Length": String(payload.byteLength),
        "Content-Range": `bytes 0-${payload.byteLength - 1}/${payload.byteLength}`,
        "Accept-Ranges": "bytes",
      },
    });
  };

  try {
    const response = await backendProxyGet(
      new NextRequest("https://qantumlearn.academy/api/backend/source-assets/by-id/industry-use-cases", {
        headers: {
          cookie: cookieHeader({
            qcai_guest_id: "guest-123e4567-e89b-12d3-a456-426614174000",
            qcai_guest_csrf: "3b1f2f40-7132-4778-8df5-44c1c5cf6bb0",
          }),
        },
      }),
      {
        params: Promise.resolve({ path: ["source-assets", "by-id", "industry-use-cases"] }),
      },
    );

    assert.equal(attempts, 2);
    assert.equal(response.status, 206);
    assert.equal(response.headers.get("content-type"), "video/mp4");
    assert.equal(response.headers.get("accept-ranges"), "bytes");
  } finally {
    global.fetch = originalFetch;
  }
});

test("public web-vitals proxy retries one transient upstream timeout before returning accepted", async () => {
  const originalFetch = global.fetch;
  let attempts = 0;
  global.fetch = async () => {
    attempts += 1;
    if (attempts === 1) {
      const error = new Error("timed out");
      error.name = "AbortError";
      throw error;
    }
    return Response.json({ status: "accepted" });
  };

  try {
    const response = await backendProxyPost(
      new NextRequest("https://qantumlearn.academy/api/backend/analytics/public-web-vitals", {
        method: "POST",
        headers: {
          "content-type": "application/json",
          origin: "https://qantumlearn.academy",
        },
        body: JSON.stringify({
          metric_id: "vital-retry",
          metric_name: "LCP",
          path: "/",
          value: 1234,
          rating: "good",
        }),
      }),
      {
        params: Promise.resolve({ path: ["analytics", "public-web-vitals"] }),
      },
    );
    const payload = await response.json();

    assert.equal(attempts, 2);
    assert.equal(response.status, 200);
    assert.equal(payload.status, "accepted");
  } finally {
    global.fetch = originalFetch;
  }
});

test("frontend health route returns a no-store operational payload", async () => {
  const response = frontendHealthRoute();
  const payload = await response.json();

  assert.equal(response.status, 200);
  assert.equal(response.headers.get("cache-control"), "no-store");
  assert.equal(payload.status, "ok");
  assert.equal(payload.app, "QC+AI Studio Frontend");
});

test("frontend ready route fails closed when the API base URL is missing", async () => {
  const originalApiBaseUrl = process.env.API_BASE_URL;
  const originalPublicApiBaseUrl = process.env.NEXT_PUBLIC_API_BASE_URL;
  delete process.env.API_BASE_URL;
  delete process.env.NEXT_PUBLIC_API_BASE_URL;

  try {
    const response = await frontendReadyRoute();
    const payload = await response.json();

    assert.equal(response.status, 503);
    assert.equal(response.headers.get("cache-control"), "no-store");
    assert.equal(payload.status, "degraded");
  } finally {
    if (originalApiBaseUrl == null) {
      delete process.env.API_BASE_URL;
    } else {
      process.env.API_BASE_URL = originalApiBaseUrl;
    }
    if (originalPublicApiBaseUrl == null) {
      delete process.env.NEXT_PUBLIC_API_BASE_URL;
    } else {
      process.env.NEXT_PUBLIC_API_BASE_URL = originalPublicApiBaseUrl;
    }
  }
});

test("frontend ready route degrades when the backend readiness check cannot be reached", async () => {
  const originalApiBaseUrl = process.env.API_BASE_URL;
  const originalFetch = global.fetch;
  process.env.API_BASE_URL = "https://api.qantumlearn.academy";
  global.fetch = async () => {
    throw new TypeError("fetch failed");
  };

  try {
    const response = await frontendReadyRoute();
    const payload = await response.json();

    assert.equal(response.status, 503);
    assert.equal(response.headers.get("cache-control"), "no-store");
    assert.equal(payload.status, "degraded");
    assert.equal(payload.api_origin, "https://api.qantumlearn.academy");
    assert.equal(payload.api_status, "unavailable");
  } finally {
    if (originalApiBaseUrl == null) {
      delete process.env.API_BASE_URL;
    } else {
      process.env.API_BASE_URL = originalApiBaseUrl;
    }
    global.fetch = originalFetch;
  }
});

test("frontend ready route reports ready when the backend readiness check succeeds", async () => {
  const originalApiBaseUrl = process.env.API_BASE_URL;
  const originalFetch = global.fetch;
  process.env.API_BASE_URL = "https://api.qantumlearn.academy";
  global.fetch = async (input, init) => {
    assert.equal(String(input), "https://api.qantumlearn.academy/ready");
    assert.equal(init?.method, "GET");
    return new Response(JSON.stringify({ status: "ready", lessons: 12, source_assets: 24 }), {
      status: 200,
      headers: {
        "Content-Type": "application/json",
      },
    });
  };

  try {
    const response = await frontendReadyRoute();
    const payload = await response.json();

    assert.equal(response.status, 200);
    assert.equal(response.headers.get("cache-control"), "no-store");
    assert.equal(payload.status, "ready");
    assert.equal(payload.api_origin, "https://api.qantumlearn.academy");
    assert.equal(payload.api_status, "ready");
  } finally {
    if (originalApiBaseUrl == null) {
      delete process.env.API_BASE_URL;
    } else {
      process.env.API_BASE_URL = originalApiBaseUrl;
    }
    global.fetch = originalFetch;
  }
});

test("frontend ready route retries one transient timeout before returning ready", async () => {
  const originalApiBaseUrl = process.env.API_BASE_URL;
  const originalFetch = global.fetch;
  let attempts = 0;
  process.env.API_BASE_URL = "https://api.qantumlearn.academy";
  global.fetch = async (input, init) => {
    attempts += 1;
    assert.equal(String(input), "https://api.qantumlearn.academy/ready");
    assert.equal(init?.method, "GET");
    if (attempts === 1) {
      const error = new Error("timed out");
      error.name = "AbortError";
      throw error;
    }
    return new Response(JSON.stringify({ status: "ready", lessons: 12, source_assets: 24 }), {
      status: 200,
      headers: {
        "Content-Type": "application/json",
      },
    });
  };

  try {
    const response = await frontendReadyRoute();
    const payload = await response.json();

    assert.equal(attempts, 2);
    assert.equal(response.status, 200);
    assert.equal(payload.status, "ready");
    assert.equal(payload.api_status, "ready");
  } finally {
    if (originalApiBaseUrl == null) {
      delete process.env.API_BASE_URL;
    } else {
      process.env.API_BASE_URL = originalApiBaseUrl;
    }
    global.fetch = originalFetch;
  }
});

const ACCOUNT_COOKIES = {
  [AUTH_TOKEN_COOKIE_NAME]: "token", [LOCAL_AUTH_SESSION_COOKIE_NAME]: "session", [AUTH_CSRF_COOKIE_NAME]: "marker-1",
  [AUTH_STATE_COOKIE_NAME]: "state", [AUTH_VERIFIER_COOKIE_NAME]: "verifier", [AUTH_RETURN_TO_COOKIE_NAME]: "/account",
};
const endRequest = (headers: Record<string, string>, cookies: Record<string, string> = ACCOUNT_COOKIES, server = "https://qantumlearn.academy") =>
  new NextRequest(`${server}/auth/end-session`, {
    method: "POST",
    headers: { host: "qantumlearn.academy", cookie: cookieHeader({ ...cookies, qcai_guest_token: "g", qcai_guest_csrf: "c" }), ...headers },
  });

test("the end of an account's cookies clears all of them with the attributes they were set with, and leaves the guest's", async () => {
  const response = endSession(endRequest({ origin: "https://qantumlearn.academy", "x-qcai-csrf": "marker-1" }));
  assert.equal(response.status, 204);
  assert.equal(response.headers.get("cache-control"), "no-store");
  const cleared = response.headers.getSetCookie();
  assert.deepEqual(cleared.map((cookie) => cookie.split("=")[0]).sort(), Object.keys(ACCOUNT_COOKIES).sort());
  for (const cookie of cleared) {
    assert.match(cookie, /^[^=]+=;/);
    for (const part of ["Path=/", "Max-Age=0", "Secure", "SameSite=lax"]) assert.ok(cookie.split("; ").includes(part), cookie);
    assert.equal(cookie.includes("HttpOnly"), !cookie.startsWith(AUTH_CSRF_COOKIE_NAME), cookie);
    assert.doesNotMatch(cookie, /Domain/i);
  }
});

test("the end of an account's cookies works at each address of the site, also behind a server that ends the encryption", () => {
  for (const [origin, scheme, server] of [
    ["https://qantumlearn.academy", "https", "http://0.0.0.0:3000"],
    ["https://preview.example.test", "https", "http://0.0.0.0:3000"],
    ["https://preview.example.test", "https,http", "http://0.0.0.0:3000"],
    ["http://localhost:4880", "http", "http://localhost:4880"],
  ]) {
    const headers = { origin, host: new URL(origin).host, "x-forwarded-proto": scheme, "x-qcai-csrf": "marker-1" };
    assert.equal(endSession(endRequest(headers, ACCOUNT_COOKIES, server)).status, 204, `${origin} ${scheme}`);
  }
});

test("the end of an account's cookies is refused without its readable cookie, with another one, from another site and as a link", async (t) => {
  const own = { origin: "https://qantumlearn.academy" };
  const { [AUTH_CSRF_COOKIE_NAME]: marker, ...lone } = ACCOUNT_COOKIES;
  for (const [name, request] of [
    ["no header", endRequest(own)],
    ["an old session", endRequest({ ...own, "x-qcai-csrf": "marker-0" })],
    ["a guest's value", endRequest({ ...own, "x-qcai-csrf": "c" })],
    ["no cookie", endRequest({ ...own, "x-qcai-csrf": marker }, lone)],
    ["an empty cookie", endRequest({ ...own, "x-qcai-csrf": "" }, { ...lone, [AUTH_CSRF_COOKIE_NAME]: "" })],
    ["neither", endRequest({ ...own, "x-qcai-csrf": "" }, lone)],
    ["another site", endRequest({ origin: "https://elsewhere.test", "x-qcai-csrf": marker })],
    ["the same host without encryption", endRequest({ origin: "http://qantumlearn.academy", "x-qcai-csrf": marker })],
    ["the same, behind the server that ends the encryption", endRequest({ origin: "http://qantumlearn.academy", "x-forwarded-proto": "https", "x-qcai-csrf": marker }, ACCOUNT_COOKIES, "http://0.0.0.0:3000")],
    ["the address inside the network", endRequest({ origin: "http://qantumlearn.academy", "x-forwarded-proto": "https", "x-qcai-csrf": marker }, ACCOUNT_COOKIES, "http://qantumlearn.academy")],
    ["the port inside the network", endRequest({ origin: "https://qantumlearn.academy:3000", "x-forwarded-proto": "https", "x-qcai-csrf": marker }, ACCOUNT_COOKIES, "https://qantumlearn.academy:3000")],
    ["another port", endRequest({ origin: "https://qantumlearn.academy:8443", "x-qcai-csrf": marker })],
    ["a sandboxed page", endRequest({ origin: "null", "x-qcai-csrf": marker })],
    ["no origin", endRequest({ "x-qcai-csrf": marker })],
  ] as const) {
    await t.test(name, () => {
      const response = endSession(request);
      assert.equal(response.status, 403);
      assert.deepEqual(response.headers.getSetCookie(), []);
    });
  }
  // Next.js answers each other method with 405.
  assert.deepEqual(Object.keys(await import("../src/app/auth/end-session/route")).filter((name) => /^[A-Z]+$/.test(name)), ["POST"]);
});

test("a page that is opened with a sign-in that has no readable cookie of its own ends it, and nothing else does", async (t) => {
  const page = { accept: "text/html" };
  const session = { [LOCAL_AUTH_SESSION_COOKIE_NAME]: "session" };
  const token = { [AUTH_TOKEN_COOKIE_NAME]: "token" };
  const readable = { [AUTH_CSRF_COOKIE_NAME]: "marker-1" };
  for (const [name, path, headers, cookies, clears] of [
    ["a local session", "/projects", page, session, true],
    ["an external session", "/", page, token, true],
    ["an external session beside an earlier local one", "/projects", page, { ...token, ...session, ...readable }, true],
    ["a local session with its cookie", "/projects", page, { ...session, ...readable }, false],
    ["an external session with its cookie", "/projects", page, { ...token, ...readable }, false],
    ["the readable cookie alone", "/projects", page, readable, false],
    ["a guest", "/projects", page, {}, false],
    ["a request for data", "/api/backend/content/progress", {}, session, false],
    ["the return of the external sign-in", "/auth/callback", page, token, false],
  ] as const) {
    await t.test(name, async () => {
      const response = await proxy(new NextRequest(`https://qantumlearn.academy${path}`, { headers: { ...headers, cookie: cookieHeader(cookies) } }));
      const names = response.headers.getSetCookie().filter((cookie) => /^qcai_(?:auth|session)/.test(cookie)).map((cookie) => cookie.split("=")[0]);
      assert.deepEqual(names.sort(), clears ? Object.keys(ACCOUNT_COOKIES).sort() : []);
    });
  }
});

test("a local sign-in or sign-out ends an external session that began meanwhile, and no other answer does", async (t) => {
  const originalFetch = global.fetch;
  t.after(() => { global.fetch = originalFetch; });
  for (const [name, setCookie, ends] of [
    ["a sign-in", `${LOCAL_AUTH_SESSION_COOKIE_NAME}=s2; Path=/; HttpOnly`, true],
    ["a sign-out", `${LOCAL_AUTH_SESSION_COOKIE_NAME}=""; Path=/; Max-Age=0`, true],
    ["another answer", "other=1; Path=/", false],
  ] as const) {
    await t.test(name, async () => {
      global.fetch = async () => Response.json({}, { headers: { "set-cookie": setCookie } });
      const request = new NextRequest("https://qantumlearn.academy/api/backend/auth/login", { method: "POST", body: "{}", headers: { cookie: cookieHeader({ [AUTH_TOKEN_COOKIE_NAME]: "token" }) } });
      const response = await backendProxyPost(request, { params: Promise.resolve({ path: ["auth", "login"] }) });
      const cookies = response.headers.getSetCookie();
      assert.equal(cookies[0], setCookie);
      assert.deepEqual(cookies.slice(1).map((cookie) => cookie.split(";")[0]), ends ? [`${AUTH_TOKEN_COOKIE_NAME}=`] : []);
    });
  }
});
