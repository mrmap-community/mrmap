import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import CswRequestBuilder from "./CswRequestBuilder";

// the component only reads useTranslate; the identity translation lets the
// specs assert on the stable key of every label the catalogs resolve
vi.mock("react-admin", () => ({
  useTranslate: () => (key: string) => key,
}));

const SERVICE_URL = "https://catalog.example.org/csw";

const label = (key: string) => `cswRequestBuilder.${key}`;

const parameter = (name: string, ...values: string[]) =>
  `<ows:Parameter name="${name}">${values
    .map((value) => `<ows:Value>${value}</ows:Value>`)
    .join("")}</ows:Parameter>`;

const operation = (name: string, parameters: string) => `
  <ows:Operation name="${name}">
    <ows:DCP><ows:HTTP>
      <ows:Get xlink:href="${SERVICE_URL}"/>
      <ows:Post xlink:href="${SERVICE_URL}"/>
    </ows:HTTP></ows:DCP>
    ${parameters}
  </ows:Operation>`;

/** a GetCapabilities which advertises exactly what a test wants to vary */
const capabilities = ({
  queryables = true,
  getDomain = true,
  spatial = true,
  cqlText = false,
}: {
  queryables?: boolean;
  getDomain?: boolean;
  spatial?: boolean;
  cqlText?: boolean;
} = {}) => `<?xml version="1.0" encoding="UTF-8"?>
<csw:Capabilities xmlns:csw="http://www.opengis.net/cat/csw/2.0.2"
    xmlns:ows="http://www.opengis.net/ows/1.1"
    xmlns:ogc="http://www.opengis.net/ogc"
    xmlns:xlink="http://www.w3.org/1999/xlink" version="2.0.2">
  <ows:OperationsMetadata>
    ${parameter("version", "2.0.2")}
    ${operation("GetCapabilities", "")}
    ${operation("DescribeRecord", "")}
    ${operation("GetRecordById", "")}
    ${operation(
      "GetRecords",
      parameter("typeNames", "csw:Record", "gmd:MD_Metadata") +
        parameter("ElementSetName", "brief", "summary", "full") +
        parameter(
          "CONSTRAINTLANGUAGE",
          "FILTER",
          ...(cqlText ? ["CQL_TEXT"] : []),
        ),
    )}
    ${
      getDomain
        ? operation(
            "GetDomain",
            parameter(
              "ParameterName",
              "GetRecords.typeNames",
              "GetRecords.ElementSetName",
            ),
          )
        : ""
    }
    ${
      queryables
        ? '<ows:Constraint name="SupportedDublinCoreQueryables"><ows:Value>dc:title,dc:type,csw:AnyText</ows:Value></ows:Constraint>'
        : ""
    }
  </ows:OperationsMetadata>
  ${
    spatial
      ? `<ogc:Filter_Capabilities><ogc:Spatial_Capabilities>
          <ogc:SpatialOperators><ogc:SpatialOperator name="BBOX"/></ogc:SpatialOperators>
          <ogc:GeometryOperands><ogc:GeometryOperand name="EPSG:4326"/></ogc:GeometryOperands>
        </ogc:Spatial_Capabilities></ogc:Filter_Capabilities>`
      : ""
  }
</csw:Capabilities>`;

const renderBuilder = (capabilitiesXml?: string) =>
  render(
    <CswRequestBuilder
      serviceUrl={SERVICE_URL}
      capabilitiesXml={capabilitiesXml}
    />,
  );

const generated = (): string =>
  document.querySelector("pre")?.textContent ?? "";

const applyPreset = (id: string) =>
  fireEvent.click(
    screen.getByRole("button", { name: label(`presets.${id}`) }),
  );

const choose = (comboboxLabel: string, optionName: string) => {
  fireEvent.mouseDown(screen.getByRole("combobox", { name: comboboxLabel }));
  const listbox = screen.getByRole("listbox");
  fireEvent.click(within(listbox).getByRole("option", { name: optionName }));
};

const PSET_IDS = [
  "getCapabilities",
  "describeRecord",
  "countRecords",
  "allRecords",
  "datasets",
  "services",
  "searchByKeyword",
  "getRecordById",
  "getDomain",
  "custom",
];

describe("CswRequestBuilder", () => {
  it("offers every discovery task as a preset chip", () => {
    renderBuilder(capabilities());
    for (const id of PSET_IDS) {
      expect(
        screen.getByRole("button", { name: label(`presets.${id}`) }),
      ).toBeInTheDocument();
    }
  });

  it("generates the KVP url of the seeded all records preset", () => {
    renderBuilder(capabilities());
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    const url = generated();
    expect(url).toContain(SERVICE_URL);
    expect(url).toContain("SERVICE=CSW");
    expect(url).toContain("REQUEST=GetRecords");
    expect(url).toContain("VERSION=2.0.2");
    expect(url).toContain("typeNames=csw%3ARecord");
    expect(url).toContain("resultType=results");
    expect(url).toContain("elementSetName=summary");
    expect(url).toContain("maxRecords=10");
    expect(url).toContain("startPosition=1");
  });

  it("generates the POST document of the seeded query", () => {
    renderBuilder(capabilities());
    choose(label("fields.method"), "POST");
    const xml = generated();
    expect(xml).toContain("<csw:GetRecords");
    expect(xml).toContain('xmlns:csw="http://www.opengis.net/cat/csw/2.0.2"');
    expect(xml).toContain('resultType="results"');
    expect(xml).toContain('maxRecords="10"');
    expect(xml).toContain('<csw:Query typeNames="csw:Record">');
    expect(xml).toContain("<csw:ElementSetName>summary</csw:ElementSetName>");
  });

  it("restores the seeded values on reset", () => {
    renderBuilder(capabilities());
    const maxRecords = screen.getByRole("spinbutton", {
      name: label("fields.maxRecords"),
    });
    fireEvent.change(maxRecords, { target: { value: "999" } });
    expect(generated()).toContain("maxRecords=999");
    fireEvent.click(screen.getByRole("button", { name: label("reset") }));
    expect(maxRecords).toHaveValue(10);
    expect(generated()).toContain("maxRecords=10");
  });

  it("hides the element set while counting records", () => {
    renderBuilder(capabilities());
    applyPreset("countRecords");
    expect(
      screen.queryByRole("combobox", { name: label("fields.elementSetName") }),
    ).not.toBeInTheDocument();
    expect(generated()).toContain("resultType=hits");
    expect(generated()).not.toContain("elementSetName");

    choose(label("fields.resultType"), "results");
    expect(
      screen.getByRole("combobox", { name: label("fields.elementSetName") }),
    ).toBeInTheDocument();
  });

  it("classifies datasets through an advertised type property", () => {
    renderBuilder(capabilities());
    applyPreset("datasets");
    expect(
      screen.getByRole("combobox", { name: label("fields.constraintOperator") }),
    ).toHaveTextContent("PropertyIsEqualTo");
    expect(
      screen.getByRole("combobox", { name: label("fields.constraintProperty") }),
    ).toHaveTextContent("dc:type");
    const literal = screen.getByRole("textbox", {
      name: label("fields.literal"),
    });
    expect(literal).toHaveValue("dataset");
    fireEvent.change(literal, { target: { value: 'Water"Body' } });
    expect(generated()).toContain("Water%22Body");
  });

  it("explains the dataset preset when no property is advertised", () => {
    renderBuilder(capabilities({ queryables: false, spatial: false }));
    applyPreset("datasets");
    expect(
      screen.getByText(/cannot be classified as dataset/),
    ).toBeInTheDocument();
    expect(
      screen.getByText(label("constraint.unadvertised")),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("combobox", {
        name: label("fields.constraintLanguage"),
      }),
    ).not.toBeInTheDocument();
  });

  it("offers BBOX and its advertised CRS only when advertised", () => {
    const view = renderBuilder(capabilities());
    choose(label("fields.constraintLanguage"), "FILTER");
    choose(label("fields.constraintOperator"), "BBOX");
    expect(
      screen.getByRole("textbox", { name: `${label("fields.bbox")} 1` }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("textbox", { name: `${label("fields.bbox")} 4` }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("combobox", { name: label("fields.bboxCrs") }),
    ).toBeInTheDocument();
    view.unmount();

    renderBuilder(capabilities({ spatial: false }));
    choose(label("fields.constraintLanguage"), "FILTER");
    fireEvent.mouseDown(
      screen.getByRole("combobox", {
        name: label("fields.constraintOperator"),
      }),
    );
    expect(
      within(screen.getByRole("listbox")).queryByRole("option", {
        name: "BBOX",
      }),
    ).not.toBeInTheDocument();
  });

  it("offers CQL_TEXT only where the catalogue advertises it", () => {
    const view = renderBuilder(capabilities());
    fireEvent.mouseDown(
      screen.getByRole("combobox", {
        name: label("fields.constraintLanguage"),
      }),
    );
    expect(
      within(screen.getByRole("listbox")).queryByRole("option", {
        name: "CQL_TEXT",
      }),
    ).not.toBeInTheDocument();
    view.unmount();

    renderBuilder(capabilities({ cqlText: true }));
    choose(label("fields.constraintLanguage"), "CQL_TEXT");
    const cql = screen.getByRole("textbox", {
      name: label("fields.cqlText"),
    });
    fireEvent.change(cql, { target: { value: "title like 'x'" } });
    expect(generated()).toContain("constraintLanguage=CQL_TEXT");
    expect(generated()).toContain("title+like");
  });

  it("leaves the constraint property free without capabilities", () => {
    renderBuilder();
    choose(label("fields.constraintLanguage"), "FILTER");
    const property = screen.getByRole("textbox", {
      name: label("fields.constraintProperty"),
    });
    fireEvent.change(property, { target: { value: "dc:title" } });
    // the seeded comparison still misses its literal, so nothing is built
    expect(document.querySelector("pre")).not.toBeInTheDocument();
    fireEvent.change(screen.getByRole("textbox", { name: label("fields.literal") }), {
      target: { value: "Map" },
    });
    expect(generated()).toContain("dc%3Atitle");
  });

  it("picks GetDomain parameters from the advertisement", () => {
    const view = renderBuilder(capabilities());
    applyPreset("getDomain");
    const parameterName = screen.getByRole("combobox", {
      name: label("fields.parameterName"),
    });
    expect(parameterName).toHaveTextContent("GetRecords.typeNames");
    choose(label("fields.parameterName"), "GetRecords.ElementSetName");
    expect(generated()).toContain("ParameterName=GetRecords.ElementSetName");
    view.unmount();

    const noCaps = renderBuilder();
    applyPreset("getDomain");
    expect(
      screen.getByRole("textbox", { name: label("fields.parameterName") }),
    ).toHaveValue("GetRecords.typeNames");
    noCaps.unmount();

    renderBuilder(capabilities({ getDomain: false }));
    applyPreset("getDomain");
    expect(
      screen.getByText(/it is optional in CSW 2\.0\.2/),
    ).toBeInTheDocument();
  });

  it("requires record ids for GetRecordById", () => {
    renderBuilder(capabilities());
    applyPreset("getRecordById");
    expect(
      screen.getByText(/needs at least one record identifier/),
    ).toBeInTheDocument();
    expect(document.querySelector("pre")).not.toBeInTheDocument();

    fireEvent.change(
      screen.getByRole("textbox", { name: label("fields.ids") }),
      { target: { value: "abc def" } },
    );
    expect(generated()).toContain("id=abc%2Cdef");
  });

  it("switches the exposed fields with the operation", () => {
    renderBuilder(capabilities());
    choose(label("fields.operation"), "GetCapabilities");
    expect(
      screen.queryByRole("combobox", { name: label("fields.typeNames") }),
    ).not.toBeInTheDocument();
    expect(generated()).toContain("REQUEST=GetCapabilities");
  });

  /** the endpoint serves a KVP request whatever case it spelled its
   *  parameters in (OGCRequest matches the names, the dispatch canonicalizes
   *  the REQUEST value per OGC 07-006r1, Table 65 note a), so a pasted lower
   *  case url is no error -- only the generated request is canonical */
  it("accepts a pasted url whose parameters are lower case", () => {
    renderBuilder(capabilities());
    fireEvent.click(
      screen.getByRole("checkbox", { name: label("rawMode") }),
    );
    const raw = screen.getByRole("textbox", { name: label("rawEdit") });
    const pasted =
      "https://catalog.example.org/csw?service=csw&request=getrecords&version=2.0.2&typenames=gmd%3AMD_Metadata&maxRecords=10";
    fireEvent.change(raw, { target: { value: pasted } });

    expect(screen.queryByText(/SERVICE is not CSW/)).not.toBeInTheDocument();
    expect(
      screen.queryByText(/REQUEST is not GetRecords/),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByText(/VERSION is not 2\.0\.2/),
    ).not.toBeInTheDocument();
    // the pasted text is kept verbatim: what was pasted is what is sent
    expect(raw).toHaveValue(pasted);
  });

  /** what is case-insensitive is compared so and nothing more: a REQUEST
   *  value that names no operation is an error in every case */
  it("rejects a pasted url whose REQUEST names no operation, whatever its case", () => {
    renderBuilder(capabilities());
    fireEvent.click(
      screen.getByRole("checkbox", { name: label("rawMode") }),
    );
    fireEvent.change(screen.getByRole("textbox", { name: label("rawEdit") }), {
      target: {
        value: "https://catalog.example.org/csw?service=csw&request=getrecordss&version=2.0.2",
      },
    });

    expect(
      screen.getByText(/operation: REQUEST is not GetRecords/),
    ).toBeInTheDocument();
  });

  it("keeps the raw editor honest about its generated text", () => {
    renderBuilder(capabilities());
    fireEvent.click(
      screen.getByRole("checkbox", { name: label("rawMode") }),
    );
    const raw = screen.getByRole("textbox", {
      name: label("rawEdit"),
    }) as HTMLTextAreaElement;
    expect(raw.value).toEqual(expect.stringContaining("SERVICE=CSW"));

    fireEvent.change(raw, { target: { value: "nonsense" } });
    expect(
      screen.getByText(/not an absolute URL/),
    ).toBeInTheDocument();
    expect(screen.getByText(label("rawOutOfSync"))).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: label("rawReset") }),
    ).toBeInTheDocument();

    fireEvent.click(
      screen.getByRole("button", { name: label("rawSync") }),
    );
    expect(raw.value).toEqual(expect.stringContaining("SERVICE=CSW"));
    expect(
      screen.queryByText(/not an absolute URL/),
    ).not.toBeInTheDocument();

    fireEvent.click(
      screen.getByRole("checkbox", { name: label("rawMode") }),
    );
    expect(
      screen.queryByRole("textbox", { name: label("rawEdit") }),
    ).not.toBeInTheDocument();
    expect(generated()).toContain("SERVICE=CSW");
  });
});
