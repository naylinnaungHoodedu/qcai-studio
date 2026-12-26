import assert from "node:assert/strict";
import { readdirSync, readFileSync, statSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { ASSISTANT_MODAL_QUERY, DOCKED_ATTRIBUTE, dockPageBesidePanel, inertBackground } from "../src/lib/inert-background";
import { REDUCED_MOTION_QUERY, scrollBehavior } from "../src/lib/motion";

// Phase 11 slice 11-C (plan C8; F6, F14, F15; SC-11C-13, SC-11C-20): the tutor panel's keyboard, motion and phone
// behaviour, the page around the open panel, and the root layout's viewport.

const SRC = resolve(dirname(fileURLToPath(import.meta.url)), "../src");
const read = (path: string) => readFileSync(resolve(SRC, path), "utf8").replace(/\r\n/g, "\n");
const CHAT = read("components/teaching-assistant-chat.tsx");
const CSS = read("app/globals.css");
const LAYOUT = read("app/layout.tsx");

function cssBlocks(css: string): Array<{ selector: string; body: string }> {
  return [...css.replace(/\/\*[\s\S]*?\*\//g, "").matchAll(/([^{}]+)\{([^{}]*)\}/g)].map((match) => ({ selector: match[1].trim(), body: match[2] }));
}

function sourceFiles(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    return statSync(path).isDirectory() ? sourceFiles(path) : /\.(ts|tsx)$/.test(name) ? [path] : [];
  });
}

test("no focus outline is removed without the ring token drawn somewhere else", () => {
  // Each rule that removes an outline names the rule that draws the replacement ring with the token.
  const replacements: Record<string, string> = {
    ".assistant-compose textarea:focus-visible": ".assistant-compose-input:focus-within",
  };
  const blocks = cssBlocks(CSS);
  const removed = blocks.filter((block) => /(^|;)\s*outline:\s*(none|0)\s*(;|$)/m.test(block.body));
  assert.ok(removed.length >= 1);
  for (const block of removed) {
    const replacement = replacements[block.selector];
    assert.ok(replacement, `${block.selector} removes the outline and names no replacement`);
    const ring = blocks.find((item) => item.selector === replacement);
    assert.ok(ring && /outline:\s*2px solid var\(--focus-ring\)/.test(ring.body), `${replacement} draws the token ring`);
  }
  // The global ring and the builder slot use the token, not the old translucent literal (F6).
  assert.doesNotMatch(CSS, /outline: 3px solid rgba\(15, 118, 110, 0\.42\)/);
  const global = blocks.find((item) => item.selector.split(",").map((part) => part.trim()).includes("a:focus-visible"));
  assert.ok(global && /outline: 3px solid var\(--focus-ring\)/.test(global.body));
  const slot = blocks.find((item) => item.selector.startsWith(".builder-slot:focus-visible"));
  assert.ok(slot && /outline: 3px solid var\(--focus-ring\)/.test(slot.body));
  // The evidence links keep their own accent ring (pinned by evidence-panel.integration.test.ts).
  assert.match(CSS, /\.assistant-evidence-spans a:focus-visible \{\n {2}outline: 3px solid var\(--accent\);/);
});

test("closing the panel by its button or by Escape returns focus to the launcher", () => {
  assert.match(CHAT, /const returnFocusToLauncher = useRef\(false\);/);
  // The close button and the Escape handler both ask for the return.
  const closeButton = CHAT.match(/aria-label="Close teaching assistant"[\s\S]*?onClick=\{\(\) => \{([\s\S]*?)\}\}/);
  assert.ok(closeButton && /returnFocusToLauncher\.current = true;\s*setIsOpen\(false\);/.test(closeButton[1]));
  const close = CHAT.match(/function close\(\) \{([\s\S]*?)\n {4}\}/);
  assert.ok(close && /returnFocusToLauncher\.current = true;\s*setIsOpen\(false\);/.test(close[1]));
  // The launcher mounts after the panel unmounts, so the effect after that render moves focus to it.
  assert.match(CHAT, /if \(isOpen \|\| !returnFocusToLauncher\.current\) \{\s*return;\s*\}\s*returnFocusToLauncher\.current = false;\s*launcherRef\.current\?\.focus\(\);\s*\}, \[isOpen\]\);/);
  assert.match(CHAT, /onClick=\{openAssistant\}\s*ref=\{launcherRef\}/);
});

test("Escape closes the panel only from inside it or from the body, and stops there", () => {
  const panelHandler = CHAT.match(/function handlePanelKeydown\(event: KeyboardEvent\) \{([\s\S]*?)\n {4}\}\n/);
  assert.ok(panelHandler);
  assert.match(panelHandler[1], /if \(event\.key === "Escape"\) \{\s*event\.stopPropagation\(\);\s*close\(\);/);
  const windowHandler = CHAT.match(/function handleWindowKeydown\(event: KeyboardEvent\) \{([\s\S]*?)\n {4}\}\n/);
  assert.ok(windowHandler);
  assert.match(windowHandler[1], /event\.key === "Escape" && \(active === null \|\| active === document\.body\)/);
  assert.match(CHAT, /panel\.addEventListener\("keydown", handlePanelKeydown\);/);
  // No other Escape handler closes the panel from anywhere on the page.
  assert.equal(CHAT.split('event.key === "Escape"').length - 1, 2);
});

test("the log is focusable and named, stays busy while sending, and a status line outside it announces", () => {
  const log = CHAT.match(/<div\s+([^>]*role="log"[^>]*)>/);
  assert.ok(log, "the log element");
  assert.match(log[1], /tabIndex=\{0\}/);
  assert.match(log[1], /aria-label="Conversation"/);
  assert.match(log[1], /aria-busy=\{isSending\}/);
  // aria-busy left the dialog element (it hid the sending announcement there).
  const dialog = CHAT.match(/<aside\s+([^>]*)>/);
  assert.ok(dialog && /role="dialog"/.test(dialog[1]));
  assert.doesNotMatch(dialog[1], /aria-busy/);
  assert.match(dialog[1], /aria-modal=\{isModal\}/);
  // One persistent status line, outside the log and inside the panel.
  const status = CHAT.match(/<p className="sr-only" role="status">\s*\{isSending \? "Checking the course sources\.\.\." : \(error \?\? ""\)\}\s*<\/p>/);
  assert.ok(status, "the status line");
  const logStart = CHAT.indexOf('role="log"');
  const logEnd = CHAT.indexOf("</div>", CHAT.indexOf("Checking the course sources...</p>"));
  const statusAt = CHAT.indexOf('role="status"');
  assert.ok(statusAt > logEnd && logEnd > logStart, "the status line is after the log");
  assert.ok(statusAt < CHAT.indexOf("</aside>"), "the status line is inside the panel");
  // The log's ring sits outside its edge, on the transcript surface.
  assert.match(CSS, /\.assistant-transcript:focus-visible \{\n {2}outline: 2px solid var\(--focus-ring\);\n {2}outline-offset: 4px;\n\}/);
  assert.match(CSS, /\.assistant-transcript \{[^}]*overscroll-behavior: contain;/);
  // The controls kept by fence 7.
  assert.match(CHAT, /aria-controls="teaching-assistant-panel"/);
  assert.match(CSS, /\.assistant-close-button \{\n {2}width: 44px;\n {2}height: 44px;/);
});

test("the send button keeps at least 44 by 44 pixels at every width, and the text field takes the rest", () => {
  // The value a property has on an element with these classes, from the rules whose selector is one class: a later rule
  // wins, and a rule in a media block counts where the block holds.
  function classValue(css: string, classes: string[], property: string, width: number): string | undefined {
    let value: string | undefined;
    const plain = css.replace(/\/\*[\s\S]*?\*\//g, "");
    for (const part of plain.matchAll(/@media ([^{]+)\{((?:[^{}]*\{[^{}]*\})*)\s*\}|([^{}@]+\{[^{}]*\})/g)) {
      const limit = part[1]?.match(/^\(max-width: (\d+)px\) $/);
      if (part[1] && !(limit && width <= Number(limit[1]))) {
        continue;
      }
      for (const block of cssBlocks(part[2] ?? part[3])) {
        if (block.selector.split(",").some((item) => classes.includes(item.trim().replace(/^\./, "")))) {
          value = block.body.match(new RegExp(`(?:^|[;\\s])${property}:\\s*([^;]+);`))?.[1] ?? value;
        }
      }
    }
    return value;
  }
  const button = CHAT.match(/className="([^"]*assistant-send-button[^"]*)"/);
  assert.ok(button);
  for (const width of [320, 390, 640, 641, 720, 980, 1280]) {
    for (const property of ["width", "height"]) {
      const value = classValue(CSS, button[1].split(" "), property, width) ?? "";
      assert.match(value, /^\d+px$/, `${property} at ${width}`);
      assert.ok(Number.parseInt(value) >= 44, `${property} is ${value} at ${width}`);
    }
  }
  assert.match(CSS, /\.assistant-compose-input \{\n {2}display: grid;\n {2}grid-template-columns: minmax\(0, 1fr\) auto;/);
  // Enlarged text must not make the content wider than the panel, which would cut the send and close buttons off.
  assert.match(CSS, /\n\.assistant-panel \{[^}]*\n {2}display: grid;\n {2}grid-template-columns: minmax\(0, 1fr\);\n/);
  assert.match(CSS, /\n\.assistant-panel-heading \{[^}]*\n {2}overflow-wrap: anywhere;\n\}/);
  // The control: a full-width button on phones, as the shared rule makes the others, is found.
  assert.equal(classValue(CSS, ["primary-button"], "width", 390), "100%");
  assert.equal(classValue(CSS, ["primary-button"], "width", 641), undefined);
});

test("scrolling honours reduced motion: the helper, and every script scroll uses it", () => {
  const media = (matches: boolean) => (query: string) => {
    assert.equal(query, REDUCED_MOTION_QUERY);
    return { matches };
  };
  assert.equal(REDUCED_MOTION_QUERY, "(prefers-reduced-motion: reduce)");
  assert.equal(scrollBehavior(media(true)), "auto");
  assert.equal(scrollBehavior(media(false)), "smooth");
  assert.equal(scrollBehavior(null), "auto");
  assert.match(CHAT, /scrollTo\(\{\s*top: transcriptRef\.current\.scrollHeight,\s*behavior: scrollBehavior\(\),\s*\}\)/);
  for (const path of sourceFiles(SRC)) {
    if (path.endsWith(join("lib", "motion.ts"))) {
      continue;
    }
    assert.doesNotMatch(readFileSync(path, "utf8"), /behavior:\s*["']smooth["']/, `${path} scrolls smoothly without the helper`);
  }
});

type Node = { inert?: boolean; name: string };

function page(skipInert = false) {
  const skip: Node = { name: "skip link", inert: skipInert };
  const header: Node = { name: "header" };
  const main: Node = { name: "main" };
  const footer: Node = { name: "footer" };
  const shell: Node & { parentElement: { children: Node[] } | null } = { name: "shell", parentElement: null };
  const parent = { children: [skip, header, main, footer, shell] };
  shell.parentElement = parent;
  return { skip, header, main, footer, shell };
}

test("inertBackground marks every sibling of the shell inert and restores each earlier value", () => {
  const { skip, header, main, footer, shell } = page();
  const restore = inertBackground(shell);
  for (const node of [skip, header, main, footer]) {
    assert.equal(node.inert, true, node.name);
  }
  assert.equal(shell.inert, undefined, "the panel's own shell stays live");
  restore();
  for (const node of [skip, header, main, footer]) {
    assert.equal(node.inert, false, node.name);
  }
  // A second cleanup is harmless.
  main.inert = true;
  restore();
  assert.equal(main.inert, true);
  // An element that was already inert stays inert after the cleanup.
  const earlier = page(true);
  inertBackground(earlier.shell)();
  assert.equal(earlier.skip.inert, true);
  assert.equal(earlier.header.inert, false);
  // A shell with no parent changes nothing.
  assert.doesNotThrow(() => inertBackground({ parentElement: null })());
});

test("dockPageBesidePanel marks the root and restores its earlier value", () => {
  const attributes = new Map<string, string>();
  const root = {
    getAttribute: (name: string) => attributes.get(name) ?? null,
    setAttribute: (name: string, value: string) => void attributes.set(name, value),
    removeAttribute: (name: string) => void attributes.delete(name),
  };
  const restore = dockPageBesidePanel(root);
  assert.equal(attributes.get(DOCKED_ATTRIBUTE), "true");
  restore();
  assert.equal(attributes.has(DOCKED_ATTRIBUTE), false);
  restore();
  assert.equal(attributes.has(DOCKED_ATTRIBUTE), false);
  attributes.set(DOCKED_ATTRIBUTE, "earlier");
  dockPageBesidePanel(root)();
  assert.equal(attributes.get(DOCKED_ATTRIBUTE), "earlier");
});

test("the panel is modal on narrow screens and docks the page on wide ones, in one effect with its cleanup", () => {
  assert.equal(ASSISTANT_MODAL_QUERY, "(max-width: 959px)");
  assert.equal(DOCKED_ATTRIBUTE, "data-assistant-docked");
  assert.match(CHAT, /useSyncExternalStore\(subscribeToModalWidth, readModalWidth, readModalWidthOnServer\)/);
  assert.match(CHAT, /window\.matchMedia\(ASSISTANT_MODAL_QUERY\)/);
  assert.match(CHAT, /const isModal = isOpen && narrowScreen;/);
  // One effect: open and the media query are its keys; its cleanup restores the page on close, Escape, a route
  // change, unmount and a resize across the width.
  assert.match(CHAT, /if \(!isOpen \|\| !shell\) \{\s*return;\s*\}\s*return isModal \? inertBackground\(shell\) : dockPageBesidePanel\(document\.documentElement\);\s*\}, \[isOpen, isModal\]\);/);
  // A route change closes a modal panel.
  assert.match(CHAT, /if \(shownPathname !== pathname\) \{\s*setShownPathname\(pathname\);\s*if \(isModal\) \{\s*setIsOpen\(false\);\s*\}\s*\}/);
  // While modal, Tab and Shift+Tab wrap inside the panel.
  assert.match(CHAT, /if \(event\.key !== "Tab" \|\| !isModal \|\| !panel\) \{/);
  assert.match(CHAT, /if \(event\.shiftKey && document\.activeElement === first\) \{\s*event\.preventDefault\(\);\s*last\.focus\(\);/);
  assert.match(CHAT, /else if \(!event\.shiftKey && document\.activeElement === last\) \{\s*event\.preventDefault\(\);\s*first\.focus\(\);/);
  // The dock pads the page by the panel's width on wide screens: the panel's widest value equals the dock's, and from
  // 960 px the panel is at that width.
  const panel = CSS.match(/\.assistant-panel \{\n {2}min-width: 0;\n {2}width: clamp\(320px, calc\(100vw - (\d+)px\), (\d+)px\);/);
  assert.ok(panel, "the panel's width rule");
  const dock = CSS.match(/:root\[data-assistant-docked="true"\] body \{\n {2}padding-right: calc\((\d+)px \+ max\(24px, env\(safe-area-inset-right\)\) \+ 16px\);/);
  assert.ok(dock, "the dock rule");
  assert.equal(dock[1], panel[2]);
  assert.ok(960 - Number(panel[1]) >= Number(panel[2]));
  assert.match(CSS, /\.assistant-shell \{\n {2}position: fixed;\n {2}right: max\(24px, env\(safe-area-inset-right\)\);/);
  // Phones: the open panel fills the screen inside the safe areas, with a 16 px field.
  assert.match(CSS, /@media \(max-width: 640px\) \{[\s\S]*\.assistant-compose textarea \{\n {4}font-size: 16px;\n {2}\}/);
});

test("the root layout keeps the theme script and the reporter and declares a zoomable viewport", () => {
  assert.match(LAYOUT, /<WebVitalsReporter \/>/);
  assert.match(LAYOUT, /localStorage\.getItem\('qcai-theme'\)/);
  const viewport = LAYOUT.match(/export const viewport: Viewport = \{([\s\S]*?)\n\};/);
  assert.ok(viewport, "export const viewport");
  assert.match(viewport[1], /width: "device-width",/);
  assert.match(viewport[1], /initialScale: 1,/);
  assert.match(viewport[1], /interactiveWidget: "resizes-content",/);
  assert.doesNotMatch(viewport[1], /maximumScale|userScalable/);
  assert.doesNotMatch(LAYOUT, /maximum-scale|user-scalable/);
});

test("the skip link stands above the sticky header and reads in both themes", () => {
  const skip = CSS.match(/\.skip-link \{([^}]*)\}/);
  const header = CSS.match(/\.site-header \{([^}]*)\}/);
  assert.ok(skip && header);
  const z = (body: string) => Number(body.match(/z-index: (\d+);/)?.[1]);
  const shell = CSS.match(/\.assistant-shell \{([^}]*)\}/);
  assert.ok(shell);
  assert.ok(z(skip[1]) > z(header[1]) && z(skip[1]) > z(shell[1]), "the skip link is above the header and the tutor");
  assert.match(CSS, /:root\[data-theme="light"\] \.skip-link \{\n {2}background: #ffffff;\n {2}color: var\(--ink\);\n\}/);
});
