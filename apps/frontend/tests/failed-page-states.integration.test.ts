import assert from "node:assert/strict";
import test from "node:test";

import { renderToStaticMarkup } from "react-dom/server";

import AboutPage from "../src/app/about/page";

const text = (markup: string) => markup.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ");

const COURSE = {
  id: "course", title: "", summary: "", source_assets: [{ id: "d", kind: "document" }, { id: "v", kind: "video" }],
  modules: [{ slug: "a", lesson_slugs: ["1", "2"] }, { slug: "b", lesson_slugs: ["3"] }],
};

test("the about page shows the course's own counts, and no number when the course cannot be read", async (t) => {
  let answer = () => Response.json(COURSE);
  t.mock.method(globalThis, "fetch", async () => answer());
  const about = async () => text(renderToStaticMarkup(await AboutPage()));
  const known = await about();
  assert.match(known, /Modules 2 Structured/);
  assert.match(known, /Lessons 3 Focused/);
  assert.match(known, /Corpus 1 1 source document shapes the public curriculum\./);
  answer = () => Response.json({}, { status: 500 });
  const unknown = await about();
  assert.match(unknown, /Modules Not available Structured/);
  assert.match(unknown, /Lessons Not available Focused/);
  assert.match(unknown, /Corpus Not available The number of published source documents could not be loaded\./);
  assert.doesNotMatch(unknown, /are withheld until/, "nobody knows what the API would have sent");
  answer = () => Response.json({ ...COURSE, source_assets: [] });
  assert.match(await about(), /Corpus 0 Source documents and videos are withheld until their rights review is complete\./);
});
