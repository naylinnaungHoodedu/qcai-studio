// Phase 11 slice 11-C (plan C11; PD-111): writes the dated CI record from the reports of the frontend-browser job's two
// parts. The frontend-browser-record job downloads browser-audit-lab and browser-audit-a11y below one directory and runs
//   node scripts/build-ci-record.mjs --reports <dir> --commit <sha> --checkout <sha> --run-id <id> --run-attempt <n>
//     --result <frontend-browser result> --out <dir>
// It reads only the six report files below --reports, writes <out>/YYYY-MM-DD_<sha7>_ci.json and prints its sha256
// and name. A missing or failed report, or a job result other than success, is printed and exits 1 after the record is
// written, so a red run's record can still be read; such a record is never committed (checkRecord refuses it).
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";

import { buildRecord, collectReports, recordName, serializeRecord, sha256Hex } from "./audit-record.mjs";

function argument(argv, name) {
  const index = argv.indexOf(name);
  if (index < 0 || index + 1 >= argv.length || argv[index + 1].startsWith("--")) {
    throw new Error(`${name} is required.`);
  }
  return argv[index + 1];
}

function main(argv) {
  const { record, problems } = buildRecord(collectReports(argument(argv, "--reports")), {
    commit: argument(argv, "--commit"),
    checkout: argument(argv, "--checkout"),
    run: { id: argument(argv, "--run-id"), attempt: argument(argv, "--run-attempt"), result: argument(argv, "--result") },
  });
  if (!record.date) {
    console.error(`No record is written: ${problems.join("; ")}`);
    return 1;
  }
  const out = argument(argv, "--out");
  const name = recordName(record.date, record.commit);
  const text = serializeRecord(record);
  mkdirSync(out, { recursive: true });
  writeFileSync(join(out, name), text, "utf8");
  console.log(`${sha256Hex(text)}  ${name}`);
  if (problems.length) {
    console.error(`The record has ${problems.length} problem(s); a record with problems is never committed:`);
    for (const problem of problems) {
      console.error(`- ${problem}`);
    }
    return 1;
  }
  return 0;
}

try {
  process.exitCode = main(process.argv.slice(2));
} catch (error) {
  console.error(error instanceof Error ? error.message : error);
  process.exitCode = 2;
}
