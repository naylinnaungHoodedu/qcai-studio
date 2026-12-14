// Phase 11 slice 11-C (plan C8, F15; SC-11C-20): how the open tutor panel shares the screen with the page.
//
// Narrow screens (up to 959 px): the panel is modal. Every sibling of the panel's shell in its parent (the skip link,
// the header, main and the footer) is made inert, so the page behind the panel can be neither focused nor clicked;
// each element's earlier inert value is remembered and restored. Wide screens (960 px and up): the panel stays
// non-modal and the page is docked beside it (globals.css pads the body by the panel's width while the root carries
// data-assistant-docked), so the panel never covers a control that is in the tab order (WCAG 2.4.11). Both helpers
// return a cleanup that restores the page; calling it twice is harmless.

export const ASSISTANT_MODAL_QUERY = "(max-width: 959px)";
export const DOCKED_ATTRIBUTE = "data-assistant-docked";

// Structural types, so the unit tests can pass plain objects; in the page they are the shell element, its siblings
// (HTML elements, which carry inert) and the document element.
type InertElement = { inert?: boolean };
type ShellLike = { parentElement: { children: ArrayLike<unknown> } | null };
type RootLike = {
  getAttribute(name: string): string | null;
  setAttribute(name: string, value: string): void;
  removeAttribute(name: string): void;
};

export function inertBackground(shell: ShellLike): () => void {
  const parent = shell.parentElement;
  if (!parent) {
    return () => undefined;
  }
  const saved: Array<[InertElement, boolean]> = [];
  for (const sibling of Array.from(parent.children) as InertElement[]) {
    if ((sibling as unknown) === shell) {
      continue;
    }
    saved.push([sibling, Boolean(sibling.inert)]);
    sibling.inert = true;
  }
  let restored = false;
  return () => {
    if (restored) {
      return;
    }
    restored = true;
    for (const [element, earlier] of saved) {
      element.inert = earlier;
    }
  };
}

export function dockPageBesidePanel(root: RootLike): () => void {
  const earlier = root.getAttribute(DOCKED_ATTRIBUTE);
  root.setAttribute(DOCKED_ATTRIBUTE, "true");
  let restored = false;
  return () => {
    if (restored) {
      return;
    }
    restored = true;
    if (earlier === null) {
      root.removeAttribute(DOCKED_ATTRIBUTE);
    } else {
      root.setAttribute(DOCKED_ATTRIBUTE, earlier);
    }
  };
}
