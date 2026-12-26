import assert from "node:assert/strict";
import { createRequire } from "node:module";
import test from "node:test";

import { renderToStaticMarkup } from "react-dom/server";

// Pages whose reads the limit in lib/api.ts (server-read-limit.integration.test.ts) does not cover by itself. The clock is
// the test's. The build id is read when the status page's module loads, so it is set before the import.
const BUILD = "a".repeat(40);
const LIMIT_MS = 15_000;
const json = (value: unknown, status = 200) =>
  new Response(JSON.stringify(value), { status, headers: { "content-type": "application/json" } });
const turn = () => new Promise<void>((done) => setImmediate(done));

test("the status page ends at the limit when only the field budget gets no answer", async (t) => {
  const before = process.env.NEXT_PUBLIC_BUILD_SHA;
  process.env.NEXT_PUBLIC_BUILD_SHA = BUILD;
  t.after(() => {
    if (before === undefined) delete process.env.NEXT_PUBLIC_BUILD_SHA;
    else process.env.NEXT_PUBLIC_BUILD_SHA = before;
  });
  const { default: StatusPage } = await import("../src/app/status/page");
  const urls: string[] = [];
  t.mock.timers.enable({ apis: ["setTimeout"] });
  t.mock.method(globalThis, "fetch", (input: RequestInfo | URL) => {
    urls.push(String(input));
    return String(input).includes("/public-web-vitals/budget?") ? new Promise<Response>(() => {}) : Promise.resolve(json({}, 503));
  });

  let page: Awaited<ReturnType<typeof StatusPage>> | undefined;
  void StatusPage().then((value) => {
    page = value;
  });
  for (let turns = 0; urls.length < 3 && turns < 10_000; turns += 1) await turn();
  assert.equal(urls.filter((url) => url.endsWith(`/public-web-vitals/budget?build=${BUILD}`)).length, 1);
  await turn();
  t.mock.timers.tick(LIMIT_MS - 1);
  await turn();
  assert.equal(page, undefined, "the page still waits just before the limit");
  t.mock.timers.tick(1);
  for (let turns = 0; page === undefined && turns < 100; turns += 1) await turn();
  assert.ok(page, "the page is there at the limit");
  assert.match(renderToStaticMarkup(page), /Public service health/);
});

test("a failed lesson read is not repeated for the metadata of the same request's error page", async (t) => {
  const nextHeaders = createRequire(import.meta.url)("next/headers") as { headers: () => Promise<Headers> };
  const original = nextHeaders.headers;
  let request = new Headers();
  nextHeaders.headers = async () => request;
  t.after(() => {
    nextHeaders.headers = original;
  });
  const { generateMetadata } = await import("../src/app/lessons/[slug]/page");
  let reads = 0;
  t.mock.method(globalThis, "fetch", async () => {
    reads += 1;
    return json({ detail: "Down." }, 503);
  });
  const read = () => generateMetadata({ params: Promise.resolve({ slug: "qubits-in-practice" }) });

  const first = await read();
  assert.equal(reads, 1);
  assert.deepEqual(await read(), first);
  assert.equal(reads, 1, "the same request does not ask again");
  request = new Headers();
  await read();
  assert.equal(reads, 2, "another request does");
});
