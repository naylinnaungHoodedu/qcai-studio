import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { CONTRAST_PAIRS } from "../scripts/audit-lib.mjs";

// Phase 11 slice 11-C (plan C8; F5, F6, F7, F9; PD-108): the contrast of the tutor chat, the focus rings, the skip link
// and the builder nodes, computed from globals.css. Plan C10 adds the select field's text (the one pair CONTRAST_PAIRS
// names for the axe gate) and the colours the computed contrast gate changed, on the surfaces it measured. axe reports contrast on gradients and translucent layers as
// incomplete, never as a violation (F9), so this test is the gate for those pairs: text at least 4.5:1, a focus ring or
// an icon at least 3:1. Every surface is composited from the CSS backgrounds down to the page: a gradient is sampled at
// both stops and 50 points between, each sample composited on both ends of the surface below (its darkest and lightest
// samples); a radial tint is counted both where it is and where it is not. The decorative fixed overlays
// (body::before/after, at most 0.34 opacity) are not composited. A pair whose rule or declaration is missing fails, so
// no pair passes vacuously, and a control runs the same code on the base values (main 739bf96) and must fail on each
// pair the plan lists as failing there.

const HERE = dirname(fileURLToPath(import.meta.url));
const CSS = readFileSync(resolve(HERE, "../src/app/globals.css"), "utf8").replace(/\r\n/g, "\n");
const CHAT = readFileSync(resolve(HERE, "../src/components/teaching-assistant-chat.tsx"), "utf8");
const MICROLEARNING = readFileSync(resolve(HERE, "../../api/app/services/microlearning.py"), "utf8");

type RGB = [number, number, number];
type RGBA = [number, number, number, number];
type Theme = "dark" | "light";
type Rule = { media: string | null; selectors: string[]; decls: Map<string, string> };

// ---- CSS reading -------------------------------------------------------------------------------------------------

function parseCss(css: string): Rule[] {
  const text = css.replace(/\/\*[\s\S]*?\*\//g, "");
  const rules: Rule[] = [];
  const media: string[] = [];
  let index = 0;
  while (index < text.length) {
    const open = text.indexOf("{", index);
    const close = text.indexOf("}", index);
    if (close !== -1 && (open === -1 || close < open)) {
      media.pop();
      index = close + 1;
      continue;
    }
    if (open === -1) {
      break;
    }
    const prelude = text.slice(index, open).trim();
    if (prelude.startsWith("@")) {
      media.push(prelude);
      index = open + 1;
      continue;
    }
    const end = text.indexOf("}", open);
    const decls = new Map<string, string>();
    for (const part of text.slice(open + 1, end).split(";")) {
      const colon = part.indexOf(":");
      if (colon > 0) {
        decls.set(part.slice(0, colon).trim(), part.slice(colon + 1).trim().replace(/\s+/g, " "));
      }
    }
    rules.push({ media: media.length ? media.join(" ") : null, selectors: prelude.split(",").map((item) => item.trim()), decls });
    index = end + 1;
  }
  return rules;
}

const LIGHT = ':root[data-theme="light"]';

// The declarations of one selector at the top level, merged in source order; in the light theme the light-theme rule
// for the same selector is merged last (it is more specific).
function declsOf(rules: Rule[], selector: string, theme: Theme): Map<string, string> {
  const merged = new Map<string, string>();
  const names = theme === "light" ? [selector, `${LIGHT} ${selector}`] : [selector];
  for (const name of names) {
    for (const rule of rules) {
      if (rule.media === null && rule.selectors.includes(name)) {
        for (const [key, value] of rule.decls) {
          merged.set(key, value);
        }
      }
    }
  }
  return merged;
}

// The custom properties in force inside the given scopes (each a selector, outermost first).
function tokens(rules: Rule[], theme: Theme, scopes: string[] = []): Map<string, string> {
  const merged = new Map<string, string>();
  const root = declsOf(rules, ":root", "dark");
  assert.ok(root.size, "the :root tokens");
  for (const [key, value] of root) {
    merged.set(key, value);
  }
  if (theme === "light") {
    const light = declsOf(rules, LIGHT, "dark");
    assert.ok(light.size, "the light-theme tokens");
    for (const [key, value] of light) {
      merged.set(key, value);
    }
  }
  // A scope's light-theme rule is merged by declsOf; that is how the chat panel keeps the dark tokens in the light
  // theme, and how its message field and secondary button take the light ones back (DI-51).
  for (const scope of scopes) {
    for (const [key, value] of declsOf(rules, scope, theme)) {
      if (key.startsWith("--")) {
        merged.set(key, value);
      }
    }
  }
  return merged;
}

function resolveVars(value: string, scope: Map<string, string>, depth = 0): string {
  assert.ok(depth < 10, `var() nesting in ${value}`);
  const next = value.replace(/var\((--[a-z0-9-]+)\)/g, (_match, name: string) => {
    const found = scope.get(name);
    assert.ok(found !== undefined, `token ${name} is defined`);
    return found;
  });
  return next === value ? value : resolveVars(next, scope, depth + 1);
}

// The value of every custom property an element computes: the page's own, then those set at each scope inside it. A var()
// is resolved where it is declared, so an alias of the page keeps the page's value inside the chat.
function computedTokens(css: string, theme: Theme, scopes: string[]): Map<string, string> {
  const rules = parseCss(css);
  const page = tokens(rules, theme);
  let computed = new Map([...page].filter(([key]) => key.startsWith("--")).map(([key, value]) => [key, resolveVars(value, page)]));
  for (const scope of scopes) {
    const own = new Map([...declsOf(rules, scope, theme)].filter(([key]) => key.startsWith("--")));
    const inside = new Map([...computed, ...own]);
    computed = new Map([...inside].map(([key, value]) => [key, resolveVars(value, inside)]));
  }
  return computed;
}

function parseColor(raw: string): RGBA | null {
  const value = raw.trim().toLowerCase();
  if (value === "transparent") return [0, 0, 0, 0];
  if (value === "white") return [255, 255, 255, 1];
  if (value === "black") return [0, 0, 0, 1];
  let match = value.match(/^#([0-9a-f]{6})$/);
  if (match) {
    const hex = match[1];
    return [parseInt(hex.slice(0, 2), 16), parseInt(hex.slice(2, 4), 16), parseInt(hex.slice(4, 6), 16), 1];
  }
  match = value.match(/^#([0-9a-f]{3})$/);
  if (match) {
    const [r, g, b] = [...match[1]].map((digit) => parseInt(digit + digit, 16));
    return [r, g, b, 1];
  }
  match = value.match(/^rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)\s*(?:,\s*([\d.]+)\s*)?\)$/);
  if (match) {
    return [Number(match[1]), Number(match[2]), Number(match[3]), match[4] === undefined ? 1 : Number(match[4])];
  }
  return null;
}

function leadingColor(stop: string): RGBA | null {
  const match = stop.trim().match(/^(rgba?\([^)]*\)|#[0-9a-fA-F]{3,6}\b|transparent|white|black)/);
  return match ? parseColor(match[1]) : null;
}

function splitTopLevel(value: string): string[] {
  const parts: string[] = [];
  let depth = 0;
  let current = "";
  for (const char of value) {
    if (char === "(") depth += 1;
    if (char === ")") depth -= 1;
    if (char === "," && depth === 0) {
      parts.push(current.trim());
      current = "";
    } else {
      current += char;
    }
  }
  if (current.trim()) parts.push(current.trim());
  return parts;
}

// ---- colour arithmetic -------------------------------------------------------------------------------------------

function luminance([r, g, b]: RGB): number {
  const linear = (channel: number) => {
    const c = channel / 255;
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * linear(r) + 0.7152 * linear(g) + 0.0722 * linear(b);
}

function ratio(a: RGB, b: RGB): number {
  const [high, low] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (high + 0.05) / (low + 0.05);
}

function over([r, g, b, a]: RGBA, under: RGB): RGB {
  return [r * a + under[0] * (1 - a), g * a + under[1] * (1 - a), b * a + under[2] * (1 - a)];
}

function mix(a: RGBA, b: RGBA, t: number): RGBA {
  return [0, 1, 2, 3].map((index) => a[index] + (b[index] - a[index]) * t) as RGBA;
}

type Surface = RGB[];

function ends(surface: Surface): RGB[] {
  const sorted = [...surface].sort((a, b) => luminance(a) - luminance(b));
  return [sorted[0], sorted[sorted.length - 1]];
}

function gradientSamples(stops: RGBA[]): RGBA[] {
  if (stops.length === 1) return stops;
  const samples: RGBA[] = [];
  for (let step = 0; step <= 51; step += 1) {
    const position = (step / 51) * (stops.length - 1);
    const segment = Math.min(Math.floor(position), stops.length - 2);
    samples.push(mix(stops[segment], stops[segment + 1], position - segment));
  }
  return samples;
}

// Paints a CSS background value (its layers, the first on top) over a surface.
function paint(background: string, under: Surface): Surface {
  let surface = under;
  for (const layer of splitTopLevel(background).reverse()) {
    const gradient = layer.match(/^(linear|radial)-gradient\((.*)\)$/);
    if (!gradient) {
      const color = parseColor(layer);
      assert.ok(color, `a background colour: ${layer}`);
      surface = surface.map((sample) => over(color, sample));
      continue;
    }
    const stops = splitTopLevel(gradient[2]).map(leadingColor).filter((item): item is RGBA => item !== null);
    assert.ok(stops.length >= 2, `gradient stops in ${layer}`);
    if (gradient[1] === "radial") {
      // A tint that fades out: present at its centre, absent at its edge.
      const tint = stops[0];
      surface = [...surface, ...ends(surface).map((sample) => over(tint, sample))];
      continue;
    }
    const bases = ends(surface);
    surface = gradientSamples(stops).flatMap((sample) => bases.map((base) => over(sample, base)));
  }
  return surface;
}

function minimumRatio(foreground: RGBA, surface: Surface): number {
  return Math.min(...surface.map((sample) => ratio(over(foreground, sample), sample)));
}

// ---- the pairs ---------------------------------------------------------------------------------------------------

type PairResult = { ratio: number | null; problem: string | null; need: number };

const CHAT_SCOPE = [".assistant-panel"];
// The panel's two controls with a surface of their own in the light theme.
const FIELD_SCOPE = [...CHAT_SCOPE, ".assistant-panel textarea"];
const DISCARD_SCOPE = [...CHAT_SCOPE, ".assistant-panel .secondary-button"];

function evaluate(css: string, theme: Theme): Map<string, PairResult> {
  const rules = parseCss(css);
  const results = new Map<string, PairResult>();

  const background = (selector: string, under: Surface): Surface => {
    const value = declsOf(rules, selector, theme).get("background");
    assert.ok(value, `a background for ${selector} (${theme})`);
    return paint(value, under);
  };
  // The colour an element shows: the first selector in its chain (itself, then the ancestors it inherits from) that
  // declares one. An inherited colour is computed where it is declared: the page's own never takes the chat's tokens.
  const colorOf = (chain: string[], scope: string[], property = "color"): RGBA | null => {
    for (const selector of chain) {
      const value = declsOf(rules, selector, theme).get(property);
      if (value) {
        return parseColor(resolveVars(value, tokens(rules, theme, selector === "body" ? [] : scope)));
      }
    }
    return null;
  };
  const ringOf = (selector: string, scope: string[]): RGBA | null => {
    const outline = declsOf(rules, selector, theme).get("outline");
    if (!outline || /none/.test(outline)) return null;
    const color = resolveVars(outline, tokens(rules, theme, scope)).match(/solid (.+)$/);
    return color ? parseColor(color[1]) : null;
  };
  const record = (name: string, need: number, foreground: RGBA | null, surface: Surface, missing: string) => {
    results.set(name, foreground
      ? { ratio: minimumRatio(foreground, surface), problem: null, need }
      : { ratio: null, problem: missing, need });
  };

  // Surfaces, from the page down.
  const page = background("body", [[0, 0, 0]]);
  const panel = background(".assistant-panel", page);
  const header = background(".assistant-panel-header", panel);
  const transcript = background(".assistant-transcript-surface", panel);
  const assistantBubble = background(".assistant-bubble", transcript);
  const userBubble = background(".assistant-bubble--user", transcript);
  const errorBubble = background(".assistant-bubble.is-error", transcript);
  const citation = background(".assistant-citation", assistantBubble);
  const compose = background(".assistant-compose", panel);
  const composeBox = background(".assistant-compose-input", compose);
  // The text field: transparent on its box in the dark theme; the light theme's field rule makes it white.
  const fieldBackground = theme === "light" ? declsOf(rules, "textarea", theme).get("background") : declsOf(rules, ".assistant-compose textarea", theme).get("background");
  assert.ok(fieldBackground, "the compose field's background");
  const field = paint(fieldBackground, composeBox);
  const closeButton = background(".assistant-close-button", header);
  const closeHover = background(".assistant-close-button:hover", header);
  const skipLink = background(".skip-link", page);

  const inPanel = [".assistant-panel", "body"];
  record("assistant answer", 4.5, colorOf([".assistant-bubble p", ".assistant-bubble--assistant", ".assistant-bubble", ...inPanel], CHAT_SCOPE), assistantBubble, "no colour for the answer");
  record("citation title", 4.5, colorOf([".assistant-citation strong", ".assistant-citation", ".assistant-bubble", ...inPanel], CHAT_SCOPE), citation, "no colour for the citation title");
  record("citation source line", 4.5, colorOf([".assistant-citation span", ".assistant-citation", ...inPanel], CHAT_SCOPE), citation, "no colour for the source line");
  record("assistant time", 4.5, colorOf([".assistant-bubble-time", ".assistant-bubble", ...inPanel], CHAT_SCOPE), assistantBubble, "no colour for the time");
  record("AI label", 4.5, colorOf([".assistant-ai-label", ".assistant-bubble", ...inPanel], CHAT_SCOPE), assistantBubble, "no colour for the label");
  record("learner message", 4.5, colorOf([".assistant-bubble p", ".assistant-bubble--user", ".assistant-bubble", ...inPanel], CHAT_SCOPE), userBubble, "no colour for the learner's text");
  record("learner time", 4.5, colorOf([".assistant-bubble--user .assistant-bubble-time", ".assistant-bubble-time", ".assistant-bubble--user", ...inPanel], CHAT_SCOPE), userBubble, "no colour for the learner's time");
  record("error text", 4.5, colorOf([".assistant-bubble p", ".assistant-bubble.is-error", ".assistant-bubble", ...inPanel], CHAT_SCOPE), errorBubble, "no colour for the error text");
  record("error time", 4.5, colorOf([".assistant-bubble-time", ".assistant-bubble", ...inPanel], CHAT_SCOPE), errorBubble, "no colour for the error time");
  record("header title", 4.5, colorOf([".assistant-panel-heading strong", ".assistant-panel-heading", ".assistant-panel-title", ".assistant-panel-header", ...inPanel], CHAT_SCOPE), header, "no colour for the title");
  record("status line", 4.5, colorOf([".assistant-status-line", ".assistant-panel-header", ...inPanel], CHAT_SCOPE), header, "no colour for the status line");
  record("close icon", 3, colorOf([".assistant-close-button", ...inPanel], CHAT_SCOPE), closeButton, "no colour for the close icon");
  record("close icon on hover", 3, colorOf([".assistant-close-button:hover", ".assistant-close-button", ...inPanel], CHAT_SCOPE), closeHover, "no colour for the hovered close icon");
  record("footer note", 4.5, colorOf([".assistant-compose-note", ".muted", ".assistant-compose", ...inPanel], CHAT_SCOPE), compose, "no colour for the footer note");
  record("compose error", 4.5, colorOf([".assistant-compose-error", ".assistant-compose", ...inPanel], CHAT_SCOPE), compose, "no colour for the compose error");
  record("compose text", 4.5, colorOf(theme === "light" ? ["textarea"] : [".assistant-compose textarea", "textarea"], FIELD_SCOPE), field, "no colour for the compose text");
  record("placeholder", 4.5, colorOf([".assistant-compose textarea::placeholder"], FIELD_SCOPE), field, "no placeholder rule");
  record("evidence labels", 4.5, colorOf([".assistant-evidence-labels", ".assistant-evidence-panel", ...inPanel], CHAT_SCOPE), assistantBubble, "no colour for the evidence labels");
  record("evidence links", 4.5, colorOf([".assistant-evidence-spans a"], CHAT_SCOPE), assistantBubble, "no colour for the evidence links");
  record("evidence link on hover", 4.5, colorOf([".assistant-evidence-spans a:hover"], CHAT_SCOPE), assistantBubble, "no colour for the hovered evidence link");
  record("conflict notes", 4.5, colorOf([".assistant-evidence-conflicts", ".assistant-evidence-panel", ...inPanel], CHAT_SCOPE), assistantBubble, "no colour for the conflict notes");
  // Focus rings inside the chat: the log's ring on the transcript surface, the close button's on the header, the text
  // field's box ring on the compose surface and on the box, a ring on a citation card and on the bubble.
  const logRing = ringOf(".assistant-transcript:focus-visible", CHAT_SCOPE);
  record("ring: log on the transcript surface", 3, logRing, transcript, "the log has no focus ring");
  const buttonRing = ringOf("button:focus-visible", CHAT_SCOPE);
  record("ring: close button on the header", 3, buttonRing, header, "no button ring");
  const composeRing = ringOf(".assistant-compose-input:focus-within", CHAT_SCOPE);
  record("ring: text field box on the compose surface", 3, composeRing, compose, "the text field's box has no ring");
  record("ring: text field box on the box", 3, composeRing, composeBox, "the text field's box has no ring");
  record("ring: on a citation card", 3, buttonRing, citation, "no button ring");
  record("ring: on the assistant bubble", 3, buttonRing, assistantBubble, "no button ring");
  record("ring: evidence link on the bubble", 3, ringOf(".assistant-evidence-spans a:focus-visible", CHAT_SCOPE), assistantBubble, "no evidence link ring");
  // The page: its ring on the canvas and on a card, and the skip link.
  const pageRing = ringOf("a:focus-visible", []);
  record("ring: page canvas", 3, pageRing, page, "no page ring");
  const card = paint(resolveVars("var(--surface)", tokens(rules, theme)), page);
  record("ring: page card", 3, pageRing, card, "no page ring");
  record("ring: builder slot", 3, ringOf(".builder-slot:focus-visible", []), background(".builder-slot", page), "no builder slot ring");
  record("skip link", 4.5, colorOf([".skip-link", "body"], []), skipLink, "no colour for the skip link");
  // A select field's text (plan C10, SC-11C-25). Its chevron is an image layer, so neither axe nor the axe runner can
  // compute the text's background in the page; the chevron sits in the field's right padding, never under the text.
  // The field is the select rule's colour under its gradient (the light theme's field rule replaces both with its own
  // background), over the page and over a card. CONTRAST_PAIRS names this pair for that one problem.
  const lightField = theme === "light" ? declsOf(rules, `${LIGHT} select`, "dark").get("background") : undefined;
  const select = declsOf(rules, "select", "dark");
  let fieldLayers: string;
  if (lightField) {
    fieldLayers = lightField;
  } else {
    const shorthand = select.get("background");
    const image = select.get("background-image");
    assert.ok(shorthand && image, "the select field's background and image");
    const layers = splitTopLevel(image);
    const chevrons = layers.filter((layer) => layer.startsWith("url("));
    assert.equal(chevrons.length, 1, "one chevron image");
    const position = splitTopLevel(select.get("background-position") ?? "")[layers.indexOf(chevrons[0])] ?? "";
    const size = splitTopLevel(select.get("background-size") ?? "")[layers.indexOf(chevrons[0])] ?? "";
    const offset = position.match(/^right (\d+)px center$/);
    const width = size.match(/^(\d+)px \d+px$/);
    const padding = (select.get("padding-right") ?? "").match(/^(\d+)px$/);
    assert.ok(offset && width && padding && Number(offset[1]) + Number(width[1]) <= Number(padding[1]), "the chevron sits in the right padding");
    fieldLayers = [...layers.filter((layer) => !layer.startsWith("url(")), splitTopLevel(shorthand).at(-1)].join(", ");
  }
  const selectField = [...paint(fieldLayers, page), ...paint(fieldLayers, card)];
  record("select text", 4.5, colorOf(theme === "light" ? [`${LIGHT} select`, "select"] : ["select"], []), selectField, "no colour for the select text");
  // Plan C10 (the computed contrast gate): the colours it changed, on the surfaces where the gate measured them.
  const resolved = (selector: string, under: Surface, scope: string[] = []): Surface => {
    const value = declsOf(rules, selector, theme).get("background");
    assert.ok(value, `a background for ${selector} (${theme})`);
    return paint(resolveVars(value, tokens(rules, theme, scope)), under);
  };
  // The chat's two buttons (DI-51). The send button is an icon on the accent gradient, inside the text field's box: its
  // icon and its edge need 3:1. A hovered or focused one keeps these colours.
  const sendIcon = colorOf([".primary-button"], CHAT_SCOPE);
  const sendButton = resolved(".primary-button", composeBox, CHAT_SCOPE);
  record("send icon", 3, sendIcon, sendButton, "no colour for the send icon");
  record("send button on its box", 3, [...ends(composeBox)[1], 1], sendButton, "no surface under the send button");
  if (theme === "light") {
    // A disabled button is faded as a whole over its box. WCAG asks nothing of an inactive control; the light theme's
    // meets 3:1 all the same. The dark theme's is 2.84:1 (icon) and 2.80:1 (edge), which DI-51 left as it was.
    const opacity = Number(declsOf(rules, ".assistant-panel .primary-button:disabled", theme).get("opacity")
      ?? declsOf(rules, ".primary-button:disabled", theme).get("opacity"));
    assert.ok(sendIcon && opacity > 0 && opacity <= 1, "the disabled send button's opacity");
    const faded = composeBox.flatMap((under) => sendButton.map((sample) => ({
      under,
      button: over([...sample, opacity], under),
      icon: over([...over(sendIcon, sample), opacity], under),
    })));
    const lowest = (pairs: number[]) => ({ ratio: Math.min(...pairs), problem: null, need: 3 });
    results.set("disabled send icon", lowest(faded.map(({ icon, button }) => ratio(icon, button))));
    results.set("disabled send button on its box", lowest(faded.map(({ button, under }) => ratio(button, under))));
  }
  const discardText = colorOf([".secondary-button"], DISCARD_SCOPE);
  record("discard button text", 4.5, discardText, resolved(".secondary-button", compose, DISCARD_SCOPE), "no colour for the discard button");
  record("discard button text on hover", 4.5, discardText, resolved(".secondary-button:hover", compose, DISCARD_SCOPE), "no colour for the discard button");
  const hero = background(".hero", page);
  record("primary button text", 4.5, colorOf([".primary-button"], []), resolved(".primary-button", page), "no colour for the primary button");
  record("hero text on the hero", 4.5, colorOf([".hero-text", "body"], []), hero, "no colour for the hero text");
  record("breadcrumb link on the hero", 4.5, colorOf([".breadcrumb-list a"], []), hero, "no colour for the breadcrumb link");
  record("eyebrow on the hero", 4.5, colorOf([".eyebrow"], []), hero, "no colour for the eyebrow");
  record("eyebrow on the emphasis card", 4.5, colorOf([".eyebrow"], []), background(".emphasis-card", hero), "no colour for the eyebrow");
  record("muted text on the emphasis card", 4.5, colorOf([".muted"], []), background(".emphasis-card", hero), "no colour for muted text");
  // A button does not inherit the page's text colour: the scenario card names its own.
  record("builder scenario card text", 4.5, colorOf([".builder-scenario-card"], []), background(".builder-scenario-card", card), "the scenario card names no text colour");
  // The arena's name field keeps the shared field background (its own white one held the dark theme's light text).
  const fieldRule = 'input:not([type="range"])';
  const arenaField = declsOf(rules, ".arena-name-field input", theme).get("background")
    ?? (theme === "light" ? declsOf(rules, `${LIGHT} ${fieldRule}`, "dark").get("background") : undefined)
    ?? declsOf(rules, fieldRule, "dark").get("background");
  assert.ok(arenaField, "a background for the arena name field");
  record("arena name field text", 4.5, colorOf(theme === "light" ? [`${LIGHT} ${fieldRule}`, fieldRule] : [fieldRule], []), paint(arenaField, card), "no colour for the field text");
  // Surfaces that stayed dark in the light theme under its dark ink, with the page's text colour.
  const ink = colorOf(["body"], []);
  for (const selector of [".academy-subject-card", ".academy-simulation-card", ".simulation-sidebar-link", ".simulation-nav-link", ".activity-bar-card"]) {
    record(`page text on ${selector}`, 4.5, ink, background(selector, page), "no page text colour");
  }
  // Pills, badges and labels whose text was set for the dark theme.
  record("score pill", 4.5, colorOf([".score-pill"], []), background(".score-pill", card), "no colour for the score pill");
  record("audit badge", 4.5, colorOf([".audit-badge"], []), background(".audit-badge", card), "no colour for the audit badge");
  record("module card number", 4.5, colorOf([".module-card-number"], []), background(".module-card-number", card), "no colour for the module number");
  record("account form label", 4.5, colorOf([".account-form label span"], []), card, "no colour for the form label");
  record("lab status note", 4.5, colorOf([".simulation-status-copy"], []), background(".simulation-status-copy", card), "no colour for the status note");
  record("muted text on the error banner", 4.5, colorOf([".panel p"], []), background(".error-banner", hero), "no colour for panel text");
  record("muted text on the success banner", 4.5, colorOf([".panel p"], []), background(".success-banner", hero), "no colour for panel text");
  return results;
}

function failures(results: Map<string, PairResult>, theme: Theme): string[] {
  return [...results].filter(([, result]) => result.ratio === null || result.ratio < result.need)
    .map(([name, result]) => `${theme} ${name}: ${result.ratio === null ? result.problem : result.ratio.toFixed(2)} (needs ${result.need})`);
}

test("every computed pair (chat, rings, skip link, select field, the plan C10 colours) meets its contrast in both themes", () => {
  for (const theme of ["dark", "light"] as Theme[]) {
    const results = evaluate(CSS, theme);
    assert.ok(results.size >= 30, `${theme}: every pair is computed`);
    assert.deepEqual(failures(results, theme), []);
  }
});

// The base values (main 739bf96), restored into the current CSS by replacing each changed declaration. Every
// replacement must apply exactly once, so the control stays tied to the CSS it controls.
const BASE_REPLACEMENTS: Array<[string, string]> = [
  // The chat panel had no light-theme tokens of its own (DI-51).
  [`${LIGHT} .assistant-panel {\n`, `${LIGHT} .assistant-panel-removed {\n`],
  ["  --focus-ring: #1bd4ff;\n", "  --focus-ring: rgba(15, 118, 110, 0.42);\n"],
  ["  --focus-ring: #0a6f8f;\n", "  --focus-ring: rgba(11, 143, 184, 0.45);\n"],
  ["  --accent: #0a6f8f;\n", "  --accent: #0b8fb8;\n"],
  ["  outline: 3px solid var(--focus-ring);\n  outline-offset: 3px;\n", "  outline: 3px solid rgba(15, 118, 110, 0.42);\n  outline-offset: 3px;\n"],
  ["  outline: 3px solid var(--focus-ring);\n  outline-offset: 4px;\n", "  outline: 3px solid rgba(15, 118, 110, 0.42);\n  outline-offset: 4px;\n"],
  ["  color: var(--chat-ink);\n  --focus-ring: var(--chat-ring);\n", ""],
  [".assistant-citation span,\n.assistant-bubble-time {\n  color: var(--chat-muted);\n}", ".assistant-citation span,\n.assistant-bubble-time {\n  color: var(--muted);\n}"],
  [".assistant-bubble--user .assistant-bubble-time {\n  color: #ffffff;\n}", ""],
  ["  font-weight: 600;\n  color: var(--chat-muted);\n", "  font-weight: 600;\n  color: var(--muted);\n"],
  ["  font-size: 0.88rem;\n  color: var(--chat-muted);\n", "  font-size: 0.88rem;\n"],
  [".assistant-close-button:hover {\n  color: var(--chat-ink);", ".assistant-close-button:hover {\n  color: var(--ink);"],
  ["  outline: 2px solid var(--focus-ring);\n  outline-offset: 2px;\n", ""],
  [".assistant-transcript:focus-visible {\n  outline: 2px solid var(--focus-ring);\n  outline-offset: 4px;\n}", ""],
  [`${LIGHT} .skip-link {\n  background: #ffffff;\n  color: var(--ink);\n}`, ""],
  [".assistant-compose textarea::placeholder {\n  color: var(--muted);\n  opacity: 1;\n}", ""],
];

// The pairs the plan measured as failing on the base (F5, F6, F7), per theme.
const BASE_FAILING: Record<Theme, string[]> = {
  dark: [
    "learner time",
    "ring: log on the transcript surface",
    "ring: close button on the header",
    "ring: text field box on the compose surface",
    "ring: page canvas",
    "ring: page card",
    "ring: builder slot",
    "placeholder",
  ],
  light: [
    "assistant answer",
    "citation title",
    "citation source line",
    "assistant time",
    "AI label",
    "learner time",
    "error text",
    "error time",
    "header title",
    "close icon on hover",
    "footer note",
    "ring: log on the transcript surface",
    "ring: close button on the header",
    "ring: text field box on the compose surface",
    "ring: page canvas",
    "ring: page card",
    "ring: builder slot",
    "skip link",
    "placeholder",
  ],
};

test("the control: the same code on the base values fails on every pair the plan lists", () => {
  let base = CSS;
  for (const [current, previous] of BASE_REPLACEMENTS) {
    assert.equal(base.split(current).length - 1, 1, `the current CSS holds exactly one: ${JSON.stringify(current.slice(0, 60))}`);
    base = base.replace(current, previous);
  }
  for (const theme of ["dark", "light"] as Theme[]) {
    const failed = failures(evaluate(base, theme), theme);
    for (const name of BASE_FAILING[theme]) {
      assert.ok(failed.some((line) => line.startsWith(`${theme} ${name}: `)), `${theme} ${name} fails on the base values`);
    }
  }
});

test("every named pair the axe gate uses is computed here, for the one problem it covers", () => {
  assert.ok(CONTRAST_PAIRS.length >= 1);
  for (const theme of ["dark", "light"] as Theme[]) {
    const results = evaluate(CSS, theme);
    for (const pair of CONTRAST_PAIRS) {
      const result = results.get(pair.name);
      assert.ok(result && result.ratio !== null && result.ratio >= result.need, `${theme} ${pair.name}`);
      assert.ok(Array.isArray(pair.problems) && pair.problems.length >= 1, `${pair.name} lists the problems it covers`);
    }
  }
});

test("a pair whose rule is missing fails rather than passing", () => {
  const without = CSS.replace(".assistant-ai-label {", ".assistant-ai-label-removed {");
  const results = evaluate(without, "dark");
  // The label then inherits the bubble's and panel's chain: the test reads that colour, it does not skip the pair.
  assert.ok(results.get("AI label"));
  const noLogRing = evaluate(CSS.replace(".assistant-transcript:focus-visible {", ".assistant-transcript-removed:focus-visible {"), "dark");
  assert.equal(noLogRing.get("ring: log on the transcript surface")?.ratio, null);
  assert.ok(failures(noLogRing, "dark").some((line) => line.startsWith("dark ring: log on the transcript surface:")));
  assert.throws(() => evaluate(CSS.replace(".assistant-bubble {", ".assistant-bubble-removed {"), "dark"), /a background for \.assistant-bubble/);
});

test("the chat tokens are theme-independent and no light-theme block redefines them", () => {
  const rules = parseCss(CSS);
  for (const rule of rules.filter((item) => item.selectors.some((selector) => selector.includes('data-theme="light"')))) {
    for (const key of rule.decls.keys()) {
      assert.ok(!["--chat-ink", "--chat-muted", "--chat-ring"].includes(key), `${rule.selectors.join(", ")} redefines ${key}`);
    }
  }
  const root = declsOf(rules, ":root", "dark");
  assert.equal(root.get("--chat-ink"), "#f2f7ff");
  assert.equal(root.get("--chat-muted"), "#95acd1");
  assert.equal(root.get("--chat-ring"), "#1bd4ff");
});

test("in the light theme the chat panel keeps the dark theme's tokens, and its white controls the light theme's (DI-51)", () => {
  const page = { dark: computedTokens(CSS, "dark", []), light: computedTokens(CSS, "light", []) };
  const changed = [...page.dark].filter(([key, value]) => page.light.get(key) !== value).map(([key]) => key);
  assert.ok(changed.length >= 15 && ["--ink", "--muted", "--accent", "--text-muted"].every((key) => changed.includes(key)));
  // The whole panel, so a rule added to the chat later cannot take a light value by mistake.
  assert.deepEqual([...computedTokens(CSS, "light", CHAT_SCOPE)].sort(), [...computedTokens(CSS, "dark", CHAT_SCOPE)].sort());
  // The two controls with a white surface: every token that their light-theme rules, or the placeholder, use.
  const rules = parseCss(CSS);
  for (const [scope, selectors] of [
    [FIELD_SCOPE, ["textarea", ".assistant-compose textarea::placeholder"]],
    [DISCARD_SCOPE, [".secondary-button", ".secondary-button:hover"]],
  ] as Array<[string[], string[]]>) {
    const control = computedTokens(CSS, "light", scope);
    const used = new Set(selectors.flatMap((selector) =>
      [...declsOf(rules, selector, "light").values()].flatMap((value) => value.match(/--[a-z0-9-]+(?=\))/g) ?? [])));
    assert.ok(used.has("--ink") || used.has("--muted"), scope.join(" "));
    for (const key of used) {
      assert.equal(control.get(key), page.light.get(key), `${scope.at(-1)}: ${key}`);
    }
  }
});

test("without the chat panel's own tokens, a chat rule that uses a shared token fails in the light theme (DI-51)", () => {
  // The two rules that DI-51 names, on the shared tokens they first used: citation sources and message times.
  const shared = CSS.replace(
    ".assistant-citation span,\n.assistant-bubble-time {\n  color: var(--chat-muted);\n}",
    ".assistant-citation span,\n.assistant-bubble-time {\n  color: var(--muted);\n}",
  );
  assert.notEqual(shared, CSS);
  assert.deepEqual(failures(evaluate(shared, "light"), "light"), []);
  const without = shared.replace(`${LIGHT} .assistant-panel {\n`, `${LIGHT} .assistant-panel-removed {\n`);
  assert.notEqual(without, shared);
  const failed = failures(evaluate(without, "light"), "light");
  for (const name of ["citation source line", "assistant time", "evidence labels", "evidence links", "conflict notes"]) {
    assert.ok(failed.some((line) => line.startsWith(`light ${name}: `)), `${name}: ${failed.join("; ")}`);
  }
  // A white control without its own tokens fails too: the panel's ink on white.
  const controls = CSS.replace(`${LIGHT} .assistant-panel textarea,\n${LIGHT} .assistant-panel .secondary-button {`, ".removed {");
  assert.notEqual(controls, CSS);
  assert.deepEqual(failures(evaluate(controls, "light"), "light").map((line) => line.split(":")[0]), [
    "light compose text",
    "light placeholder",
    "light discard button text",
    "light discard button text on hover",
  ]);
});

test("the learner's bubble holds no focusable element (a ring there is 2.66:1)", () => {
  // Bubbles are rendered from one article; only an assistant reply carries citations or an evidence panel (the panel
  // holds the only links), and both are set in one place, on the reply.
  assert.equal(CHAT.split("evidence: response.evidence").length - 1, 1);
  assert.equal(CHAT.split("citations: response.citations").length - 1, 1);
  const reply = CHAT.match(/const assistantBubble: ChatBubble = \{([\s\S]*?)\n\s*\};/);
  assert.ok(reply && /evidence: response\.evidence/.test(reply[1]) && /citations: response\.citations/.test(reply[1]));
  const userBubbles = CHAT.match(/\{[^{}]*role: "user",[^{}]*\}/g) ?? [];
  assert.ok(userBubbles.length >= 1, "the learner's bubble literal");
  for (const literal of userBubbles) {
    assert.doesNotMatch(literal, /evidence|citations|href/);
  }
  const article = CHAT.match(/<article\s+className=\{`assistant-bubble[\s\S]*?<\/article>/);
  assert.ok(article);
  assert.doesNotMatch(article[0], /<a\s|<button|tabIndex/);
});

test("builder nodes keep white text at least 4.5:1 on every node colour the API sends", () => {
  const rules = parseCss(CSS);
  assert.equal(declsOf(rules, ".builder-node", "dark").get("color"), "white");
  const colors = [...MICROLEARNING.matchAll(/"color":\s*"(#[0-9a-fA-F]{6})"/g)].map((match) => match[1]);
  assert.ok(colors.length >= 10, "the node colours in microlearning.py");
  for (const color of colors) {
    const rgba = parseColor(color);
    assert.ok(rgba);
    assert.ok(ratio([255, 255, 255], [rgba[0], rgba[1], rgba[2]]) >= 4.5, `white on ${color}`);
  }
});
