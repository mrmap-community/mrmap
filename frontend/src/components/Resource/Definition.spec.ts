import { describe, expect, it } from "vitest";

import RESOURCES from "./Definition";

interface ListOptions {
  filter?: Record<string, unknown>;
  sparseFieldsets?: { type: string; fields: string[] }[];
}

const listOptionsOf = (name: string): ListOptions | undefined =>
  (RESOURCES.find((resource) => resource.name === name)?.options as { list?: ListOptions } | undefined)?.list;

/**
 * The screens which list the elements of a service offer the map viewer of the element their user
 * clicked beside their rows, and that button opens the service which owns the element. The service is
 * no column of these screens, so the list only answers it when its sparse fieldset names it - without
 * it the button beside the selection has no service to open.
 */
describe("the resource definitions of the screens which offer their selection in the map viewer", () => {
  it.each(["Layer", "FeatureType"])("%s declares its filter and list fields once", (name) => {
    const list = listOptionsOf(name);
    expect(list?.filter).toEqual({ is_update_candidate: false });
    expect(list).not.toHaveProperty("aside");
    const fieldset = list?.sparseFieldsets?.find((fields) => fields.type === name);
    expect(fieldset?.fields).toEqual(expect.arrayContaining(["service", "capabilities_url", "is_active", "is_broken"]));
  });

  it("names the columns of its rows in that fieldset too", () => {
    // the request which answers a page goes out before the grid registered its columns, so the
    // rows of a first visit are only answered when the fieldset names their columns itself
    for (const name of ["Layer", "FeatureType"]) {
      const fields = listOptionsOf(name)?.sparseFieldsets?.find((set) => set.type === name)?.fields;
      expect(fields).toEqual(expect.arrayContaining(["id", "title", "abstract", "string_representation"]));
    }
  });
});

/**
 * The screen of all harvesting schedules is reachable from the menu (#1082), and its rows answer
 * the last and the next run - which the backend only calculates for a request that asks for
 * them. The declared columns of the screen register no column with the grid before the first
 * request, so the fieldset must name them itself.
 */
describe("the resource definition of the schedules screen", () => {
  it("is in the CSW group of the menu", () => {
    const options = RESOURCES.find((resource) => resource.name === "PeriodicHarvestingJob")
      ?.options as { menu?: { group: string; order: number } } | undefined;
    expect(options?.menu).toEqual({ group: "CSW", order: 30 });
  });

  it("asks for the runs of a schedule in its sparse fieldset", () => {
    const fields = listOptionsOf("PeriodicHarvestingJob")?.sparseFieldsets?.find(
      (set) => set.type === "PeriodicHarvestingJob",
    )?.fields;
    expect(fields).toEqual(
      expect.arrayContaining(["last_run_at", "next_run_at", "total_run_count"]),
    );
  });
});
