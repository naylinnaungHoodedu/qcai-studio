import assert from "node:assert/strict";
import test from "node:test";
import type { TestContext } from "node:test";

import { renderToStaticMarkup } from "react-dom/server";

import StatusPage from "../src/app/status/page";

// A number that could not be read is not a zero: each card must tell the two apart.
const EMPTY = { status: "ok", total_samples: 0, monitored_routes: [], last_sample_at: null, metrics: [] };

async function cards(t: TestContext, summary: () => Response, health = () => Response.json({ status: "ok", app: "API" })) {
  t.mock.method(globalThis, "fetch", async (url: string) => (String(url).includes("web-vitals") ? summary() : health()));
  const markup = renderToStaticMarkup(await StatusPage());
  return (label: string) => {
    const card = markup.split("<article").find((part) => part.includes(`>${label}</span>`));
    assert.ok(card, label);
    return { value: card.match(/<strong[^>]*>(.*?)<\/strong>/)?.[1], text: card.match(/<p>(.*?)<\/p>/)?.[1] };
  };
}
const failed = () => Response.json({ detail: "No." }, { status: 503 });

test("the status page says that the samples could not be read, and does not call that zero", async (t) => {
  const card = await cards(t, failed);
  assert.deepEqual(card("Vitals samples, all builds"), {
    value: "Unavailable", text: "The browser samples could not be read during this render.",
  });
  assert.equal(card("API health").value, "ok");
});

test("the status page shows zero samples only when the API counted none", async (t) => {
  const card = await cards(t, () => Response.json(EMPTY));
  assert.deepEqual(card("Vitals samples, all builds"), { value: "0", text: "No browser samples are recorded." });
});

test("the status page shows the count, and does not call the API healthy when its check failed", async (t) => {
  const card = await cards(t, () => Response.json({ ...EMPTY, total_samples: 3, last_sample_at: "2026-12-01T23:30:00Z" }), failed);
  assert.deepEqual(card("Vitals samples, all builds"), {
    value: "3", text: "Latest browser sample of any build recorded at 2026-12-01 23:30 UTC.",
  });
  assert.deepEqual(card("API health"), { value: "Unavailable", text: "Health check could not be confirmed during this render." });
});
