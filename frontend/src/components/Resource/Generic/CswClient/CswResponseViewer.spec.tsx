import type { CswRecordSummary, CswResponse } from "./response";

import type { ReactNode } from "react";
import { AdminContext, testDataProvider } from "react-admin";

import { QueryClient } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import {
  describe,
  expect,
  it,
  vi,
  beforeEach,
  afterEach,
  type Mock,
} from "vitest";

import CswResponseViewer from "./CswResponseViewer";
import exceptionXml from "./exception.xml?raw";
import getRecordsCoreXml from "./get_records_core.xml?raw";
import getRecordsIsoXml from "./get_records_iso.xml?raw";
import hitsXml from "./hits.xml?raw";
import maliciousXml from "./malicious.xml?raw";
import { parseCswResponse } from "./response";

// the key comes back verbatim; interpolation options are appended as JSON so
// a spec can see the numbers the viewer actually passed on
const i18nProvider = {
  translate: (key: string, options?: Record<string, unknown>) =>
    options && Object.keys(options).length > 0
      ? `${key} ${JSON.stringify(options)}`
      : key,
  changeLocale: async () => {},
  getLocale: () => "en",
};

const context = (children: ReactNode) => (
  <AdminContext
    dataProvider={testDataProvider()}
    i18nProvider={i18nProvider}
    queryClient={
      new QueryClient({ defaultOptions: { queries: { retry: false } } })
    }
  >
    {children}
  </AdminContext>
);

const transport = (overrides: Partial<CswResponse["transport"]> = {}) => ({
  status: 200,
  statusText: "OK",
  durationMs: 12,
  sizeBytes: 2048,
  contentType: "application/xml",
  retrievedAt: "2026-12-25T12:00:00Z",
  ...overrides,
});

const view = (
  text: string,
  requestStart = 1,
  transportOverrides: Partial<CswResponse["transport"]> = {},
  headers: CswResponse["headers"] = [
    { name: "content-type", value: "application/xml" },
    { name: "server", value: "pycsw/3.0" },
    { name: "authorization", value: "Basic c3VwZXI6c2VjcmV0" },
  ],
) => {
  const response: CswResponse = {
    requestStart,
    transport: transport(transportOverrides),
    headers,
    text,
  };
  return { response, model: parseCswResponse(text, requestStart) };
};

const renderViewer = (props: Parameters<typeof CswResponseViewer>[0]) =>
  render(context(<CswResponseViewer {...props} />));

const clickTab = (name: string) => {
  fireEvent.click(screen.getByRole("tab", { name }));
};

describe("CswResponseViewer", () => {
  let createObjectURL: Mock<(blob: Blob) => string>;
  let revokeObjectURL: Mock<(url: string) => void>;
  let lastBlob: Blob | undefined;

  beforeEach(() => {
    // jsdom knows no object URLs; the viewer only ever hands the browser a
    // throwaway one, so a stub is the honest stand-in
    createObjectURL = vi.fn((blob: Blob) => {
      lastBlob = blob;
      return "blob:download";
    });
    revokeObjectURL = vi.fn();
    URL.createObjectURL = createObjectURL;
    URL.revokeObjectURL = revokeObjectURL;
  });

  afterEach(() => {
    delete (URL as { createObjectURL?: unknown }).createObjectURL;
    delete (URL as { revokeObjectURL?: unknown }).revokeObjectURL;
    lastBlob = undefined;
  });

  it("waits honestly while no answer arrived", () => {
    renderViewer({});
    expect(screen.getByText("cswClient.viewer.loading")).toBeTruthy();
    expect(screen.queryByRole("tab")).toBeNull();
  });

  it("shows the transport's own status, duration, size and content type", () => {
    const { response, model } = view(getRecordsIsoXml);
    renderViewer({ response, model });
    expect(screen.getByText(/cswClient\.viewer\.status: 200 OK/)).toBeTruthy();
    expect(screen.getByText(/cswClient\.viewer\.duration: 12 ms/)).toBeTruthy();
    expect(screen.getByText(/cswClient\.viewer\.size: 2\.0 kB/)).toBeTruthy();
    expect(
      screen.getByText(/cswClient\.viewer\.contentType: application\/xml/),
    ).toBeTruthy();
    expect(screen.getByText(/2026-12-25T12:00:00Z/)).toBeTruthy();
  });

  it("renders ISO records with document identifier, title and type", () => {
    const { response, model } = view(getRecordsIsoXml);
    renderViewer({ response, model });
    expect(screen.getByText("Altlandschaft Hessen")).toBeTruthy();
    expect(screen.getByText(/urn:example:iso:dataset-1/)).toBeTruthy();
    expect(
      screen.getByText(/cswClient\.viewer\.record\.type: dataset/),
    ).toBeTruthy();
    expect(screen.getByText("Dienst Gewaesserkarte")).toBeTruthy();
    expect(
      screen.getAllByText(/cswClient\.viewer\.record\.profile\.iso/),
    ).toHaveLength(2);
  });

  it("renders CSW core records with the page's own numbers", () => {
    const { response, model } = view(getRecordsCoreXml);
    renderViewer({ response, model });
    expect(screen.getByText("Bodenrichtwerte 2024")).toBeTruthy();
    expect(
      screen.getByText(
        /cswClient\.viewer\.recordsPage.*"returned":2.*"matched":2/,
      ),
    ).toBeTruthy();
    // nextRecord="0" is the end of the results — no next page
    expect(screen.getByText("cswClient.viewer.nextNone")).toBeTruthy();
  });

  it("tells a hits answer apart from an empty result", () => {
    const hits = view(hitsXml);
    const { unmount } = renderViewer(hits);
    expect(screen.getByText("cswClient.viewer.counted")).toBeTruthy();
    expect(screen.getByText("447773")).toBeTruthy();
    expect(screen.queryByText("cswClient.viewer.empty")).toBeNull();
    unmount();

    const empty = view(`<?xml version="1.0" encoding="UTF-8"?>
<csw:GetRecordsResponse xmlns:csw="http://www.opengis.net/cat/csw/2.0.2">
  <csw:SearchResults numberOfRecordsMatched="0" numberOfRecordsReturned="0"
                     nextRecord="0"/>
</csw:GetRecordsResponse>`);
    renderViewer(empty);
    expect(screen.getByText("cswClient.viewer.empty")).toBeTruthy();
    expect(screen.queryByText("cswClient.viewer.counted")).toBeNull();
  });

  it("shows an OGC exception on an HTTP 200 with code, locator and message", () => {
    const { response, model } = view(exceptionXml, 1, { status: 200 });
    renderViewer({ response, model });
    expect(screen.getByText("cswClient.viewer.exception.report")).toBeTruthy();
    expect(
      screen.getByText(
        /^cswClient\.viewer\.exception\.code: OperationNotSupported$/,
      ),
    ).toBeTruthy();
    expect(
      screen.getByText(/^cswClient\.viewer\.exception\.locator: GetRecords$/),
    ).toBeTruthy();
    expect(
      screen.getByText(
        /^cswClient\.viewer\.exception\.message: Operation GetRecords is not supported by this catalogue\.$/,
      ),
    ).toBeTruthy();
    // the transport really said 200 — the screen says so too
    expect(screen.getByText(/cswClient\.viewer\.status: 200/)).toBeTruthy();
    expect(
      screen.getByText(/cswClient\.viewer\.httpOkNote.*"status":200/),
    ).toBeTruthy();
  });

  it("distinguishes malformed, non-XML and unexpected-schema answers", () => {
    const truncated = view(`<?xml version="1.0" encoding="UTF-8"?>
<csw:GetRecordsResponse xmlns:csw="http://www.opengis.net/cat/csw/2.0.2"
                        xmlns:dc="http://purl.org/dc/elements/1.1/">
  <csw:SearchResults numberOfRecordsMatched="2" numberOfRecordsReturned="2"
                     nextRecord="0">
    <csw:Record><dc:identifier>x</dc:identifier>`);
    const { unmount } = renderViewer(truncated);
    expect(
      screen.getByText("cswClient.viewer.malformedTruncated"),
    ).toBeTruthy();
    unmount();

    const notXml = view("<html><body>login form</body></html>", 1, {
      contentType: "text/html",
    });
    renderViewer(notXml);
    expect(screen.getByText("cswClient.viewer.notXml")).toBeTruthy();
    // the raw tab still shows what arrived
    clickTab("cswClient.viewer.tabs.raw");
    expect(screen.getByText(/login form/)).toBeTruthy();
    unmount();

    const foreign = view(
      `<?xml version="1.0" encoding="UTF-8"?>
<WMS_Capabilities xmlns="http://www.opengis.net/wms"><Service/></WMS_Capabilities>`,
    );
    renderViewer(foreign);
    expect(
      screen.getByText(
        /cswClient\.viewer\.schemaRoot.*"root":"WMS_Capabilities"/,
      ),
    ).toBeTruthy();
  });

  it("renders malicious record content as text, never as markup", () => {
    const { response, model } = view(maliciousXml);
    const { container } = renderViewer({ response, model });
    expect(
      screen.getByText('<script>alert("record says hello")</script>', {
        exact: false,
      }),
    ).toBeTruthy();
    expect(container.querySelector("script")).toBeNull();
    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector("iframe")).toBeNull();

    // the formatted tab shows the escaped text, still not executed
    clickTab("cswClient.viewer.tabs.formatted");
    expect(screen.getByText(/&lt;script&gt;/, { exact: false })).toBeTruthy();
    expect(container.querySelector("script")).toBeNull();
  });

  it("offers a truthful next page only from the server's position", () => {
    const onRequestPage = vi.fn();
    // page 1: nextRecord=3 -> Next enabled, Previous disabled
    const { response, model } = view(getRecordsIsoXml);
    renderViewer({ response, model, onRequestPage });
    const next = screen.getByRole("button", {
      name: "cswClient.viewer.next",
    }) as HTMLButtonElement;
    const previous = screen.getByRole("button", {
      name: "cswClient.viewer.previous",
    }) as HTMLButtonElement;
    expect(next.disabled).toBe(false);
    expect(previous.disabled).toBe(true);
    expect(
      screen.getByText(/cswClient\.viewer\.nextPosition.*"start":3/),
    ).toBeTruthy();

    fireEvent.click(next);
    expect(onRequestPage).toHaveBeenCalledWith(3);
  });

  it("has no next page where the server ended the results", () => {
    const { response, model } = view(getRecordsCoreXml);
    renderViewer({ response, model, onRequestPage: vi.fn() });
    expect(screen.getByText("cswClient.viewer.nextNone")).toBeTruthy();
    expect(
      (
        screen.getByRole("button", {
          name: "cswClient.viewer.next",
        }) as HTMLButtonElement
      ).disabled,
    ).toBe(true);
  });

  it("navigates back through visited positions and disables paging while busy", () => {
    const onRequestPage = vi.fn();
    const page1 = view(getRecordsIsoXml);
    const { rerender } = render(
      context(<CswResponseViewer {...page1} onRequestPage={onRequestPage} />),
    );
    fireEvent.click(
      screen.getByRole("button", { name: "cswClient.viewer.next" }),
    );
    expect(onRequestPage).toHaveBeenLastCalledWith(3);

    // the arrived page 2 (the catalogue's own last page) offers Previous back
    const page2 = view(getRecordsCoreXml, 3);
    rerender(
      context(<CswResponseViewer {...page2} onRequestPage={onRequestPage} />),
    );
    fireEvent.click(
      screen.getByRole("button", { name: "cswClient.viewer.previous" }),
    );
    expect(onRequestPage).toHaveBeenLastCalledWith(1);

    // busy: the controls wait for the request on its way
    rerender(
      context(
        <CswResponseViewer {...page1} onRequestPage={onRequestPage} busy />,
      ),
    );
    expect(
      (
        screen.getByRole("button", {
          name: "cswClient.viewer.next",
        }) as HTMLButtonElement
      ).disabled,
    ).toBe(true);
  });

  it("seeds GetRecordById with the record's actual document identifier", () => {
    const onGetRecordById = vi.fn();
    const { response, model } = view(getRecordsIsoXml);
    renderViewer({ response, model, onGetRecordById });
    fireEvent.click(
      screen.getAllByRole("button", {
        name: "cswClient.viewer.record.getRecordById",
      })[0],
    );
    const record: CswRecordSummary = onGetRecordById.mock.calls[0][0];
    expect(record.documentId).toBe("urn:example:iso:dataset-1");
    expect(record.title).toBe("Altlandschaft Hessen");
    expect(record.profile).toBe("iso19139");
  });

  it("refuses GetRecordById without a document identifier", () => {
    const onGetRecordById = vi.fn();
    const { response, model } = view(`<?xml version="1.0" encoding="UTF-8"?>
<csw:GetRecordsResponse xmlns:csw="http://www.opengis.net/cat/csw/2.0.2"
                        xmlns:dc="http://purl.org/dc/elements/1.1/">
  <csw:SearchResults numberOfRecordsMatched="1" numberOfRecordsReturned="1"
                     nextRecord="0">
    <csw:Record><dc:title>ohne Bezeichner</dc:title></csw:Record>
  </csw:SearchResults>
</csw:GetRecordsResponse>`);
    renderViewer({ response, model, onGetRecordById });
    const button = screen.getByRole("button", {
      name: "cswClient.viewer.record.getRecordById",
    }) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    expect(
      screen.getByText(/cswClient\.viewer\.record\.noIdentifier/),
    ).toBeTruthy();
  });

  it("downloads exactly the original bytes and says when they are incomplete", async () => {
    const { response, model } = view(getRecordsIsoXml);
    renderViewer({ response, model });
    fireEvent.click(
      screen.getByRole("button", { name: "cswClient.viewer.download" }),
    );
    expect(createObjectURL).toHaveBeenCalledOnce();
    expect(revokeObjectURL).toHaveBeenCalledWith("blob:download");
    expect(lastBlob).toBeDefined();
    expect(await lastBlob!.text()).toBe(getRecordsIsoXml);

    // a truncated answer labels its download incomplete
    const truncated = view(`<?xml version="1.0" encoding="UTF-8"?>
<csw:GetRecordsResponse xmlns:csw="http://www.opengis.net/cat/csw/2.0.2"
                        xmlns:dc="http://purl.org/dc/elements/1.1/">
  <csw:SearchResults numberOfRecordsMatched="1" numberOfRecordsReturned="1"
                     nextRecord="0">
    <csw:Record><dc:identifier>x</dc:identifier>`);
    renderViewer(truncated);
    expect(
      screen.getByRole("button", {
        name: "cswClient.viewer.downloadIncomplete",
      }),
    ).toBeTruthy();
  });

  it("names sensitive headers but never shows their values", () => {
    const { response, model } = view(getRecordsCoreXml, 1, {}, [
      { name: "content-type", value: "application/xml" },
      { name: "www-authenticate", value: "Basic realm=cat" },
      { name: "x-api-token", value: "super-secret-value" },
    ]);
    renderViewer({ response, model });
    clickTab("cswClient.viewer.tabs.headers");
    expect(screen.getByText("content-type")).toBeTruthy();
    expect(screen.getByText("application/xml")).toBeTruthy();
    expect(screen.getByText("www-authenticate")).toBeTruthy();
    expect(screen.queryByText("Basic realm=cat")).toBeNull();
    expect(screen.getByText("x-api-token")).toBeTruthy();
    expect(screen.queryByText("super-secret-value")).toBeNull();
    expect(
      screen.getAllByText("cswClient.viewer.headers.redacted"),
    ).toHaveLength(2);
  });

  it("formats XML for display and says when it cannot", () => {
    const { response, model } = view(getRecordsCoreXml);
    const { unmount } = renderViewer({ response, model });
    clickTab("cswClient.viewer.tabs.formatted");
    expect(
      screen.getByText(/<csw:SearchResults/, { exact: false }),
    ).toBeTruthy();
    unmount();

    const broken = view("<a><b></a>");
    renderViewer(broken);
    clickTab("cswClient.viewer.tabs.formatted");
    expect(
      screen.getByText("cswClient.viewer.formatted.unavailable"),
    ).toBeTruthy();
  });

  it("shows the raw response exactly as it arrived", () => {
    const text = '<?xml version="1.0"?>\n<weird   spaced="out">  </weird>';
    const { response, model } = view(text);
    renderViewer({ response, model });
    clickTab("cswClient.viewer.tabs.raw");
    // testing-library normalizes whitespace when matching — the raw tab
    // renders the untouched text, this checks its distinctive markup
    expect(
      screen.getByText('<weird spaced="out">', { exact: false }),
    ).toBeTruthy();
  });
});
