import type { Reporter } from "@playwright/test/reporter";

import { OUTPUT_DIR, protectArtifacts } from "./artifacts";
import { writeEnvironmentReport } from "./environment";

// The closing check of the acceptance line (#1688, "Artifact redaction").
//
// A worker-scoped `AfterAll` cannot carry this: it fires after the last
// scenario of the *worker*, before the reporters write `.output/results.json`,
// and an error there is not necessarily red. A reporter's `onEnd` runs once,
// after the whole run and after the artifacts exist — and Playwright turns a
// throw in it into a failed run (`hasReporterErrors()` flips the status from
// passed to failed), which is what makes "no credential leaves the runner" an
// assertion instead of a comment.

class ArtifactGuard implements Reporter {
  onEnd() {
    // Stamp the run identity (#1694 AC 1) *before* the scrub pass, so the
    // stamp is itself scanned like every other artifact. Playwright wiped
    // `.output/` when the run began — writing here, after the run, is the
    // earliest the file can exist and still survive.
    const environment = writeEnvironmentReport(OUTPUT_DIR);
    const { scanned, redacted, storageStates, leaked, dir } = protectArtifacts(OUTPUT_DIR);
    console.log(
      `[e2e] environment: test revision ${environment.testRevision}, ` +
      `build revision ${environment.buildRevision}, project ${environment.project}`,
    );
    console.log(
      `[e2e] artifacts: ${scanned} json file(s) scanned, ${redacted.length} redacted, ` +
      `${storageStates} storage state(s) removed from ${dir}`,
    );
    if (leaked.length > 0) {
      throw new Error(
        `[e2e] credential(s) would leave the runner in ${dir}: ${leaked.join(", ")} — ` +
        "see support/redaction.ts and #1688 'Artifact redaction'",
      );
    }
  }
}

export default ArtifactGuard;
