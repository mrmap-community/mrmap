import { defineConfig } from '@playwright/test';
import { defineBddProject } from 'playwright-bdd';

// Step discovery of #1691, kept apart from the scenarios of the `bdd` project.
//
// `bddgen` aborts the WHOLE project on the first undefined or ambiguous step,
// so a feature file which demonstrates a broken vocabulary cannot live in
// `features/`: it would make every real run red before it reaches a scenario.
// This config therefore opens a second project over `discovery/features`, which
// `check.mjs` generates one tagged case at a time (`--tags`) and reads the
// native failure of the generator for.
//
// It is not a second execution stack: it is the same generator, the same step
// files and the same fixture module as `playwright.config.ts`, only with the
// deliberately broken cases added and nothing executed. Nothing here runs on
// `npm test` — the entry point is `npm run bdd:discovery`.

export default defineConfig({
  ...defineBddProject({
    name: 'discovery',
    featuresRoot: 'discovery/features',
    features: 'discovery/features/**/*.feature',
    // the shipped vocabulary plus the broken definitions of the cases below:
    // an ambiguity is only an ambiguity when both definitions are loaded
    steps: ['support/fixtures.ts', 'steps/**/*.ts', 'discovery/steps/**/*.ts']
  }),
  outputDir: '.output-discovery',
  // no reporters of the real run: the checker reads the output of the generator,
  // the artifact redaction and the cucumber feed belong to `playwright.config.ts`
  reporter: [['list']],
  fullyParallel: false,
  workers: 1,
  retries: 0
});
