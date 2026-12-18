import fs from "node:fs";
import os from "node:os";
import path from "node:path";

import { test, expect } from "@playwright/test";

import { ENVIRONMENT_FILE, UNKNOWN, environmentReport, writeEnvironmentReport } from "../support/environment";
import { protectArtifacts } from "../support/artifacts";

// The run-identity contract of #1694 (AC 1), in the `contract` project: no
// stack, no login. The report of a green acceptance run must name the revision
// it was executed against — the test revision the seed stamped into the
// database and the build revision the SPA bundle carries — or the result
// cannot be tied back to a commit. Two halves make that a contract:
//
// - the stamp is *complete or honest*: a value nobody exported is "unknown",
//   never an empty string a consumer might read as "the empty revision";
// - the stamp *survives the redaction net* of #1688: the environment file is
//   written before protectArtifacts scans, so if the scrubber ever treated its
//   keys as credential-shaped, the report would lose the very revision the
//   run exists to certify. That is asserted here, not assumed.

const RUN_ENV = {
  E2E_TEST_REVISION: "a".repeat(40),
  MRMAP_BUILD_REVISION: "b".repeat(40),
  MRMAP_AGENT_PROJECT: "mrmap-agent-1694-42",
  E2E_BASE_URL: "http://localhost:19000",
};

test("the report names every revision the runner exported", () => {
  expect(environmentReport(RUN_ENV)).toEqual({
    testRevision: RUN_ENV.E2E_TEST_REVISION,
    buildRevision: RUN_ENV.MRMAP_BUILD_REVISION,
    project: RUN_ENV.MRMAP_AGENT_PROJECT,
    baseUrl: RUN_ENV.E2E_BASE_URL,
  });
});

test("a revision nobody exported is unknown, never empty and never guessed", () => {
  const report = environmentReport({
    E2E_TEST_REVISION: "   ",
    MRMAP_BUILD_REVISION: "",
    COMPOSE_PROJECT_NAME: "mrmap-agent-1694-43",
  });
  expect(report.testRevision).toBe(UNKNOWN);
  expect(report.buildRevision).toBe(UNKNOWN);
  // the Compose project is the fallback identity of the job, so two concurrent
  // jobs never report each other's stack
  expect(report.project).toBe("mrmap-agent-1694-43");
});

test("the report is deterministic for one environment", () => {
  expect(environmentReport(RUN_ENV)).toEqual(environmentReport(RUN_ENV));
});

test("the environment stamp survives the redaction pass it rides with", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "e2e-environment-"));
  try {
    const written = writeEnvironmentReport(dir, RUN_ENV);
    const onDisk = JSON.parse(fs.readFileSync(path.join(dir, ENVIRONMENT_FILE), "utf8"));
    expect(onDisk).toEqual(written);

    const summary = protectArtifacts(dir);
    expect(summary.leaked).toEqual([]);
    // The scrubber must leave the stamp alone — a redacted revision would
    // silently defeat AC 1 of #1694.
    expect(JSON.parse(fs.readFileSync(path.join(dir, ENVIRONMENT_FILE), "utf8"))).toEqual({
      testRevision: RUN_ENV.E2E_TEST_REVISION,
      buildRevision: RUN_ENV.MRMAP_BUILD_REVISION,
      project: RUN_ENV.MRMAP_AGENT_PROJECT,
      baseUrl: RUN_ENV.E2E_BASE_URL,
    });
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});
