// Phase 11 slice 11-C (plan C11; PD-111): writes src/lib/accessibility-audits.ts from the newest committed CI record
// under docs/accessibility/audits/ (null when there is none). `--check` writes nothing and exits 1 when the file is not
// what this script would write. A committed record with any problem (checkRecord, checkSource) exits 1.
import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

import { SUMMARY_PATH, summarySource } from "./audit-record.mjs";

const REPO_ROOT = fileURLToPath(new URL("../../../", import.meta.url));
const target = join(REPO_ROOT, SUMMARY_PATH);

try {
  const text = summarySource(REPO_ROOT);
  if (process.argv.includes("--check")) {
    let current = null;
    try {
      current = readFileSync(target, "utf8");
    } catch {
      current = null;
    }
    if (current !== text) {
      console.error(`${SUMMARY_PATH} is not what scripts/build-accessibility-summary.mjs writes; run it.`);
      process.exitCode = 1;
    } else {
      console.log(`${SUMMARY_PATH} is current.`);
    }
  } else {
    writeFileSync(target, text, "utf8");
    console.log(`wrote ${SUMMARY_PATH}`);
  }
} catch (error) {
  console.error(error instanceof Error ? error.message : error);
  process.exitCode = 1;
}
