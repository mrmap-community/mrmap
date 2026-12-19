import fs from "node:fs";
import path from "node:path";

// The revision stamp of an acceptance run (#1694, AC 1).
//
// The bundle under test carries its build revision in the app shell (the
// MRMAP_BUILD_REVISION build arg of nginx.Dockerfile, surfaced by
// appVersion.ts); a report of the run has to name the *same* revision plus the
// test revision the seed stamped into the database, or a green run cannot be
// tied back to a commit. Both come from the environment of the runner, which
// README.md pins; anything missing is reported as "unknown" instead of being
// guessed — a report which silently invents a revision is worse than one that
// admits it does not know.
//
// The values are plain identifiers (git SHAs, project names, URLs), never
// credentials; the write below still lands them inside `.output/` *before*
// protectArtifacts scans, so the redaction pass of #1688 is the second net.

export const UNKNOWN = "unknown";

const clean = (value: string | undefined) => {
  const trimmed = value?.trim();
  return trimmed && trimmed.length > 0 ? trimmed : UNKNOWN;
};

export interface E2EEnvironment {
  /** revision stamped into the seeded database (E2E_TEST_REVISION) */
  testRevision: string;
  /** revision the SPA bundle was built from (MRMAP_BUILD_REVISION) */
  buildRevision: string;
  /** the disposable Compose project this run belongs to */
  project: string;
  /** the nginx edge the run drove */
  baseUrl: string;
}

/** Pure view of the run's identity; deterministic for a given environment. */
export const environmentReport = (env: Record<string, string | undefined>): E2EEnvironment => ({
  testRevision: clean(env.E2E_TEST_REVISION),
  buildRevision: clean(env.MRMAP_BUILD_REVISION),
  project: clean(env.MRMAP_AGENT_PROJECT ?? env.COMPOSE_PROJECT_NAME),
  baseUrl: env.E2E_BASE_URL ?? "http://localhost:18085",
});

export const ENVIRONMENT_FILE = "e2e-environment.json";

/**
 * Write the environment stamp into the artifact directory. Returns the written
 * report. The caller (support/artifactReporter.ts) writes it *before* the
 * scrub pass, so it is scanned like every other artifact.
 */
export const writeEnvironmentReport = (
  dir: string,
  env: Record<string, string | undefined> = process.env,
): E2EEnvironment => {
  const report = environmentReport(env);
  fs.mkdirSync(dir, { recursive: true });
  fs.writeFileSync(path.join(dir, ENVIRONMENT_FILE), JSON.stringify(report, null, 2) + "\n");
  return report;
};
