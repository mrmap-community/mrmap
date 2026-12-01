import { readdirSync, readFileSync } from "node:fs";
import { dirname } from "node:path";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

import config, { CANONICAL_VERSION_FILE, MRMAP_APP_VERSION, SEMVER_STRICT, testWorkerOptions } from "./vite.config.mjs";

describe("test concurrency (#1619)", () => {
  it("keeps normal Vitest defaults when no limit is supplied", () => {
    expect(testWorkerOptions(undefined)).toEqual({});
  });

  it("limits workers without changing isolation or coverage", () => {
    expect(testWorkerOptions("1")).toEqual({ maxWorkers: 1 });
    expect(testWorkerOptions("2")).toEqual({ maxWorkers: 2 });
    expect(testWorkerOptions("4")).toEqual({ maxWorkers: 4 });
  });

  it("refuses invalid limits instead of silently selecting another mode", () => {
    for (const raw of ["", "0", "-1", "1.5", "auto", "9007199254740992"]) {
      expect(() => testWorkerOptions(raw)).toThrow("MRMAP_TEST_WORKERS");
    }
  });
});

// Regression guard for #941: deep links with 2+ path segments must boot the
// app. The built index.html is served by the SPA fallback for every route, so
// its asset URLs must resolve to the origin root no matter how deep the URL
// path is. With the old relative base "./" a hard navigation to
// /DatasetMetadataRecord/<uuid>/show made the browser fetch
// /DatasetMetadataRecord/<uuid>/assets/index-*.js, the nginx fallback answered
// with index.html (200 text/html) and the app never started.

describe("the vite build base (#941)", () => {

  it("is root-absolute, not relative", () => {
    expect(typeof config.base).toBe("string");
    expect(config.base).toMatch(/^\//);
    expect(config.base.startsWith("./")).toBe(false);
  });

  it("keeps root-absolute asset URLs at the origin root on a deep route", () => {
    const deep = "http://localhost/DatasetMetadataRecord/d9a54f4f-0000-0000-0000-000000000000/show";
    expect(new URL("/assets/index-abc123.js", deep).pathname).toBe("/assets/index-abc123.js");
  });

  it("documents why a relative base breaks exactly those routes", () => {
    // The trap this config must never fall back into: a relative reference
    // resolves against the directory of the current path, so it drifts by the
    // depth of the route - the failure that left users stuck at "Loading...".
    const deep = "http://localhost/DatasetMetadataRecord/d9a54f4f-0000-0000-0000-000000000000/show";
    expect(new URL("./assets/index-abc123.js", deep).pathname)
      .toBe("/DatasetMetadataRecord/d9a54f4f-0000-0000-0000-000000000000/assets/index-abc123.js");
    const one = "http://localhost/Language";
    expect(new URL("./assets/index-abc123.js", one).pathname).toBe("/assets/index-abc123.js");
  });

});

// The shipped bundle must carry no api address (#1873): an absolute host makes
// every first-party request cross-origin for a browser that opened the page
// under another name, and CSP connect-src 'self' of docker/nginx/mrmap.conf
// kills the schema fetch before it leaves the browser. vite reads frontend/.env
// in EVERY mode - a plain `vite build` included, and regardless of the
// environment of the builder - so this file is the one place the rule can be
// re-established by accident. The override lives in .env.development, which
// vite loads in the dev mode only.
describe("no api address for the production bundle (#1873)", () => {
  const API_KEYS = ["VITE_API_SCHEMA", "VITE_API_BASE_URL", "VITE_API_PORT"];

  // dirname(fileURLToPath(..)) and not new URL(name, import.meta.url): vite
  // compiles that second form into an asset reference, which is what the
  // VERSION check below relies on and which answers ENOENT for a dotfile
  const frontendDir = dirname(fileURLToPath(import.meta.url));
  const readFrontendFile = (name) => {
    try {
      return readFileSync(`${frontendDir}/${name}`, "utf8");
    } catch (error) {
      if (error.code === "ENOENT") return undefined;
      throw error;
    }
  };

  const definedIn = (body) => API_KEYS
    .filter((key) => new RegExp(`^\\s*(export\\s+)?${key}\\s*=`, "m").test(body));

  it("keeps the three values out of the all-modes env files", () => {
    for (const name of [".env", ".env.production"]) {
      const body = readFrontendFile(name);
      // absent is the wanted state: vite loads these two in every mode, so a
      // single line here re-pins the shipped bundle to one hostname
      expect(body, `${name} must not exist with an api address`).toBeUndefined();
    }
  });

  it("keeps the dev server override complete in its own mode file", () => {
    // the three of one topology, or none of them: a half set would make
    // apiBaseUrlFrom fall back and the dev server would ask its own origin
    const dev = readFrontendFile(".env.development");
    expect(dev, ".env.development carries the dev server override").toBeDefined();
    expect(definedIn(dev).sort()).toEqual([...API_KEYS].sort());
  });
});

// The public images of frontend/public/ are referenced by name. A name without
// its leading slash is a *relative* reference, so the browser resolves it
// against the directory of the current route: opening the app directly on
// /BackgroundProcess/77687/show requested
// /BackgroundProcess/77687/mrmap_openapi_loading_01.png, the asset rule of
// docker/nginx/mrmap.conf answered that with a real 404, and the beacon of #942
// POSTed an /api/system/error?source=resource report per missing image. On "/"
// the same markup worked, so the defect only showed on deep routes (#1912).
// The rendered half of this guard is src/components/publicImages.spec.tsx.
// The `base` check of #941 above is the same class of failure for the hashed
// bundle: both ask whether a url reaches the origin root from a deep route.
describe("public images are root-absolute (#1912)", () => {
  const srcDir = `${dirname(fileURLToPath(import.meta.url))}/src`;

  const listSourceFiles = (dir) => readdirSync(dir, { withFileTypes: true })
    .flatMap((entry) => entry.isDirectory()
      ? listSourceFiles(`${dir}/${entry.name}`)
      : (/\.tsx?$/.test(entry.name) && !/\.spec\.tsx?$/.test(entry.name)
        ? [`${dir}/${entry.name}`]
        : []));

  const publicImages = readdirSync(`${dirname(fileURLToPath(import.meta.url))}/public`)
    .filter((name) => /\.(?:png|jpe?g|gif|svg|webp)$/i.test(name));

  const escapeRegExp = (value) => value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

  it("knows the images of public/ to check", () => {
    // a scan over an empty list would be green without testing anything
    expect(publicImages.length).toBeGreaterThan(0);
    for (const name of [
      "mr_map.png",
      "mr_map_500.png",
      "mr_map_empty_list.png",
      "mr_map_empty_list_with_filter.png",
      "mrmap_openapi_loading_01.png",
    ]) {
      expect(publicImages, `${name} ships in public/`).toContain(name);
    }
  });

  it("names every public image with its leading slash", () => {
    // `"mr_map.png"` matches — that is the bug; `"/mr_map.png"` cannot, because
    // the leading slash sits between the quote and the name
    const offenders = listSourceFiles(srcDir).flatMap((file) => {
      const body = readFileSync(file, "utf8");
      return publicImages
        .filter((name) => new RegExp(`["'\`]${escapeRegExp(name)}`).test(body))
        .map((name) => `${file}: ${name} is referenced relative to the route`);
    });
    expect(offenders).toEqual([]);
  });
});

describe("the canonical version injection (#1579)", () => {

  it("bakes the canonical VERSION file into the bundle", () => {
    const canonical = readFileSync(CANONICAL_VERSION_FILE, "utf8").trim();
    expect(MRMAP_APP_VERSION).toBe(canonical);
    expect(config.define["import.meta.env.VITE_APP_VERSION"])
      .toBe(JSON.stringify(canonical));
  });

  it("defines the build revision as a string literal", () => {
    const revision = JSON.parse(config.define["import.meta.env.VITE_BUILD_REVISION"]);
    expect(typeof revision).toBe("string");
    // a spec run is no builder: the revision has to read as unstamped
    expect(revision).toBe("dev");
  });

  it("reads the file next to the frontend directory", () => {
    // ../VERSION relative to the config: the repository root on a checkout,
    // /VERSION in the nginx compile image, /opt/mrmap/VERSION in the
    // frontend-tests container. This spec sits beside the config, and under
    // vitest both module URLs are served through the same /@fs/ mapping, so
    // the very same resolution proves the rule.
    const expected = decodeURIComponent(
      new URL("../VERSION", import.meta.url).pathname).replace(/^\/@fs/, "");
    expect(CANONICAL_VERSION_FILE).toBe(expected);
    expect(CANONICAL_VERSION_FILE.endsWith("/VERSION")).toBe(true);
  });

  it("accepts the grammar releases are written in", () => {
    expect(SEMVER_STRICT.test("0.2.0-rc.1+9f8e7d6")).toBe(true);
    expect(SEMVER_STRICT.test("1.0.0-alpha.1")).toBe(true);
  });

  it("refuses versions no build may carry", () => {
    for (const invalid of ["", "v1.2.3", "1.2", "01.2.3", "1.2.3-", "nope"]) {
      expect(SEMVER_STRICT.test(invalid), invalid).toBe(false);
    }
  });

});
