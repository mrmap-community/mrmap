import type { CswFilter } from "./types";

import { describe, expect, it } from "vitest";

import { buildCqlText, classificationCql } from "./cqlText";
import {
  buildOgcFilter,
  escapeXmlAttribute,
  escapeXmlText,
} from "./filter";

const parse = (xml: string): Document =>
  new DOMParser().parseFromString(xml, "text/xml");

describe("buildOgcFilter", () => {
  it("builds a FES 1.1 filter with the ogc namespace bound", () => {
    const xml = buildOgcFilter({
      op: "PropertyIsEqualTo",
      propertyName: "title",
      literal: "Plan",
    });
    expect(xml).toContain('xmlns:ogc="http://www.opengis.net/ogc"');
    // the filter version travels with the binding: as the Constraint
    // attribute of the POST document or as CONSTRAINT_LANGUAGE_VERSION
    expect(xml).not.toContain("version=");
    // gml is only bound when a BBOX actually needs it
    expect(xml).not.toContain("gml");
    const doc = parse(xml);
    expect(doc.documentElement.nodeName).toBe("ogc:Filter");
    const [comparison] = Array.from(doc.documentElement.children);
    expect(comparison.nodeName).toBe("ogc:PropertyIsEqualTo");
    expect(
      Array.from(comparison.children).map((child) => child.textContent),
    ).toEqual(["title", "Plan"]);
  });

  it("can omit the namespace binding for an enclosing declaration", () => {
    const xml = buildOgcFilter(
      { op: "PropertyIsNull", propertyName: "subject" },
      { bindNamespaces: false },
    );
    expect(xml).not.toContain("xmlns");
    expect(xml).toContain("<ogc:PropertyIsNull>");
  });

  it("escapes literals and property names on serialization", () => {
    const xml = buildOgcFilter({
      op: "PropertyIsEqualTo",
      propertyName: 'a<b>&"',
      literal: "AT&T <record> \"x\" <",
    });
    // element content escapes &, < and >; quotes stay as they are
    expect(xml).toContain("<ogc:PropertyName>a&lt;b&gt;&amp;\"</ogc:PropertyName>");
    expect(xml).toContain(
      "<ogc:Literal>AT&amp;T &lt;record&gt; \"x\" &lt;</ogc:Literal>",
    );
    expect(parse(xml).querySelector("Literal")?.textContent).toBe(
      'AT&T <record> "x" <',
    );
  });

  it("builds PropertyIsLike with the matching options as attributes", () => {
    const xml = buildOgcFilter({
      op: "PropertyIsLike",
      propertyName: "title",
      literal: "Sonn&Hg<nglein",
      wildCard: "%",
      singleChar: "!",
      escapeChar: "!",
      matchCase: false,
    });
    const doc = parse(xml);
    const like = doc.documentElement.children[0];
    expect(like.getAttribute("wildCard")).toBe("%");
    expect(like.getAttribute("singleChar")).toBe("!");
    expect(like.getAttribute("escapeChar")).toBe("!");
    expect(like.getAttribute("matchCase")).toBe("false");
    // the XML escaping is applied: no raw markup survives the serialization
    expect(like.innerHTML).toContain("&lt;");
    expect(like.innerHTML).toContain("&amp;");
    expect(like.querySelector("Literal")?.textContent).toBe(
      "Sonn&Hg<nglein",
    );
  });

  it("builds BBOX with the gml envelope and the optional crs", () => {
    const filter: CswFilter = {
      op: "BBOX",
      envelope: ["8.5", "49.0", "8.7", "49.2"],
      crs: "EPSG:4326",
    };
    const xml = buildOgcFilter(filter);
    expect(xml).toContain('xmlns:gml="http://www.opengis.net/gml"');
    const env = parse(xml).querySelector("Envelope");
    expect(env?.getAttribute("srsName")).toBe("EPSG:4326");
    // the corners of the envelope are lower left and upper right pairs
    expect(env?.querySelector("lowerCorner")?.textContent).toBe("8.5 49.0");
    expect(env?.querySelector("upperCorner")?.textContent).toBe("8.7 49.2");
  });

  it("nests logic operators", () => {
    const xml = buildOgcFilter({
      op: "And",
      items: [
        {
          op: "Or",
          items: [
            { op: "PropertyIsEqualTo", propertyName: "a", literal: "1" },
            { op: "PropertyIsNull", propertyName: "b" },
          ],
        },
        {
          op: "Not",
          item: {
            op: "PropertyIsNotEqualTo",
            propertyName: "c",
            literal: "2",
          },
        },
      ],
    });
    const doc = parse(xml);
    const and = doc.documentElement.children[0];
    expect(and.children).toHaveLength(2);
    const [or, not] = Array.from(and.children);
    expect(or?.nodeName).toBe("ogc:Or");
    expect(or?.children).toHaveLength(2);
    expect(not?.nodeName).toBe("ogc:Not");
    expect(not?.children).toHaveLength(1);
    // all nested nodes are in the ogc namespace
    doc.querySelectorAll("*").forEach((node) => {
      expect(node.namespaceURI).toBe("http://www.opengis.net/ogc");
    });
  });
});

describe("escape helpers", () => {
  it("escapes text content", () => {
    expect(escapeXmlText(`a & b < c > d "e" 'f'`)).toBe(
      "a &amp; b &lt; c &gt; d \"e\" 'f'",
    );
  });

  it("escapes attribute values", () => {
    expect(escapeXmlAttribute(`a & b < c > d "e"`)).toBe(
      "a &amp; b &lt; c &gt; d &quot;e&quot;",
    );
  });
});

describe("buildCqlText", () => {
  it("compares with = and quotes literals", () => {
    expect(
      buildCqlText({
        op: "PropertyIsEqualTo",
        propertyName: "Title",
        literal: "some 'quoted' value",
      }),
    ).toBe("Title = 'some ''quoted'' value'");
  });

  it("uses LIKE with escaped wildcards, an ESCAPE clause and CASEINSENSITIVE", () => {
    expect(
      buildCqlText({
        op: "PropertyIsLike",
        propertyName: "AnyText",
        literal: "Verkehr%Netz_x",
        wildCard: "%",
        singleChar: "_",
        escapeChar: "\\",
        matchCase: false,
      }),
    ).toBe(
      "AnyText LIKE 'Verkehr\\%Netz\\_x' ESCAPE '\\' CASEINSENSITIVE",
    );
  });

  it("joins logic operators with parentheses", () => {
    expect(
      buildCqlText({
        op: "And",
        items: [
          {
            op: "Or",
            items: [
              { op: "PropertyIsNull", propertyName: "a" },
              {
                op: "PropertyIsNotEqualTo",
                propertyName: "b",
                literal: "x",
              },
            ],
          },
          {
            op: "Not",
            item: {
              op: "PropertyIsEqualTo",
              propertyName: "c",
              literal: "y",
            },
          },
        ],
      }),
    ).toBe("((a IS NULL OR b <> 'x') AND NOT (c = 'y'))");
  });

  it("quotes property names which are not bare words", () => {
    expect(
      buildCqlText({
        op: "PropertyIsEqualTo",
        propertyName: "responsiblePartyRole",
        literal: "pointOfContact",
      }),
    ).toBe("responsiblePartyRole = 'pointOfContact'");
    expect(
      buildCqlText({
        op: "PropertyIsEqualTo",
        propertyName: "dcat:theme",
        literal: "x",
      }),
    ).toBe('"dcat:theme" = \'x\'');
  });

  it("throws on BBOX: it is not expressible as CQL_TEXT here", () => {
    expect(() =>
      buildCqlText({ op: "BBOX", envelope: ["1", "2", "3", "4"] }),
    ).toThrow();
  });
});

describe("classificationCql", () => {
  it("compares the property with the escaped value", () => {
    expect(classificationCql("type", "dataset")).toBe("type = 'dataset'");
    expect(classificationCql("Type", "service 'x'")).toBe(
      "Type = 'service ''x'''",
    );
  });
});
