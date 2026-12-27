import { createRequire } from "node:module";

// The site's modules as a page has them that has just been loaded: what one document knows is gone with it, and there is
// no other way to start again (src/lib/session-change.ts). React and the other packages stay the same ones.
const require = createRequire(import.meta.url);

export function newDocument() {
  for (const file of Object.keys(require.cache)) {
    if (/[\\/]apps[\\/]frontend[\\/]src[\\/]/.test(file)) delete require.cache[file];
  }
}

export function siteModule<Module>(path: string): Module {
  return require(`../src/${path}`) as Module;
}
