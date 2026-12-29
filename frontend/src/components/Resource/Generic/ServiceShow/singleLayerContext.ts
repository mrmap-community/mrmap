import type { OWSResource } from "../../../../ows-lib/OwsContext/core";

import type { RaRecord } from "react-admin";

import { API_BASE_URL } from "../../../../context/HttpClientContext";
import { dropUnassignedAuthentication } from "../../../../ows-lib/OwsContext/authentication";
import { getUnsupportedReasons, type UnsupportedReason } from "../../../../ows-lib/OwsContext/capabilities";
import { OWSContext } from "../../../../ows-lib/OwsContext/core";
import { type Extent, validExtent } from "../../../MapViewer/utils";
import { getCoverageBounds } from "../Explorer/coverage";

/**
 * The capabilities document which advertises exactly one layer or feature type. The api names it on
 * the element itself and the document is generated out of the registry for every request, so it
 * answers the current state of the element and nothing beside it.
 *
 * A secured service answers this document camouflaged (registry/models/document.py): the operations
 * it advertises point back to this origin, which is the mrmap security proxy. A viewer seeded with
 * it therefore asks the proxy, which authenticates upstream with the stored credentials of the
 * service and applies the spatial rules of the requesting user; the browser never learns them.
 */
/** An element names its document as an absolute url or as a path of this deployment. */
const isDocumentUrl = (value: string): boolean => {
  if (value.startsWith("/")) return true;
  try {
    return ["http:", "https:"].includes(new URL(value).protocol);
  } catch {
    return false;
  }
};

export const elementCapabilitiesUrl = (element?: RaRecord): URL | undefined => {
  const url = element?.capabilitiesUrl;
  if (typeof url !== "string" || !isDocumentUrl(url)) return undefined;
  try {
    // the api answers an absolute url, a deployment answering a relative one still means itself
    return new URL(url, API_BASE_URL);
  } catch {
    return undefined;
  }
};

/** The resources of the tree the appended document brought in, the service root included. */
const ofTree = (feature: OWSResource, treeId: number): boolean => {
  const folder = feature.properties.folder;
  if (folder === undefined) return false;
  const root = `/${treeId}`;
  return folder === root || folder.startsWith(`${root}/`);
};

/** The operations a service node advertises for itself; no rendering request belongs to them. */
const SERVICE_OPERATIONS = new Set(["GetCapabilities", "DescribeFeatureType"]);

/**
 * A group node asks for nothing of its own; only the resources below it are rendered. The document
 * names them apart: a rendering operation — a GetMap or a GetFeature, however it is bound — or the
 * qualified name of a feature type belongs to a resource, while the service and its grouping layers
 * carry nothing but their own document.
 */
export const isResource = (feature: OWSResource): boolean => {
  const name = feature.properties?.name;
  if (typeof name === "string" && name.trim().length > 0) return true;
  return (feature.properties?.offerings ?? []).some(
    (offering) =>
      offering.qualifiedName !== undefined ||
      (offering.operations ?? []).some(
        (operation) => !SERVICE_OPERATIONS.has(operation.code),
      ),
  );
};

/** The records handed to the activation, keyed by the resource the appended document made of them. */
const leafRecords = new WeakMap<OWSResource, RaRecord>();

/** The extent stored for one element, as the [west, south, east, north] the viewer navigates with. */
export const coverageExtent = (element?: RaRecord): Extent | undefined => {
  const bounds = getCoverageBounds(element?.bboxLatLon ?? element?.bbox);
  if (bounds === undefined) return undefined;
  return [bounds.getWest(), bounds.getSouth(), bounds.getEast(), bounds.getNorth()];
};

/**
 * The extent which a document or the api states as four numbers or as a tuple with a stored crs.
 * Document extents are stated in geographic coordinates by the OGC specifications, so the four
 * numbers the parser stored need no crs to be trusted.
 */
const latLonTuple = (bbox: unknown): Extent | undefined => {
  if (!Array.isArray(bbox)) return undefined;
  const corners = bbox.filter(
    (value): value is number => typeof value === "number",
  );
  return validExtent(corners) ? corners : undefined;
};

const WORLD: Extent = [-180, -90, 180, 90];

/**
 * The extent to navigate the preview of one element with: the one stored in the registry, since it
 * is what the harvest and the editors stand for, falling back to the extent the document itself
 * advertises and finally to the world, which every service of every version can answer.
 */
export const advertisedExtent = (resource?: OWSResource): Extent => {
  if (resource === undefined) return WORLD;
  return (
    coverageExtent(leafRecords.get(resource)) ??
    latLonTuple(resource.properties?.bbox) ??
    latLonTuple(resource.bbox) ??
    WORLD
  );
};

/**
 * The activation and the area of interest of exactly one element.
 *
 * A layer or feature type which arrives with a capabilities document is not active: the request
 * building of the viewer asks the *operation* whether it shall be asked, so both are set here and
 * nothing else of the document is touched. The area of interest of the document becomes the extent
 * the element advertises, which is what the map of the preview is zoomed to.
 */
export const activateElement =
  (capabilitiesHref?: string, records?: RaRecord[]) =>
  (context: OWSContext, treeId: number): OWSContext => {
    const resources = context.features.filter(
      (feature) => ofTree(feature, treeId) && isResource(feature),
    );
    if (records) {
      // the id is what element and document name the same thing with — see the key of the provider
      const byId = new Map(records.map((record) => [String(record.id), record]));
      resources.forEach((feature) => {
        const record = byId.get(String(feature.properties.name)) ?? byId.get(String(feature.properties.title));
        if (record) leafRecords.set(feature, record);
      });
    }
    resources.forEach((feature) => {
      feature.properties.active = true;
      feature.properties.offerings?.forEach((offering) =>
        offering.operations?.forEach((operation) => {
          operation.active = true;
        }),
      );
    });
    // The document of the registry advertises the operations of a service it does not secure at
    // their upstream origin, where the session of the requester is neither expected nor understood.
    // Asking them anonymously is the rule of the context, not of the preview.
    if (capabilitiesHref !== undefined) {
      dropUnassignedAuthentication(context, treeId, capabilitiesHref);
    }
    // the extent is a rule of the document, not of the element: what the registry stores about
    // the element outranks what the service states about itself, and the world is what neither
    context.bbox = advertisedExtent(resources[0]);
    return context;
  };

/**
 * The activation of a whole service: every layer or feature type which the appended document
 * advertises is drawn, which is what the card of the service itself shows. No element record is
 * named, so the area of interest is the one stored for the service, falling back to what the
 * document advertises for its first resource and finally to the world.
 */
export const activateService =
  (capabilitiesHref?: string, service?: RaRecord, proxy = false) =>
  (context: OWSContext, treeId: number): OWSContext => {
    const resources = context.features.filter(
      (feature) => ofTree(feature, treeId) && isResource(feature),
    );
    resources.forEach((feature) => {
      feature.properties.active = true;
      feature.properties.offerings?.forEach((offering) =>
        offering.operations?.forEach((operation) => {
          // A proxy with camouflage disabled advertises the original operation endpoints.
          if (proxy && capabilitiesHref && !SERVICE_OPERATIONS.has(operation.code)) {
            const endpoint = new URL(capabilitiesHref);
            endpoint.search = new URL(operation.href).search;
            operation.href = endpoint.href;
          }
          operation.active = true;
        }),
      );
    });
    // the same rule as the activation of one element: operations at their upstream origin are
    // asked anonymously, the session of the browser belongs to this origin alone
    if (capabilitiesHref !== undefined) {
      dropUnassignedAuthentication(context, treeId, capabilitiesHref);
    }
    context.bbox = coverageExtent(service) ?? advertisedExtent(resources[0]);
    return context;
  };

/**
 * Why the elements of an appended document cannot be rendered here, empty when they can. An
 * offering which is not WMS or WFS, an operation offered as POST, a feature type without a GeoJSON
 * answer or without a WGS 84 crs all answer a reason the caller shows instead of an empty map.
 */
export const unsupportedOf = (tree: OWSResource[]): UnsupportedReason[] =>
  tree.filter(isResource).flatMap((feature) => getUnsupportedReasons(feature));
