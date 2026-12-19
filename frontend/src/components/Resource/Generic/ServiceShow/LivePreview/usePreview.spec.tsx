import { type PropsWithChildren } from "react";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { usePreview } from "./usePreview";
const state = vi.hoisted(() => ({
  request: vi.fn(),
  endpoint: "https://mrmap.test/preview",
}));
vi.mock("../../../../../context/HttpClientContext", () => ({
  API_BASE_URL: "https://mrmap.test",
  useHttpClientContext: () => ({
    api: {
      getOperation: () => ({}),
      getAxiosConfigForOperation: (
        _: string,
        [params, , options]: [object, unknown, object],
      ) => ({ url: state.endpoint, params, ...options }),
      client: { request: state.request },
    },
  }),
}));
vi.mock("../../../../../jsonapi/hooks/useOperation", () => ({
  default: () => ({}),
}));
const wrapper = ({ children }: PropsWithChildren) => (
  <QueryClientProvider
    client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
  >
    {children}
  </QueryClientProvider>
);
beforeEach(() => {
  vi.clearAllMocks();
  state.endpoint = "https://mrmap.test/preview";
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});
describe("catalogue preview requests", () => {
  it("aborts obsolete pages and rejects late results", async () => {
    let finishOld: ((value: object) => void) | undefined;
    state.request.mockImplementation(({ params }) =>
      params.start === 1
        ? new Promise((resolve) => {
            finishOld = resolve;
          })
        : Promise.resolve({ data: { source: "next" } }),
    );
    const client = new QueryClient();
    const result = renderHook(({ start }) => usePreview("CSW", "service", { start }), {
      initialProps: { start: 1 },
      wrapper: ({ children }) => (
        <QueryClientProvider client={client}>{children}</QueryClientProvider>
      ),
    });
    await waitFor(() => expect(state.request).toHaveBeenCalledOnce());
    const signal = state.request.mock.calls[0][0].signal;
    result.rerender({ start: 11 });
    expect(signal.aborted).toBe(true);
    await waitFor(() => expect(result.result.current.data?.source).toBe("next"));
    await act(async () => {
      finishOld?.({ data: { source: "first" } });
    });
    expect(result.result.current.data?.source).toBe("next");
    result.unmount();
  });
  it("debounces rapid page changes and cancels on unmount", async () => {
    const client = new QueryClient();
    const hook = renderHook(({ start }) => usePreview("CSW", "service", { start }), {
      initialProps: { start: 1 },
      wrapper: ({ children }) => (
        <QueryClientProvider client={client}>{children}</QueryClientProvider>
      ),
    });
    hook.rerender({ start: 11 });
    hook.unmount();
    expect(state.request).not.toHaveBeenCalled();
  });
  it("drops work cancelled while the debounce elapses", async () => {
    vi.useFakeTimers();
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    const hook = renderHook(() => usePreview("CSW", "service", { start: 1 }), {
      wrapper: ({ children }) => (
        <QueryClientProvider client={client}>{children}</QueryClientProvider>
      ),
    });
    act(() => {
      // the debounce elapses and the work is withdrawn before it continues
      vi.advanceTimersByTime(250);
      client.cancelQueries({
        queryKey: ["livePreview", "CSW", "service", { start: 1 }],
      });
    });
    await act(async () => {
      vi.advanceTimersByTime(10);
    });
    expect(state.request).not.toHaveBeenCalled();
    hook.unmount();
  });
  it("does not send MrMap credentials to an origin supplied by a schema", async () => {
    state.endpoint = "https://unrelated.test/preview";
    const hook = renderHook(() => usePreview("CSW", "service", { start: 1 }), {
      wrapper,
    });
    await waitFor(() => expect(hook.result.current.error?.code).toBe("denied"));
    expect(state.request).not.toHaveBeenCalled();
  });
  it("maps a refused preview to a distinguishable failure", async () => {
    state.request.mockRejectedValue({ response: { status: 403 } });
    const hook = renderHook(() => usePreview("CSW", "service", { start: 1 }), {
      wrapper,
    });
    await waitFor(() => expect(hook.result.current.error?.code).toBe("denied"));
    hook.unmount();
  });
});
