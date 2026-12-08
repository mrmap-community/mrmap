import { ReadyState } from "react-use-websocket";

import { render } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import RealtimeBus from "./RealtimeBus";

const state = vi.hoisted(() => ({
  authenticated: true,
  enabled: true,
  // literal 0 = ReadyState.CONNECTING: vi.hoisted runs before the imports,
  // so the enum itself may only be used below, not in here
  readyState: 0 as number,
  socket: {} as Record<string, unknown>,
  url: "" as string,
  // the page's own origin, as HttpClientContext derives it (#1873); the two
  // spellings of the shipped deployment are exercised below
  apiBaseUrl: "http://localhost:8001",
  options: undefined as
    | {
        shouldReconnect?: (event: CloseEvent) => boolean;
        reconnectAttempts?: number;
        reconnectInterval?: (attemptNumber: number) => number;
      }
    | undefined,
  attachRealtimeOnMessage: vi.fn(),
  setRealtimeIsReady: vi.fn(),
}));

vi.mock("react-admin", () => ({
  useAuthState: () => ({ authenticated: state.authenticated }),
  useDataProvider: () => ({
    attachRealtimeOnMessage: state.attachRealtimeOnMessage,
  }),
}));
vi.mock("../../../context/HttpClientContext", () => ({
  useHttpClientContext: () => ({
    setRealtimeIsReady: state.setRealtimeIsReady,
  }),
  // read at render time, so a test may hand the bus another page origin
  get API_BASE_URL() {
    return state.apiBaseUrl;
  },
}));
vi.mock("react-use-websocket", async (importOriginal) => ({
  ...(await importOriginal<object>()),
  default: (
    url: string,
    options: typeof state.options,
    enabled: boolean,
  ) => {
    state.url = url;
    state.options = options;
    state.enabled = enabled;
    return {
      readyState: state.readyState,
      getWebSocket: () => state.socket,
    };
  },
}));

beforeEach(() => {
  state.authenticated = true;
  state.readyState = ReadyState.CONNECTING;
  state.socket = {};
  state.url = "";
  state.apiBaseUrl = "http://localhost:8001";
  state.options = undefined;
  state.enabled = true;
  vi.clearAllMocks();
});

describe("RealtimeBus", () => {
  it("connects without a credential in the URL (#835)", () => {
    render(<RealtimeBus />);
    // the session cookie of the same-origin handshake is the identity; a token
    // here would put a live credential into logs and history
    expect(state.url).toBe("ws://localhost:8001/ws/default/");
    expect(state.url).not.toContain("token");
  });

  it("asks the origin of the page, whichever hostname it was opened under (#1873)", () => {
    // the socket used to be built from VITE_API_BASE_URL / VITE_API_PORT, which
    // made it cross-origin - and unanswerable for CSP connect-src 'self' -
    // whenever the page was opened under another name than the baked one
    state.apiBaseUrl = "http://127.0.0.1:18081";
    render(<RealtimeBus />);
    expect(state.url).toBe("ws://127.0.0.1:18081/ws/default/");

    state.apiBaseUrl = "https://mrmap.example.com";
    render(<RealtimeBus />);
    expect(state.url).toBe("wss://mrmap.example.com/ws/default/");
  });

  it("reconnects every drop, bounded with a capped backoff", () => {
    render(<RealtimeBus />);
    expect(state.options?.shouldReconnect?.({} as CloseEvent)).toBe(true);
    expect(state.options?.reconnectAttempts).toBe(10);
    const intervals = [0, 1, 2, 3, 4, 9].map((attempt) =>
      state.options?.reconnectInterval?.(attempt),
    );
    expect(intervals).toEqual([1000, 2000, 4000, 8000, 10000, 10000]);
  });

  it("hands the new socket to the data provider when a connection opens", () => {
    // a reconnect lands here too: react-use-websocket only swaps the socket,
    // and the data provider replays the live subscriptions over it (see
    // dataProvider.spec.tsx)
    state.readyState = ReadyState.OPEN;
    render(<RealtimeBus />);
    expect(state.attachRealtimeOnMessage).toHaveBeenCalledWith(state.socket);
    expect(state.setRealtimeIsReady).toHaveBeenCalledWith(ReadyState.OPEN);
  });

  it("reports a closed connection so the surfaces fall back to polling", () => {
    // BackgroundActivityPanel polls while the bus is not OPEN - that fallback
    // is what keeps the activity visible when the websocket stays down
    state.readyState = ReadyState.CLOSED;
    render(<RealtimeBus />);
    expect(state.setRealtimeIsReady).toHaveBeenCalledWith(ReadyState.CLOSED);
    expect(state.attachRealtimeOnMessage).not.toHaveBeenCalled();
  });
});
