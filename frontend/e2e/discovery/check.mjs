#!/usr/bin/env node
// Native step-discovery check of #1691.
//
// What "the vocabulary is sound" means is decided by the generator, not by a
// parser of this script: `bddgen` matches every scenario step against the
// registered step definitions and refuses missing steps, multiple matches and a
// definition whose signature cannot receive what the scenario supplies. So this
// script does not read Gherkin and does not know the grammar — it runs the
// generator once per case and asserts the message the generator itself prints.
//
// One case per invocation, because the generator aborts the whole project on the
// first problem it finds: `--tags` makes each case the only scenario generated.
// `playwright.discovery.config.ts` keeps the broken cases out of the real `bdd`
// project for the same reason.
//
// Run with `npm run bdd:discovery`. It needs neither browsers nor the stack: a
// vocabulary problem is a generation-time fact.

import { spawnSync } from "node:child_process";
import path from "node:path";
import process from "node:process";
import { fileURLToPath } from "node:url";

const HARNESS = path.dirname(fileURLToPath(import.meta.url));
const E2E = path.resolve(HARNESS, "..");
const BDDGEN = path.join(E2E, "node_modules", "playwright-bdd", "dist", "cli", "index.js");
const DISCOVERY_CONFIG = "playwright.discovery.config.ts";
const MAIN_CONFIG = "playwright.config.ts";

/**
 * `fails` cases assert the native message of the generator; `generates` cases
 * assert that the generator sees nothing to complain about, which is how the
 * boundary of discovery itself is pinned.
 */
const CASES = [
  {
    name: "a step with no definition is reported",
    tags: "@discovery:missing-step",
    failsWith: "Missing step definitions",
  },
  {
    name: "two patterns matching one step are reported",
    tags: "@discovery:ambiguous-step",
    failsWith: "Multiple definitions matched scenario step.",
  },
  {
    name: "a pattern registered twice is reported",
    tags: "@discovery:duplicate-step",
    failsWith: "Multiple definitions matched scenario step.",
  },
  {
    name: "a definition which cannot receive a table is reported",
    tags: "@discovery:bad-arity",
    failsWith: "Found step definitions with incorrect arguments",
  },
  {
    // A table is a step argument and not part of the step text, so discovery
    // cannot see its columns: the consuming step validates the shape
    // (`support/dataTable.ts`) and `specs/step-contract.spec.ts` proves it red.
    name: "a malformed table is invisible to discovery, as documented",
    tags: "@discovery:data-table",
    generates: true,
  },
  {
    // The positive control: the vocabulary the scenarios actually run through.
    name: "the shipped vocabulary is complete and unambiguous",
    config: MAIN_CONFIG,
    generates: true,
  },
];

const generate = ({ config = DISCOVERY_CONFIG, tags }) => {
  const args = [BDDGEN, "-c", config];
  if (tags) args.push("--tags", tags);
  const run = spawnSync(process.execPath, args, { cwd: E2E, encoding: "utf8" });
  return {
    code: run.status ?? 1,
    output: `${run.stdout ?? ""}${run.stderr ?? ""}${run.error?.message ?? ""}`,
  };
};

const failures = [];
for (const oneCase of CASES) {
  const { code, output } = generate(oneCase);
  let problem;
  if (oneCase.generates && code !== 0) {
    problem = `expected the generator to accept the case, it exited ${code}`;
  } else if (oneCase.failsWith !== undefined && code === 0) {
    problem = "expected the generator to reject the case, it exited 0";
  } else if (oneCase.failsWith !== undefined && !output.includes(oneCase.failsWith)) {
    problem = `expected the message "${oneCase.failsWith}"`;
  }
  if (problem) failures.push({ ...oneCase, code, output, problem });
  console.log(`${problem ? "FAIL" : "ok  "}  ${oneCase.name}${tagsNote(oneCase)}`);
}

function tagsNote(oneCase) {
  return oneCase.tags ? `  [${oneCase.tags}]` : `  [${oneCase.config ?? DISCOVERY_CONFIG}]`;
}

for (const failure of failures) {
  console.error(`\n--- ${failure.name} ---\n${failure.problem} (exit ${failure.code})\n`);
  console.error(failure.output.trimEnd());
}

if (failures.length) {
  console.error(`\nStep discovery check failed: ${failures.length} of ${CASES.length} cases.`);
  process.exit(1);
}
console.log(`\nStep discovery check passed: ${CASES.length} cases, all native to bddgen.`);
