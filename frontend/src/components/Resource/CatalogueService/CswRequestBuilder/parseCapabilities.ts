/**
 * the parts of a GetCapabilities document the request builder conditions
 * itself on: which operations and bindings are advertised, which values the
 * server answers for its request parameters, and which record properties the
 * catalogue allows to filter on. Absence of an advertisement is answered as
 * unknown, never as support: the builder only refuses what the document
 * positively excludes.
 */

export interface AdvertisedOperation {
  readonly name: string;
  readonly methods: ReadonlySet<"GET" | "POST">;
  /** the values advertised per request parameter name */
  readonly parameters: ReadonlyMap<string, ReadonlySet<string>>;
}

export interface CswCapabilities {
  /** lowercase version strings, e.g. "2.0.2" */
  readonly versions: ReadonlySet<string>;
  readonly operations: ReadonlyMap<string, AdvertisedOperation>;
  /** Filter_Capabilities/Filter_Capabilities constraint values */
  readonly constraintNames: ReadonlySet<string>;
  /** the record properties a filter may name per typeNames profile */
  readonly isoQueryables: ReadonlySet<string>;
  readonly dcQueryables: ReadonlySet<string>;
  readonly additionalQueryables: ReadonlySet<string>;
  readonly xpathQueryablesAllowed: boolean;
  /** Filter_Capabilities spatial operators, e.g. "BBOX" */
  readonly spatialOperators: ReadonlySet<string>;
  /** the CRSs advertised for BBOX envelopes */
  readonly bboxCrs: ReadonlySet<string>;
  readonly maxRecordDefault?: number;
}

const local = (node: Element | Attr): string =>
  node.localName ?? node.nodeName.replace(/^[^:]+:/, "");

const attr = (node: Element, name: string): string | undefined => {
  for (const candidate of node.attributes) {
    if (local(candidate) === name) return candidate.value;
  }
  return undefined;
};

const directChildren = (node: Element, name: string): Element[] =>
  Array.from(node.children).filter((child) => local(child) === name);

/**
 * elements of a name at any depth; servers advertise the record queryables
 * either on `OperationsMetadata` or nested in its `Operation` elements
 */
const descendants = (node: Element, name: string): Element[] =>
  Array.from(node.getElementsByTagName("*")).filter(
    (child) => local(child) === name,
  );

const valueTexts = (node: Element): string[] =>
  directChildren(node, "Value")
    .map((value) => value.textContent?.trim() ?? "")
    .filter((text) => text !== "");

const advertisedMethods = (node: Element): Set<"GET" | "POST"> => {
  const methods = new Set<"GET" | "POST">();
  for (const dcp of directChildren(node, "DCP")) {
    for (const http of directChildren(dcp, "HTTP")) {
      for (const child of Array.from(http.children)) {
        const name = local(child);
        if (name === "Get" || name === "Post") {
          methods.add(name === "Get" ? "GET" : "POST");
        }
      }
    }
  }
  return methods;
};

const advertisedParameters = (node: Element): Map<string, ReadonlySet<string>> => {
  const parameters = new Map<string, ReadonlySet<string>>();
  for (const parameter of directChildren(node, "Parameter")) {
    const name = attr(parameter, "name");
    if (!name) continue;
    const values = valueTexts(parameter);
    // an advertised parameter without values advertises nothing to choose
    if (values.length > 0) parameters.set(name, new Set(values));
  }
  return parameters;
};

const parseOperation = (node: Element): AdvertisedOperation => ({
  name: attr(node, "name") ?? "",
  methods: advertisedMethods(node),
  parameters: advertisedParameters(node),
});

/** the queryable property names of one Section list, split on its commas */
const parseQueryableSection = (node: Element): string[] =>
  valueTexts(node).flatMap((text) =>
    text.split(",").map((name) => name.trim()),
  );

const collectSpatialOperators = (spatial: Element, target: Set<string>): void => {
  for (const operators of directChildren(spatial, "SpatialOperators")) {
    for (const operator of directChildren(operators, "SpatialOperator")) {
      const name = attr(operator, "name");
      if (name) target.add(name);
    }
  }
};

const collectBboxCrs = (spatial: Element, target: Set<string>): void => {
  for (const operands of directChildren(spatial, "GeometryOperands")) {
    for (const operand of directChildren(operands, "GeometryOperand")) {
      // the operand names the geometry types (gml:Envelope...); only a
      // name attribute which advertises a CRS belongs to bboxCrs, the
      // bare element text is an operand and never a CRS
      const crs = attr(operand, "name");
      if (crs) target.add(crs);
    }
  }
};

const parseFilterCapabilities = (
  node: Element,
  capabilities: {
    spatialOperators: Set<string>;
    bboxCrs: Set<string>;
  },
): void => {
  for (const spatial of directChildren(node, "Spatial_Capabilities")) {
    collectSpatialOperators(spatial, capabilities.spatialOperators);
    collectBboxCrs(spatial, capabilities.bboxCrs);
  }
};

/** the mutable accumulation of the OperationsMetadata constraint scan */
interface MetadataAdvertisement {
  readonly constraintNames: Set<string>;
  readonly isoQueryables: Set<string>;
  readonly dcQueryables: Set<string>;
  readonly additionalQueryables: Set<string>;
  readonly spatialOperators: Set<string>;
  readonly bboxCrs: Set<string>;
  xpathQueryablesAllowed: boolean;
  maxRecordDefault?: number;
}

const collectConstraint = (constraint: Element, target: MetadataAdvertisement): void => {
  const constraintName = attr(constraint, "name");
  if (!constraintName) return;
  target.constraintNames.add(constraintName);
  const values = valueTexts(constraint);
  switch (constraintName) {
    case "SupportedISOQueryables":
      parseQueryableSection(constraint).forEach((q) => target.isoQueryables.add(q));
      break;
    case "SupportedDublinCoreQueryables":
      parseQueryableSection(constraint).forEach((q) => target.dcQueryables.add(q));
      break;
    case "AdditionalQueryables":
      parseQueryableSection(constraint).forEach((q) =>
        target.additionalQueryables.add(q),
      );
      break;
    case "XPathQueryables":
      target.xpathQueryablesAllowed = values.some(
        (value) => value.toLowerCase() === "allowed",
      );
      break;
    case "MaxRecordDefault": {
      const parsed = Number(values[0]);
      if (Number.isSafeInteger(parsed) && parsed > 0) {
        target.maxRecordDefault = parsed;
      }
      break;
    }
  }
};

/** the mutable accumulation of the whole document scan */
interface DocumentAdvertisement extends MetadataAdvertisement {
  readonly operations: Map<string, AdvertisedOperation>;
  readonly versions: Set<string>;
}

/**
 * the supported service versions are advertised as the `version`
 * parameter of OperationsMetadata (ows:Parameter name="version"); some
 * servers spell it as a Constraint of the same name
 */
const collectVersions = (section: Element, target: Set<string>): void => {
  for (const name of ["Parameter", "Constraint"]) {
    for (const constraint of directChildren(section, name)) {
      if (attr(constraint, "name") === "version") {
        valueTexts(constraint).forEach((value) =>
          target.add(value.trim().toLowerCase()),
        );
      }
    }
  }
};

const collectOperationsMetadata = (
  section: Element,
  target: DocumentAdvertisement,
): void => {
  for (const operation of directChildren(section, "Operation")) {
    const parsed = parseOperation(operation);
    if (parsed.name) target.operations.set(parsed.name, parsed);
  }
  for (const constraint of descendants(section, "Constraint")) {
    collectConstraint(constraint, target);
  }
  collectVersions(section, target.versions);
};

/**
 * the collector per top level section the builder conditions itself on;
 * a section which is not listed carries nothing the builder asks about
 */
const sectionCollectors = new Map<
  string,
  (section: Element, target: DocumentAdvertisement) => void
>([
  ["OperationsMetadata", collectOperationsMetadata],
  ["Filter_Capabilities", parseFilterCapabilities],
]);

const collectSections = (root: Element, target: DocumentAdvertisement): void => {
  for (const section of Array.from(root.children)) {
    sectionCollectors.get(local(section))?.(section, target);
  }
};

/** the `Capabilities` root of the text or null when it carries none */
const capabilitiesRoot = (xml: string): Element | null => {
  let document: Document;
  try {
    document = new DOMParser().parseFromString(xml, "text/xml");
  } catch {
    return null;
  }
  if (
    document.getElementsByTagName("parsererror").length > 0 ||
    !document.documentElement ||
    local(document.documentElement) !== "Capabilities"
  ) {
    return null;
  }
  return document.documentElement;
};

/**
 * parse a GetCapabilities document; returns null when the text carries no
 * `Capabilities` root, so the caller can tell "no capabilities" apart from a
 * capabilities which advertises nothing
 */
export const parseCapabilities = (
  xml: string | undefined | null,
): CswCapabilities | null => {
  if (!xml || xml.trim() === "") return null;
  const root = capabilitiesRoot(xml);
  if (!root) return null;

  const advertisement: DocumentAdvertisement = {
    operations: new Map<string, AdvertisedOperation>(),
    versions: new Set<string>(),
    constraintNames: new Set<string>(),
    isoQueryables: new Set<string>(),
    dcQueryables: new Set<string>(),
    additionalQueryables: new Set<string>(),
    spatialOperators: new Set<string>(),
    bboxCrs: new Set<string>(),
    xpathQueryablesAllowed: false,
  };
  collectSections(root, advertisement);

  const capabilities: CswCapabilities = {
    versions: advertisement.versions,
    operations: advertisement.operations,
    constraintNames: advertisement.constraintNames,
    isoQueryables: advertisement.isoQueryables,
    dcQueryables: advertisement.dcQueryables,
    additionalQueryables: advertisement.additionalQueryables,
    xpathQueryablesAllowed: advertisement.xpathQueryablesAllowed,
    spatialOperators: advertisement.spatialOperators,
    bboxCrs: advertisement.bboxCrs,
  };
  if (advertisement.maxRecordDefault !== undefined) {
    return { ...capabilities, maxRecordDefault: advertisement.maxRecordDefault };
  }
  return capabilities;
};

/** the advertised values of one request parameter of one operation */
export const advertisedValues = (
  capabilities: CswCapabilities | null,
  operation: string,
  parameter: string,
): ReadonlySet<string> | undefined =>
  capabilities?.operations.get(operation)?.parameters.get(parameter);

/** whether the catalogue advertises the operation on the binding */
export const isAdvertised = (
  capabilities: CswCapabilities | null,
  operation: string,
  method: "GET" | "POST",
): boolean => {
  if (!capabilities) return true;
  const advertised = capabilities.operations.get(operation);
  if (!advertised) return false;
  return advertised.methods.has(method);
};

/**
 * whether a record property may be named in a constraint; without any
 * queryables advertisement nothing may be assumed, so the caller shows an
 * explanation instead of a query
 */
export const isQueryable = (
  capabilities: CswCapabilities | null,
  property: string,
): boolean => {
  if (!capabilities) return false;
  const { isoQueryables, dcQueryables, additionalQueryables } = capabilities;
  if (isoQueryables.size === 0 && dcQueryables.size === 0 && additionalQueryables.size === 0) {
    return false;
  }
  return (
    isoQueryables.has(property) ||
    dcQueryables.has(property) ||
    additionalQueryables.has(property)
  );
};

/** every advertised record property, for the constraint property picker */
export const advertisedQueryables = (
  capabilities: CswCapabilities | null,
): readonly string[] => {
  if (!capabilities) return [];
  return [
    ...new Set([
      ...capabilities.isoQueryables,
      ...capabilities.dcQueryables,
      ...capabilities.additionalQueryables,
    ]),
  ];
};
