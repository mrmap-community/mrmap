import { AdminContext, testDataProvider } from "react-admin";

import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { FeatureInfoResult } from "./FeatureInfoResult";

const i18nProvider = {
  translate: (key: string) => key,
  changeLocale: async () => {},
  getLocale: () => "en",
};

const showResult = (text: string, contentType = "text/html; charset=UTF-8") =>
  render(
    <AdminContext
      dataProvider={testDataProvider()}
      i18nProvider={i18nProvider}
    >
      <FeatureInfoResult text={text} contentType={contentType} />
    </AdminContext>,
  );

describe("feature info presentation", () => {
  it("names an identify result that holds no features", () => {
    showResult('{"type":"FeatureCollection","features":[]}', "application/json");
    expect(screen.getByText("livePreview.noFeatures")).toBeInTheDocument();
  });

  it("recognizes the empty GeoServer HTML response and keeps its source collapsed", () => {
    showResult(
      "<html><head><title>Geoserver GetFeatureInfo output</title><style>table.featureInfo {border:1px solid}</style></head><body>\n</body></html>",
    );
    expect(screen.getByText("livePreview.noFeatures")).toBeVisible();
    expect(screen.queryByText(/table.featureInfo/)).not.toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    fireEvent.click(
      screen.getByRole("button", { name: "livePreview.rawResponse" }),
    );
    expect(screen.getByText(/table.featureInfo/)).toBeVisible();
  });

  it("rebuilds feature tables with headers, captions and decoded text while discarding active markup", () => {
    const { container } = showResult(`<html><head><style>body{display:none}</style></head><body>
      <script>window.stolen = localStorage.token</script><iframe src="https://untrusted.test"></iframe>
      <table onclick="alert(1)"><caption>Places</caption><tr><th>Name</th><th>Population</th></tr>
      <tr><td><a href="javascript:alert(1)">Berlin &amp; Mitte</a></td><td>123</td></tr>
      <tr><td>&lt;script&gt;literal&lt;/script&gt;</td><td><img src="missing" onerror="alert(1)">456</td></tr></table>
      </body></html>`);
    expect(screen.getByRole("table")).toHaveAccessibleName("Places");
    expect(
      screen.getByRole("columnheader", { name: "Name" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("cell", { name: "Berlin & Mitte" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("cell", { name: "<script>literal</script>" }),
    ).toBeInTheDocument();
    expect(
      container.querySelector("script, iframe, img, a, [onclick], [onerror]"),
    ).toBeNull();
    expect(screen.queryByText("livePreview.noFeatures")).toBeNull();
  });

  it("retains readable non-table HTML content including XHTML", () => {
    showResult(
      '<html xmlns="http://www.w3.org/1999/xhtml"><body><h2>Service message</h2><p>No matching records &amp; no errors.</p></body></html>',
      "application/xhtml+xml",
    );
    expect(screen.getByText(/Service message/)).toHaveTextContent(
      "No matching records & no errors.",
    );
    expect(screen.queryByText("livePreview.noFeatures")).toBeNull();
  });

  it("lists the properties of all features of an identify answer", () => {
    showResult(
      JSON.stringify({
        features: [
          { type: "Feature", properties: { name: "Aa", population: 100 } },
          { type: "Feature", properties: { name: "Bb" } },
        ],
      }),
      "application/json",
    );
    expect(screen.getByText("name: Aa")).toBeInTheDocument();
    expect(screen.getByText("population: 100")).toBeInTheDocument();
    expect(screen.getByText("name: Bb")).toBeInTheDocument();
  });

  it("lists the own values of a feature without properties", () => {
    showResult(
      JSON.stringify({ features: [{ type: "Feature", id: "42" }] }),
      "application/geo+json",
    );
    expect(screen.getByText("id: 42")).toBeInTheDocument();
  });

  it("steps one feature at a time through a paginated identify answer", () => {
    render(
      <AdminContext
        dataProvider={testDataProvider()}
        i18nProvider={i18nProvider}
      >
        <FeatureInfoResult
          text={JSON.stringify({
            features: [
              { type: "Feature", properties: { name: "Aa" } },
              { type: "Feature", properties: { name: "Bb" } },
            ],
          })}
          contentType="application/json"
          paginate
        />
      </AdminContext>,
    );
    // one feature after the other, the first cannot be stepped back
    expect(screen.getByText("Aa")).toBeInTheDocument();
    expect(screen.queryByText("Bb")).not.toBeInTheDocument();
    const next = screen.getByRole("button", { name: "ra.navigation.next" });
    const previous = screen.getByRole("button", {
      name: "ra.navigation.previous",
    });
    expect(previous).toBeDisabled();

    fireEvent.click(next);
    expect(screen.getByText("Bb")).toBeInTheDocument();
    expect(screen.queryByText("Aa")).not.toBeInTheDocument();
    expect(next).toBeDisabled();

    fireEvent.click(previous);
    expect(screen.getByText("Aa")).toBeInTheDocument();
  });

  it("falls back to the raw answer when a json content type does not answer json", () => {
    showResult("<html>not json</html>", "application/json");
    expect(screen.getByText("<html>not json</html>")).toBeInTheDocument();
  });

  it("falls back to the formatted json when the answer holds no features", () => {
    showResult('{"count": 1}', "application/json");
    expect(screen.getByText(/"count": 1/)).toBeInTheDocument();
  });
});
