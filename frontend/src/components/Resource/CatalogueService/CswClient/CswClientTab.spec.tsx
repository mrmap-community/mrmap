import type { ReactNode } from "react";
import { AdminContext, testDataProvider } from "react-admin";

import { QueryClient } from "@tanstack/react-query";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import getRecordsIsoXml from "../../Generic/CswClient/get_records_iso.xml?raw";
import CswClientTab from "./CswClientTab";

// the workspace talks to the catalogue directly, so the spec decides what
// the browser's fetch answers and watches every call it ever makes
const fetchMock = vi.fn();

const SERVICE_URL = "https://catalog.example.org/csw";

// the registered operation URLs of the catalogue, as the JSON:API includes
// them: stored enum numbers and the upstream endpoint
const OPERATION_URLS = [
  { operation: 50, method: 1, url: SERVICE_URL },
  { operation: 52, method: 1, url: SERVICE_URL },
  { operation: 1, method: 1, url: SERVICE_URL },
];

let record: { id: string } = { id: "catalogue-1" };
const notify = vi.fn();

vi.mock("react-admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("react-admin")>()),
  useRecordContext: () => record,
  useNotify: () => notify,
  useGetOne: () => ({ data: { operationUrls: OPERATION_URLS } }),
}));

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

const renderTab = () => render(context(<CswClientTab />));

const label = (key: string) => `cswClient.${key}`;
const builderLabel = (key: string) => `cswRequestBuilder.${key}`;

const xmlAnswer = (text: string, status = 200) => ({
  status,
  statusText: status === 200 ? "OK" : "Internal Server Error",
  headers: new Headers({ "content-type": "text/xml" }),
  text: async () => text,
});

const sendButton = () =>
  screen.getByRole("button", { name: label("send") });
const cancelButton = () =>
  screen.getByRole("button", { name: label("cancel") });

const sentUrls = (): string[] =>
  fetchMock.mock.calls.map(([url]) => String(url));

const sendPageOne = async (text = getRecordsIsoXml) => {
  fetchMock.mockResolvedValue(xmlAnswer(text));
  fireEvent.click(sendButton());
  await screen.findByText(/^cswClient\.receivedAt/);
};

beforeEach(() => {
  fetchMock.mockReset();
  notify.mockReset();
  record = { id: "catalogue-1" };
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("the catalogue client workspace", () => {
  it("answers no request of its own on navigation", () => {
    renderTab();
    expect(fetchMock).not.toHaveBeenCalled();
    expect(screen.getByText(label("noResponse"))).toBeInTheDocument();
    expect(screen.getByText(label("liveSource"))).toBeInTheDocument();
  });

  it("sends the generated request to the registered operation URL only when asked", async () => {
    renderTab();
    await sendPageOne();

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0];
    expect(String(url)).toContain(SERVICE_URL);
    expect(String(url)).toContain("SERVICE=CSW");
    expect(String(url)).toContain("REQUEST=GetRecords");
    expect(String(url)).toContain("VERSION=2.0.2");
    expect(init.method).toBe("GET");
    expect(init.credentials).toBe("omit");
    expect(init.signal).toBeInstanceOf(AbortSignal);

    // the answer of the sent request is what the viewer shows, with its
    // live source named and its moment of arrival
    expect(screen.getByText("Altlandschaft Hessen")).toBeInTheDocument();
    await screen.findByText(/^cswClient\.receivedAt/);
    expect(screen.getByText(/"status":200/)).toBeInTheDocument();
  });

  it("keeps the request and its answer paired while the form is edited and resends what the form shows", async () => {
    renderTab();
    await sendPageOne();

    fireEvent.change(screen.getByRole("spinbutton", { name: builderLabel("fields.maxRecords") }), {
      target: { value: "999" },
    });
    expect(screen.getByText(label("unsentChanges"))).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(1);

    fireEvent.click(sendButton());
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    expect(sentUrls()[1]).toContain("maxRecords=999");
    await waitFor(() =>
      expect(screen.queryByText(label("unsentChanges"))).toBeNull(),
    );
  });

  it("turns a page as an explicit new request on the sent one", async () => {
    renderTab();
    await sendPageOne();

    fireEvent.click(
      screen.getByRole("button", { name: "cswClient.viewer.next" }),
    );
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    expect(sentUrls()[1]).toContain("startPosition=3");
    expect(sentUrls()[0]).not.toContain("startPosition=3");
  });

  it("sends POST as the generated document to the endpoint and copies it as cURL without a fake GET URL", async () => {
    renderTab();
    fireEvent.mouseDown(screen.getByRole("combobox", { name: builderLabel("fields.method") }));
    fireEvent.click(
      within(screen.getByRole("listbox")).getByRole("option", {
        name: "POST",
      }),
    );

    await sendPageOne();
    const [, init] = fetchMock.mock.calls[0];
    expect(init.method).toBe("POST");
    expect(String(sentUrls()[0])).toBe(SERVICE_URL);
    expect(init.body).toContain("csw:GetRecords");
    expect(init.headers).toMatchObject({ "Content-Type": "application/xml" });

    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(window.navigator, "clipboard", {
      configurable: true,
      value: { writeText },
    });
    expect(sendButton()).toBeEnabled();
    // the GET URL of a POST request is a lie, so the control stays silent
    expect(
      screen.getByRole("button", { name: label("copyUrl") }),
    ).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: label("copyCurl") }));
    await waitFor(() => expect(writeText).toHaveBeenCalled());
    const command = writeText.mock.calls[0][0] as string;
    expect(command).toContain("-X POST");
    expect(command).toContain(`--data-binary '${init.body}'`);
    expect(command).toContain(`'${SERVICE_URL}'`);
    expect(command).not.toMatch(/password|token|authorization/i);
  });

  it("copies the actually generated GET URL without credentials", async () => {
    renderTab();
    await sendPageOne();

    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(window.navigator, "clipboard", {
      configurable: true,
      value: { writeText },
    });
    fireEvent.click(screen.getByRole("button", { name: label("copyUrl") }));
    await waitFor(() => expect(writeText).toHaveBeenCalled());
    expect(writeText.mock.calls[0][0]).toBe(sentUrls()[0]);
    expect(writeText.mock.calls[0][0]).not.toMatch(/password|token/i);
    expect(notify).toHaveBeenCalledWith(label("copyDone"), {
      type: "success",
    });
  });

  it("drops a cancelled request without an answer and keeps the last completed one", async () => {
    renderTab();
    await sendPageOne();

    let rejectLate: (error: unknown) => void = () => {};
    fetchMock.mockImplementation(
      (_url: unknown, init: { signal: AbortSignal }) =>
        new Promise((_resolve, reject) => {
          rejectLate = reject;
          init.signal.addEventListener("abort", () =>
            reject(new DOMException("aborted", "AbortError")),
          );
        }),
    );
    fireEvent.click(sendButton());
    expect(screen.getByText(label("pendingRequest"))).toBeInTheDocument();
    fireEvent.click(cancelButton());
    await waitFor(() =>
      expect(screen.queryByText(label("pendingRequest"))).toBeNull(),
    );

    await act(async () => {
      rejectLate(new DOMException("aborted", "AbortError"));
    });
    expect(fetchMock).toHaveBeenCalledTimes(2);
    // the last completed answer survived its sibling's cancellation
    expect(screen.getByText("Altlandschaft Hessen")).toBeInTheDocument();
  });

  it("refuses a request whose catalogue stays silent past the timeout", async () => {
    vi.useFakeTimers();
    renderTab();
    fetchMock.mockImplementation(
      (_url: unknown, init: { signal: AbortSignal }) =>
        new Promise((_resolve, reject) => {
          init.signal.addEventListener("abort", () =>
            reject(new DOMException("aborted", "AbortError")),
          );
        }),
    );
    fireEvent.click(sendButton());
    expect(screen.getByText(label("pendingRequest"))).toBeInTheDocument();
    // no waitFor here: its polling relies on the very timers under test
    await act(async () => {
      vi.advanceTimersByTime(30001);
    });
    expect(screen.getByText(label("timeout"))).toBeInTheDocument();
    expect(screen.queryByText(label("unsentChanges"))).toBeNull();
  });

  it("names the missing transport without an answer of its own", async () => {
    renderTab();
    fetchMock.mockRejectedValue(new TypeError("Failed to fetch"));
    fireEvent.click(sendButton());
    await screen.findByText(label("networkError"));
    expect(screen.queryByText(/^cswClient\.receivedAt/)).toBeNull();
  });

  it("seeds a record detail request from the viewer without sending it", async () => {
    renderTab();
    await sendPageOne();

    fireEvent.click(
      screen.getAllByRole("button", {
        name: "cswClient.viewer.record.getRecordById",
      })[0],
    );
    expect(fetchMock).toHaveBeenCalledTimes(1);

    const preview = document.querySelector("pre")?.textContent ?? "";
    expect(preview).toContain("REQUEST=GetRecordById");
    expect(preview).toContain(
      encodeURIComponent("urn:example:iso:dataset-1"),
    );

    fireEvent.click(sendButton());
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    expect(sentUrls()[1]).toContain("REQUEST=GetRecordById");
  });

  it("opens a new catalogue as a fresh workspace with the old answer gone", async () => {
    const { rerender } = renderTab();
    await sendPageOne();
    expect(screen.getByText("Altlandschaft Hessen")).toBeInTheDocument();

    record = { id: "catalogue-2" };
    rerender(context(<CswClientTab />));
    expect(screen.queryByText("Altlandschaft Hessen")).toBeNull();
    expect(screen.queryByText(/^cswClient\.receivedAt/)).toBeNull();
    expect(screen.getByText(label("noResponse"))).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});
