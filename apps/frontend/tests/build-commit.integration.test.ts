import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { GET as frontendHealthRoute } from "../src/app/health/route";

const COMMIT = "95336ed886c620d9a639ef0250daa99c1fcf1549";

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
