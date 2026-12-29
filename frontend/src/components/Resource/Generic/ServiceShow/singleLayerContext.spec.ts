import type { BBox, Polygon } from "geojson";

import type { RaRecord } from "react-admin";

import { describe, expect, it, vi } from "vitest";

vi.mock("../../../../context/HttpClientContext", () => ({
  API_BASE_URL: "https://mrmap.test",
}));

import type {
  OWSResource as PlainResource,
  OWSResourceProperties,
  Offering,
  Operation,
} from "../../../../ows-lib/OwsContext/types";

import {
  OWSContext,
  OWSResource,
} from "../../../../ows-lib/OwsContext/core";
import {
  activateElement,
  activateService,
  advertisedExtent,
  coverageExtent,
  elementCapabilitiesUrl,
  isResource,
  unsupportedOf,
} from "./singleLayerContext";

const UPDATED = "2026-12-18T00:00:00Z";

const WMS_CODE = "http://www.opengis.net/spec/owc/1.0/req/wms";
const WFS_CODE = "http://www.opengis.net/spec/owc-geojson/1.0/req/wfs";

/** the area of a rectangle, stored the way the api stores the extent of an element */
const polygon = (west: number, south: number, east: number, north: number): Polygon => ({
  type: "Polygon",
  coordinates: [
    [
      [west, south],
      [west, north],
      [east, north],
      [east, south],
      [west, south],
    ],
  ],
});

/** a layer the viewer can render: its only WMS offering advertises a GetMap as GET */
const layer = (
  name: string,
  folder: string,
  offerings: Offering[] = [
    {
      code: WMS_CODE,
      operations: [
        {
          code: "GetMap",
          method: "GET",
          href: `https://example.org/wms?REQUEST=GetMap&LAYERS=${name}`,
        },
      ],
    },
  ],
  extra: Partial<OWSResourceProperties> = {},
): PlainResource => ({
  type: "Feature",
  id: name,
  properties: {
    title: `Title of ${name}`,
    name,
    updated: UPDATED,
    folder,
    offerings,
    ...extra,
  },
});

/** the group the layers of one appended document hang below */
const group = (folder: string, title = "service"): PlainResource => ({
  type: "Feature",
  id: `group-${folder}`,
  properties: { title, updated: UPDATED, folder },
});

/** the viewer state the appended document of one service becomes */
const viewerContext = (features: PlainResource[]): OWSContext =>
  new OWSContext("urn:uuid:5a2f1c34-8f6b-4d0a-9b7e-1c2d3e4f5a6b", features);

/** a document with two layers of tree 0 and one layer of tree 1 */
const twoTrees = (): PlainResource[] => [
  group("/0"),
  layer("layer-a", "/0/0"),
  layer("layer-b", "/0/1"),
  group("/1", "other"),
  layer("layer-c", "/1/0"),
];

const resource = (properties: Partial<OWSResourceProperties>, bbox?: number[]): OWSResource =>
  new OWSResource(
    { title: "resource", updated: UPDATED, ...properties },
    "resource",
    bbox as BBox | undefined,
  );

describe("elementCapabilitiesUrl", () => {
  it("takes an absolute url of the api", () => {
    const url = elementCapabilitiesUrl({
      id: 1,
      capabilitiesUrl: "https://geo.example.org/api/registry/wms/1/document",
    });
    expect(url?.toString()).toBe(
      "https://geo.example.org/api/registry/wms/1/document",
    );
  });

  it("reads a relative path as a path of this deployment", () => {
    const url = elementCapabilitiesUrl({
      id: 1,
      capabilitiesUrl: "/api/registry/wms/1/document",
    });
    expect(url?.toString()).toBe("https://mrmap.test/api/registry/wms/1/document");
  });

  it("rejects a path which cannot be resolved against the deployment", () => {
    // starts as a path but names an unusable host, so resolution fails
    expect(
      elementCapabilitiesUrl({ id: 1, capabilitiesUrl: "//portal:bad/wms" }),
    ).toBeUndefined();
  });

  it("rejects a document which is not asked for over http(s)", () => {
    expect(
      elementCapabilitiesUrl({ id: 1, capabilitiesUrl: "ftp://example.org/doc" }),
    ).toBeUndefined();
  });

  it("rejects anything which is neither a url nor a path", () => {
    expect(elementCapabilitiesUrl({ id: 1, capabilitiesUrl: "nonsense" })).toBeUndefined();
    expect(elementCapabilitiesUrl({ id: 1, capabilitiesUrl: 42 })).toBeUndefined();
    expect(elementCapabilitiesUrl({ id: 1 })).toBeUndefined();
    expect(elementCapabilitiesUrl()).toBeUndefined();
  });
});

describe("coverageExtent", () => {
  it("reads the stored extent as west, south, east, north", () => {
    expect(coverageExtent({ id: 1, bboxLatLon: polygon(0, 0, 8, 4) })).toEqual([0, 0, 8, 4]);
  });

  it("prefers the area of the element over its bounding box", () => {
    expect(
      coverageExtent({
        id: 1,
        bboxLatLon: polygon(0, 0, 8, 4),
        bbox: polygon(20, 20, 30, 30),
      }),
    ).toEqual([0, 0, 8, 4]);
  });

  it("falls back to the bounding box", () => {
    expect(coverageExtent({ id: 1, bbox: polygon(1, 2, 3, 4) })).toEqual([1, 2, 3, 4]);
  });

  it("reads a serialized geometry the way the api may answer it", () => {
    expect(coverageExtent({ id: 1, bbox: JSON.stringify(polygon(0, 0, 2, 1)) })).toEqual([
      0, 0, 2, 1,
    ]);
  });

  it("answers nothing for a geometry outside the world or for garbage", () => {
    expect(
      coverageExtent({ id: 1, bboxLatLon: polygon(0, 95, 1, 96) }),
    ).toBeUndefined();
    expect(coverageExtent({ id: 1, bbox: "not json" })).toBeUndefined();
    expect(coverageExtent({ id: 1 })).toBeUndefined();
    expect(coverageExtent()).toBeUndefined();
  });
});

describe("advertisedExtent", () => {
  it("falls back to the world for nothing", () => {
    expect(advertisedExtent(undefined)).toEqual([-180, -90, 180, 90]);
  });

  it("prefers the extent of the record over the ones of the document", () => {
    const context = viewerContext([
      group("/0"),
      layer("layer-a", "/0/0", undefined, { bbox: [1, 2, 3, 4] }),
    ]);
    const leaf = context.features[1];
    activateElement(undefined, [{ id: "layer-a", bboxLatLon: polygon(10, 20, 30, 40) }])(
      context,
      0,
    );
    expect(advertisedExtent(leaf)).toEqual([10, 20, 30, 40]);
    expect(advertisedExtent(resource({ bbox: [1, 2, 3, 4] }, [5, 6, 7, 8]))).toEqual([
      1, 2, 3, 4,
    ]);
  });

  it("falls back from the properties of the resource to its bounding box", () => {
    expect(advertisedExtent(resource({}, [5, 6, 7, 8]))).toEqual([5, 6, 7, 8]);
  });

  it("ignores an extent with values which are not numbers", () => {
    expect(
      advertisedExtent(resource({ bbox: [1, "2", 3, 4] }, [5, 6, 7, 8])),
    ).toEqual([5, 6, 7, 8]);
  });

  it("ignores an extent which is no area and answers the world", () => {
    expect(advertisedExtent(resource({ bbox: [1, 2, 1, 4] }))).toEqual([-180, -90, 180, 90]);
    expect(advertisedExtent(resource({ bbox: [-200, 0, 10, 10] }))).toEqual([
      -180, -90, 180, 90,
    ]);
    expect(advertisedExtent(resource({}))).toEqual([-180, -90, 180, 90]);
  });
});

describe("isResource", () => {
  /** an offering of one code, with the operations the document binds to it */
  const offering = (code: string, operations: Operation[] = []): Offering => ({
    code,
    operations,
  });

  /** a GetMap as the document of a WMS service binds it, GET by default */
  const getMap = (method: Operation["method"] = "GET"): Operation => ({
    code: "GetMap",
    method,
    href: "https://example.org/wms?REQUEST=GetMap",
  });

  it("names the node which is called by name", () => {
    expect(isResource(resource({ name: "layer_a" }))).toBe(true);
  });

  it("names a node which is only called by its qualified name", () => {
    expect(
      isResource(
        resource({ offerings: [{ code: WFS_CODE, qualifiedName: "ns:layer_a" }] }),
      ),
    ).toBe(true);
  });

  it("names the node which asks for a map, however the operation is bound", () => {
    expect(isResource(resource({ offerings: [offering(WMS_CODE, [getMap()])] }))).toBe(true);
    expect(isResource(resource({ offerings: [offering(WMS_CODE, [getMap("POST")])] }))).toBe(
      true,
    );
  });

  it("does not name the service or a group which carries nothing but its document", () => {
    expect(
      isResource(
        resource({
          offerings: [
            offering(WMS_CODE, [
              { code: "GetCapabilities", method: "GET", href: "https://example.org/wms" },
            ]),
            offering(WFS_CODE, [
              {
                code: "DescribeFeatureType",
                method: "GET",
                href: "https://example.org/wfs",
              },
            ]),
          ],
        }),
      ),
    ).toBe(false);
  });

  it("does not name a node without a name, an offering or an operation", () => {
    expect(isResource(resource({}))).toBe(false);
    expect(isResource(resource({ offerings: [offering(WMS_CODE)] }))).toBe(false);
    expect(isResource(resource({ offerings: [offering(WMS_CODE, [])] }))).toBe(false);
  });

  it("does not name a node with a name which is no text or only spaces", () => {
    expect(isResource(resource({ name: "   " }))).toBe(false);
    expect(isResource(resource({ name: 42 }))).toBe(false);
    expect(isResource(resource({ name: null }))).toBe(false);
  });
});

describe("activateElement", () => {
  it("activates the layers of one tree and nothing beside them", () => {
    const context = viewerContext(twoTrees());
    const returned = activateElement(undefined, undefined)(context, 0);
    expect(returned).toBe(context);

    const [groupZero, layerA, layerB, groupOne, layerC] = context.features;
    expect(layerA.properties.active).toBe(true);
    expect(layerB.properties.active).toBe(true);
    expect(groupZero.properties.active).toBeUndefined();
    expect(groupOne.properties.active).toBeUndefined();
    expect(layerC.properties.active).toBeUndefined();

    layerA.properties.offerings?.forEach((offering) =>
      offering.operations?.forEach((operation) => {
        expect(operation.active).toBe(true);
      }),
    );
  });

  it("navigates the preview to the extent the registry stores about the element", () => {
    const context = viewerContext(twoTrees());
    const records: RaRecord[] = [
      { id: "layer-a", bboxLatLon: polygon(0, 0, 8, 4) },
      { id: "layer-b" },
    ];
    activateElement(undefined, records)(context, 0);
    // the first resource of the tree decides the area of interest of the document
    expect(context.bbox).toEqual([0, 0, 8, 4]);
    expect(advertisedExtent(context.features[2])).toEqual([-180, -90, 180, 90]);
  });

  it("finds the record of a layer by its title when no name matches", () => {
    const context = viewerContext([
      group("/0"),
      layer("toponym", "/0/0", undefined, { title: "Wald" }),
    ]);
    activateElement(undefined, [{ id: "Wald", bboxLatLon: polygon(1, 2, 3, 4) }])(context, 0);
    expect(context.bbox).toEqual([1, 2, 3, 4]);
  });

  it("keeps the world when no record belongs to the layers", () => {
    const context = viewerContext(twoTrees());
    activateElement(undefined, [{ id: "someone-else" }])(context, 0);
    expect(context.bbox).toEqual([-180, -90, 180, 90]);
  });

  it("asks the upstream operations of the document anonymously", () => {
    const upstream = "https://upstream.example/wms";
    const proxy = "https://mrmap.test/security/proxy";
    const context = viewerContext([
      group("/0"),
      layer("layer-a", "/0/0", [
        {
          code: WMS_CODE,
          operations: [
            { code: "GetMap", method: "GET", href: upstream, "x-authentication-id": "missing:auth-1" },
            { code: "GetFeatureInfo", method: "GET", href: upstream, "x-authentication-id": "assigned-1" },
            { code: "GetMap", method: "GET", href: proxy, "x-authentication-id": "missing:auth-1" },
          ],
        },
      ]),
      group("/1", "other"),
      layer("layer-c", "/1/0", [
        {
          code: WMS_CODE,
          operations: [
            { code: "GetMap", method: "GET", href: upstream, "x-authentication-id": "missing:auth-1" },
          ],
        },
      ]),
    ]);
    activateElement("https://mrmap.test/api/registry/wms/1/document", undefined)(context, 0);

    const operations = context.features[1].properties.offerings?.[0].operations ?? [];
    // the upstream endpoint of the service: asked the way any other client of it would be
    expect(operations[0]["x-authentication-id"]).toBeUndefined();
    // a user assigned credentials of its own: they are kept
    expect(operations[1]["x-authentication-id"]).toBe("assigned-1");
    // the security proxy of this origin: it expects the session of the requester
    expect(operations[2]["x-authentication-id"]).toBe("missing:auth-1");
    // the other tree is not the document of this element
    expect(
      context.features[3].properties.offerings?.[0].operations?.[0]["x-authentication-id"],
    ).toBe("missing:auth-1");
  });

  it("leaves the assignments alone without the document of the service", () => {
    const context = viewerContext([
      group("/0"),
      layer("layer-a", "/0/0", [
        {
          code: WMS_CODE,
          operations: [
            {
              code: "GetMap",
              method: "GET",
              href: "https://upstream.example/wms",
              "x-authentication-id": "missing:auth-1",
            },
          ],
        },
      ]),
    ]);
    activateElement(undefined, undefined)(context, 0);
    expect(
      context.features[1].properties.offerings?.[0].operations?.[0]["x-authentication-id"],
    ).toBe("missing:auth-1");
  });
});

describe("activateService", () => {
  it("uses the selected proxy for GetMap even when it advertises the original endpoint", () => {
    const context = viewerContext(twoTrees());
    const operation = context.features[1].properties.offerings![0].operations![0];
    const query = new URL(operation.href).search;
    const proxy = "https://mrmap.test/mrmap-proxy/wms/service";
    activateService(proxy + "?REQUEST=GetCapabilities", undefined, true)(context, 0);
    expect(operation.href).toBe(proxy + query);
  });

  it("activates every resource of the service and nothing beside them", () => {
    const context = viewerContext(twoTrees());
    const returned = activateService(undefined, undefined)(context, 0);
    expect(returned).toBe(context);

    const [groupZero, layerA, layerB, groupOne, layerC] = context.features;
    expect(layerA.properties.active).toBe(true);
    expect(layerB.properties.active).toBe(true);
    expect(groupZero.properties.active).toBeUndefined();
    expect(groupOne.properties.active).toBeUndefined();
    expect(layerC.properties.active).toBeUndefined();

    layerB.properties.offerings?.forEach((offering) =>
      offering.operations?.forEach((operation) => {
        expect(operation.active).toBe(true);
      }),
    );
  });

  it("navigates the preview to the area the registry stores for the service", () => {
    const context = viewerContext(twoTrees());
    activateService(undefined, {
      id: "srv-1",
      bboxLatLon: polygon(0, 0, 8, 4),
    })(context, 0);
    // the service stands for all of its layers: no element record is asked
    expect(context.bbox).toEqual([0, 0, 8, 4]);
  });

  it("falls back to the extent the document advertises for its first resource", () => {
    const context = viewerContext([
      group("/0"),
      layer("layer-a", "/0/0", undefined, { bbox: [1, 2, 3, 4] }),
      layer("layer-b", "/0/1", undefined, { bbox: [5, 6, 7, 8] }),
    ]);
    activateService(undefined, { id: "srv-1" })(context, 0);
    expect(context.bbox).toEqual([1, 2, 3, 4]);
  });

  it("keeps the world when neither the service nor its resources state an area", () => {
    const context = viewerContext(twoTrees());
    activateService(undefined, { id: "srv-1" })(context, 0);
    expect(context.bbox).toEqual([-180, -90, 180, 90]);
  });

  it("asks the upstream operations of the document anonymously", () => {
    const upstream = "https://upstream.example/wms";
    const proxy = "https://mrmap.test/security/proxy";
    const context = viewerContext([
      group("/0"),
      layer("layer-a", "/0/0", [
        {
          code: WMS_CODE,
          operations: [
            { code: "GetMap", method: "GET", href: upstream, "x-authentication-id": "missing:auth-1" },
            { code: "GetFeatureInfo", method: "GET", href: upstream, "x-authentication-id": "assigned-1" },
            { code: "GetMap", method: "GET", href: proxy, "x-authentication-id": "missing:auth-1" },
          ],
        },
      ]),
      group("/1", "other"),
      layer("layer-c", "/1/0", [
        {
          code: WMS_CODE,
          operations: [
            { code: "GetMap", method: "GET", href: upstream, "x-authentication-id": "missing:auth-1" },
          ],
        },
      ]),
    ]);
    activateService("https://mrmap.test/api/registry/wms/1/document", undefined)(
      context,
      0,
    );

    const operations = context.features[1].properties.offerings?.[0].operations ?? [];
    // the upstream endpoint of the service: asked the way any other client of it would be
    expect(operations[0]["x-authentication-id"]).toBeUndefined();
    // a user assigned credentials of its own: they are kept
    expect(operations[1]["x-authentication-id"]).toBe("assigned-1");
    // the security proxy of this origin: it expects the session of the requester
    expect(operations[2]["x-authentication-id"]).toBe("missing:auth-1");
    // the other tree is not the document of this service
    expect(
      context.features[3].properties.offerings?.[0].operations?.[0]["x-authentication-id"],
    ).toBe("missing:auth-1");
  });

  it("leaves the assignments alone without the document of the service", () => {
    const context = viewerContext([
      group("/0"),
      layer("layer-a", "/0/0", [
        {
          code: WMS_CODE,
          operations: [
            {
              code: "GetMap",
              method: "GET",
              href: "https://upstream.example/wms",
              "x-authentication-id": "missing:auth-1",
            },
          ],
        },
      ]),
    ]);
    activateService(undefined, undefined)(context, 0);
    expect(
      context.features[1].properties.offerings?.[0].operations?.[0]["x-authentication-id"],
    ).toBe("missing:auth-1");
  });
});

describe("elementCapabilitiesUrl", () => {
  it("resolves the capabilities path of an element against this deployment", () => {
    expect(
      elementCapabilitiesUrl({
        id: "el1",
        capabilitiesUrl: "/api/layer/el1/capabilities",
      })?.href,
    ).toBe("https://mrmap.test/api/layer/el1/capabilities");
    expect(
      elementCapabilitiesUrl({
        id: "el1",
        capabilitiesUrl: "https://upstream.example/capabilities",
      })?.href,
    ).toBe("https://upstream.example/capabilities");
  });

  it("answers nothing when the element names no capabilities document", () => {
    expect(elementCapabilitiesUrl(undefined)).toBeUndefined();
    expect(elementCapabilitiesUrl({ id: "el1" })).toBeUndefined();
    expect(
      elementCapabilitiesUrl({ id: "el1", capabilitiesUrl: "ftp://example.org/x" }),
    ).toBeUndefined();
  });
});

describe("unsupportedOf", () => {
  it("answers nothing for layers the viewer can render", () => {
    expect(unsupportedOf(viewerContext(twoTrees()).features)).toEqual([]);
  });

  it("names the GetMap which is not offered as GET", () => {
    const context = viewerContext([
      group("/0"),
      layer("posted", "/0/0", [
        { code: WMS_CODE, operations: [{ code: "GetMap", method: "POST", href: "https://example.org/wms" }] },
      ]),
    ]);
    expect(unsupportedOf(context.features)).toEqual([
      { kind: "method", code: "GetMap", method: "POST" },
    ]);
  });

  it("names an offering the viewer does not know", () => {
    const context = viewerContext([
      group("/0"),
      layer("wcs", "/0/0", [{ code: "http://example.org/wcs", operations: [] }]),
    ]);
    expect(unsupportedOf(context.features)).toEqual([
      { kind: "offering", code: "http://example.org/wcs" },
    ]);
  });

  it("names the GeoJSON format or the WGS 84 crs a feature type lacks", () => {
    const withoutFormat = viewerContext([
      group("/0"),
      layer("gml", "/0/0", [
        {
          code: WFS_CODE,
          operations: [
            { code: "GetFeature", method: "GET", href: "https://example.org/wfs", type: "application/gml+xml" },
          ],
          outputFormats: ["application/gml+xml"],
          defaultCrs: "EPSG:4326",
        },
      ]),
    ]);
    expect(unsupportedOf(withoutFormat.features)).toEqual([
      { kind: "format", code: "GetFeature" },
    ]);

    const withoutCrs = viewerContext([
      group("/0"),
      layer("projected", "/0/0", [
        {
          code: WFS_CODE,
          operations: [
            { code: "GetFeature", method: "GET", href: "https://example.org/wfs" },
          ],
          outputFormats: ["application/json"],
          defaultCrs: "EPSG:25832",
        },
      ]),
    ]);
    expect(unsupportedOf(withoutCrs.features)).toEqual([
      { kind: "crs", code: "GetFeature" },
    ]);
  });
});