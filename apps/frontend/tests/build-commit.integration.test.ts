import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { GET as frontendHealthRoute } from "../src/app/health/route";
import { GET as frontendReadyRoute } from "../src/app/ready/route";

const COMMIT = "95336ed886c620d9a639ef0250daa99c1fcf1549";
// A different commit for the API, as in a mixed release where the frontend and the API serve different builds.
const API_COMMIT = "0123456789abcdef0123456789abcdef01234567";
// A third value in the web-vitals build id, which /health and /ready must not read.
const VITALS_BUILD_ID = "fedcba9876543210fedcba9876543210fedcba98";

const READY_ENV_KEYS = ["GIT_SHA", "NEXT_PUBLIC_BUILD_SHA", "API_BASE_URL", "NEXT_PUBLIC_API_BASE_URL"] as const;

async function withReadyEnvironment(
  env: Partial<Record<(typeof READY_ENV_KEYS)[number], string>>,
  upstream: (() => Promise<Response>) | null,
  body: () => Promise<void>,
) {
  const saved = Object.fromEntries(READY_ENV_KEYS.map((key) => [key, process.env[key]]));
  const originalFetch = global.fetch;
  try {
    for (const key of READY_ENV_KEYS) {
      if (env[key] === undefined) {
        delete process.env[key];
      } else {
        process.env[key] = env[key];
      }
    }
    global.fetch = async () => {
      if (upstream === null) {
        throw new Error("the upstream API must not be called here");
      }
      return upstream();
    };
    await body();
  } finally {
    for (const key of READY_ENV_KEYS) {
      if (saved[key] === undefined) {
        delete process.env[key];
      } else {
        process.env[key] = saved[key];
      }
    }
    global.fetch = originalFetch;
  }
}

function apiReady(status: number, payload: Record<string, unknown>) {
  return async () =>
    new Response(JSON.stringify(payload), { status, headers: { "Content-Type": "application/json" } });
}

// AC-1-7: /health reports the commit the image was built from, so the deployment record can be checked.
test("the frontend health route reports the image's build commit", async () => {
  const saved = process.env.GIT_SHA;
  try {
    process.env.GIT_SHA = COMMIT;
    assert.equal((await frontendHealthRoute().json()).commit, COMMIT);
    delete process.env.GIT_SHA;
    assert.equal((await frontendHealthRoute().json()).commit, "unknown");
  } finally {
    if (saved === undefined) {
      delete process.env.GIT_SHA;
    } else {
      process.env.GIT_SHA = saved;
    }
  }
});

// Phase 11 slice 11-C (plan C4; design E6a): Next.js inlines NEXT_PUBLIC_* values when it builds, so the builder stage,
// not the runner, declares the build id each web-vitals sample carries; the runner's GIT_SHA still feeds /health.
test("the builder stage declares the web-vitals build id after the sources and before npm run build", () => {
  const dockerfile = readFileSync(resolve(dirname(fileURLToPath(import.meta.url)), "../Dockerfile"), "utf8").replace(/\r\n/g, "\n");
  const builder = dockerfile.split(/^FROM \S+ AS builder$/m)[1]?.split(/^FROM \S+ AS runner$/m)[0] ?? "";
  const runner = dockerfile.split(/^FROM \S+ AS runner$/m)[1] ?? "";
  const lines = builder.split("\n");
  const at = (line: string) => lines.indexOf(line);
  assert.ok(at("COPY . .") >= 0, "the builder stage copies the sources");
  assert.ok(at("COPY . .") < at("ARG GIT_SHA=unknown"), "ARG after the sources");
  assert.ok(at("ARG GIT_SHA=unknown") < at("ENV NEXT_PUBLIC_BUILD_SHA=$GIT_SHA"), "ENV after ARG");
  assert.ok(at("ENV NEXT_PUBLIC_BUILD_SHA=$GIT_SHA") < at("RUN npm run build"), "both before the build");
  assert.equal(lines.filter((line) => line.includes("NEXT_PUBLIC_BUILD_SHA")).length, 1);
  assert.ok(runner.includes("\nARG GIT_SHA=unknown\nENV GIT_SHA=$GIT_SHA\n"));
  assert.ok(!runner.includes("NEXT_PUBLIC_BUILD_SHA"));
});

test("the frontend ready route reports the image's build commit, not the API's, in a mixed release", async () => {
  // DI-421 (PD-252): Phase 12 promotes a frontend candidate only when its tagged /health and /ready both report the
  // candidate's commit. /ready reports the image's build commit, from the same GIT_SHA as /health, never the commit the
  // API reports: in a mixed release (a frontend-only release, or a rollback of one service) the two differ.
  await withReadyEnvironment(
    { GIT_SHA: COMMIT, NEXT_PUBLIC_BUILD_SHA: VITALS_BUILD_ID, API_BASE_URL: "https://api.example.test" },
    apiReady(200, { status: "ready", commit: API_COMMIT, revision: "qcai-api-00001-abc" }),
    async () => {
      const response = await frontendReadyRoute();
      const payload = await response.json();
      assert.equal(response.status, 200);
      assert.equal(payload.status, "ready");
      assert.equal(payload.api_status, "ready");
      assert.equal(payload.commit, COMMIT);
      assert.notEqual(payload.commit, API_COMMIT);
      assert.notEqual(payload.commit, VITALS_BUILD_ID);
      assert.equal(payload.commit, (await frontendHealthRoute().json()).commit);
      // Only the frontend's own fields: the API's revision is not passed through as the frontend's.
      assert.equal("revision" in payload, false);
    },
  );
  await withReadyEnvironment(
    { NEXT_PUBLIC_BUILD_SHA: VITALS_BUILD_ID, API_BASE_URL: "https://api.example.test" },
    apiReady(200, { status: "ready", commit: API_COMMIT }),
    async () => {
      const payload = await (await frontendReadyRoute()).json();
      assert.equal(payload.status, "ready");
      assert.equal(payload.commit, "unknown");
      assert.equal(payload.commit, (await frontendHealthRoute().json()).commit);
    },
  );
});

test("every degraded frontend ready response still reports the image's build commit", async () => {
  // Each degraded body, built with the image's GIT_SHA and with it unset, while the web-vitals build id holds a third
  // value and the API names its own commit: the body carries GIT_SHA (or "unknown"), never either of the others.
  for (const [gitSha, expected] of [[COMMIT, COMMIT], [undefined, "unknown"]] as const) {
    // No API base URL: degraded before any upstream call.
    await withReadyEnvironment({ GIT_SHA: gitSha, NEXT_PUBLIC_BUILD_SHA: VITALS_BUILD_ID }, null, async () => {
      const response = await frontendReadyRoute();
      assert.equal(response.status, 503);
      assert.deepEqual(await response.json(), {
        status: "degraded",
        commit: expected,
        detail: "API base URL is not configured.",
      });
    });
    // The API answers but is not ready, and names its own commit.
    await withReadyEnvironment(
      { GIT_SHA: gitSha, NEXT_PUBLIC_BUILD_SHA: VITALS_BUILD_ID, API_BASE_URL: "https://api.example.test" },
      apiReady(503, { status: "building", commit: API_COMMIT }),
      async () => {
        const response = await frontendReadyRoute();
        const payload = await response.json();
        assert.equal(response.status, 503);
        assert.equal(payload.status, "degraded");
        assert.equal(payload.api_status, "building");
        assert.equal(payload.commit, expected);
      },
    );
    // An API base URL that is not a URL.
    await withReadyEnvironment(
      { GIT_SHA: gitSha, NEXT_PUBLIC_BUILD_SHA: VITALS_BUILD_ID, API_BASE_URL: "not a url" },
      null,
      async () => {
        const response = await frontendReadyRoute();
        assert.equal(response.status, 503);
        assert.deepEqual(await response.json(), {
          status: "degraded",
          commit: expected,
          detail: "API base URL is invalid.",
        });
      },
    );
  }
});
