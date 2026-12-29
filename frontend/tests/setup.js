import { expect, afterEach } from 'vitest';
import { cleanup, configure } from '@testing-library/react';
import * as matchers from "@testing-library/jest-dom/matchers";

expect.extend(matchers);

// The full suite runs under --coverage in one CI job (quality-assurance.yml),
// where the worker executes every spec file at once; data fetches and MUI
// renders can then exceed testing-library's 1s default poll budget even
// though they settle correctly. Widen the wait window globally so those
// load-related flakes stop; assertions still require the element to appear.
configure({ asyncUtilTimeout: 5000 });

afterEach(() => {
  cleanup();
});