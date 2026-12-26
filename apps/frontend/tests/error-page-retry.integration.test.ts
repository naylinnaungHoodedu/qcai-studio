import assert from "node:assert/strict";
import test from "node:test";
import type { TestContext } from "node:test";

import { ErrorBoundaryHandler } from "next/dist/client/components/error-boundary";
import { matchHas } from "next/dist/shared/lib/router/utils/prepare-destination";
import React from "react";
import type { ComponentProps, ReactElement, ReactNode } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import nextConfig from "../next.config";
import ErrorPage from "../src/app/error";

// The error page inside the error boundary of the installed Next.js, so it gets the props that this version passes. After
// a failed server read the page can only come back when Retry asks the server for it again; clearing the boundary alone
// renders the failed answer once more. The hooks of the error page are stand-ins; the boundary's code is Next's own.

const PENDING = "Loading the page again…";

type Props = Record<string, unknown> & { children?: ReactNode };

function elementsOf(node: ReactNode): Array<ReactElement<Props>> {
  if (Array.isArray(node)) {
    return node.flatMap(elementsOf);
  }
  return React.isValidElement<Props>(node) ? [node, ...elementsOf(node.props.children)] : [];
}

function mountError(t: TestContext, error: unknown) {
  const calls: string[] = [];
  const transition = { pending: false };
  t.mock.method(React, "useEffect", (() => undefined) as typeof React.useEffect);
  t.mock.method(React, "useTransition", (() => [
    transition.pending,
    (action: () => void) => {
      calls.push("transition");
      action();
    },
  ]) as unknown as typeof React.useTransition);

  const boundary = new ErrorBoundaryHandler({
    pathname: "/modules/b",
    errorComponent: ErrorPage as ComponentProps<typeof ErrorBoundaryHandler>["errorComponent"],
    children: "the page",
  });
  boundary.context = { refresh: () => calls.push("refresh") } as unknown as typeof boundary.context;
  boundary.setState = ((next: Partial<typeof boundary.state>) => {
    calls.push("reset");
    boundary.state = { ...boundary.state, ...next };
  }) as typeof boundary.setState;
  boundary.state = { ...boundary.state, ...ErrorBoundaryHandler.getDerivedStateFromError(error) };

  const page = () => {
    const element = elementsOf(boundary.render()).find((item) => item.type === ErrorPage);
    assert.ok(element, "the boundary shows the error page");
    return ErrorPage(element.props as unknown as ComponentProps<typeof ErrorPage>);
  };
  const button = () => {
    const found = elementsOf(page()).find((item) => item.type === "button");
    assert.ok(found);
    return found.props;
  };
  return { boundary, button, calls, page, transition };
}

for (const [origin, error] of [
  ["a failed server read", Object.assign(new Error("An error occurred in the Server Components render."), { digest: "1" })],
  ["an error thrown in the browser", new TypeError("x is undefined")],
] as const) {
  test(`Retry after ${origin} asks the server for the page again, then shows it`, (t) => {
    const { boundary, button, calls } = mountError(t, error);
    (button().onClick as (event: unknown) => void)({ type: "click" });
    assert.deepEqual(calls, ["transition", "refresh", "reset"]);
    assert.equal(boundary.render(), "the page");
  });
}

test("while the retry runs the error page says so, and Retry stays usable", (t) => {
  const { button, page, transition } = mountError(t, new Error("failed"));
  assert.ok(!renderToStaticMarkup(page()).includes(PENDING));

  transition.pending = true;
  assert.ok(renderToStaticMarkup(page()).includes(`role="status">${PENDING}</p>`));
  assert.equal(button().disabled, undefined, "a server that never answers must not lock the button");

  transition.pending = false;
  assert.ok(!renderToStaticMarkup(page()).includes(PENDING));
});

// A browser that may answer the router's request from its HTTP cache gives a second Retry the first one's failure.
test("only documents are stored for the public pages, never the router's requests that Retry sends", async () => {
  type Request = Parameters<typeof matchHas>[0];
  const rules = ((await nextConfig.headers?.()) ?? []).filter(({ headers }) => headers.some(({ key }) => key === "Cache-Control"));
  assert.ok(rules.some(({ source }) => source === "/modules/:path*"));
  for (const { source, has, missing } of rules) {
    assert.ok(matchHas({ headers: {} } as Request, {}, has, missing), `${source}, document`);
    assert.equal(matchHas({ headers: { rsc: "1" } } as unknown as Request, {}, has, missing), false, `${source}, router`);
  }
});
