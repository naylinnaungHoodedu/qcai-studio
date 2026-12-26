import assert from "node:assert/strict";
import test from "node:test";
import type { TestContext } from "node:test";

import { AppRouterContext } from "next/dist/shared/lib/app-router-context.shared-runtime";
import { createElement } from "react";
import type { ReactElement, ReactNode } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import AboutPage from "../src/app/about/page";
import AccountPage from "../src/app/account/page";

const text = (markup: string) => markup.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ");

// The console that the account page streams in for ?auth=<state>.
async function accountMarkup(t: TestContext, auth: string) {
  t.mock.method(globalThis, "fetch", async () => Response.json({ detail: "Sign in to continue." }, { status: 401 }));
  const [, boundary] = (AccountPage({ searchParams: Promise.resolve({ auth }) }) as ReactElement<{ children: ReactNode[] }>).props.children;
  const data = (boundary as ReactElement<{ children: ReactElement<object> }>).props.children;
  const console_ = await (data.type as (props: object) => Promise<ReactElement>)(data.props);
  return renderToStaticMarkup(createElement(AppRouterContext.Provider, { value: {} as never }, console_));
}

for (const [auth, shown] of [
  ["failed", "The external sign-in was not completed. You can try again."],
  ["unavailable", "External sign-in is not available here. You can use an account with an email and a password."],
] as const) {
  test(`?auth=${auth} is shown as an error, not as a success`, async (t) => {
    const markup = await accountMarkup(t, auth);
    assert.ok(markup.includes(`<div aria-hidden="true" class="error-banner">${shown}</div>`), markup.slice(0, 400));
    assert.ok(markup.includes(`role="status">${shown}</div>`));
    assert.doesNotMatch(markup, /success-banner/);
  });
}

test("a sign-out is still shown as a success, and an unknown state says nothing", async (t) => {
  const markup = await accountMarkup(t, "signed-out");
  assert.match(markup, /class="success-banner">The current account session was signed out\.</);
  assert.doesNotMatch(markup, /error-banner/);
  assert.doesNotMatch(await accountMarkup(t, "other"), /-banner/);
});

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
