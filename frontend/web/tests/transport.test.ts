// transport tests: stream-first open, SSE delivery, malformed-skip, POST /inbound
// shape, 400 -> TransportError; frontend-api.md sec 1-2 (api:36-64), web:167-214.
// Fakes only: no real network.
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createTransport, TransportError } from "../src/api/transport";
import type { ServerFrame } from "../src/wire/frames";

// Fake EventSource: records constructed urls, exposes push(json)/error()/close.
class FakeEventSource {
  static instances: FakeEventSource[] = [];
  readonly url: string;
  closed = false;
  errored = false;
  onmessage: ((ev: MessageEvent) => void) | null = null;
  onerror: ((ev: Event) => void) | null = null;
  onopen: ((ev: Event) => void) | null = null;
  constructor(url: string) {
    this.url = url;
    FakeEventSource.instances.push(this);
  }
  push(json: string): void {
    const ev = { data: json } as unknown as MessageEvent;
    if (this.onmessage) {
      this.onmessage(ev);
    }
  }
  error(): void {
    this.errored = true;
    if (this.onerror) {
      this.onerror(new Event("error"));
    }
  }
  close(): void {
    this.closed = true;
  }
}

interface FetchCall {
  url: string;
  headers: Record<string, string>;
  body: string;
}

interface FakeResponse {
  ok: boolean;
  status: number;
  statusText?: string;
  body?: string;
}

function makeFetch(responses: FakeResponse[]): {
  fn: typeof fetch;
  calls: FetchCall[];
} {
  const calls: FetchCall[] = [];
  let idx = 0;
  const fn = (async (url: string | URL | Request, init?: RequestInit): Promise<Response> => {
    const headers = (init?.headers ?? {}) as Record<string, string>;
    calls.push({ url: String(url), headers, body: String(init?.body ?? "") });
    const r = responses[Math.min(idx, responses.length - 1)] as FakeResponse;
    idx += 1;
    return {
      ok: r.ok,
      status: r.status,
      statusText: r.statusText ?? "",
      text: async () => r.body ?? "",
    } as unknown as Response;
  }) as unknown as typeof fetch;
  return { fn, calls };
}

const ES_CTOR = FakeEventSource as unknown as typeof EventSource;

beforeEach(() => {
  FakeEventSource.instances = [];
  vi.restoreAllMocks();
});

describe("transport.open (stream-first)", () => {
  it("constructs EventSource at /sse/<id> before any fetch", () => {
    const { fn, calls } = makeFetch([{ ok: true, status: 200 }]);
    const transport = createTransport({ EventSourceCtor: ES_CTOR, fetchImpl: fn });
    transport.open("conn-1");
    expect(FakeEventSource.instances).toHaveLength(1);
    expect(FakeEventSource.instances[0]?.url).toBe("/sse/conn-1");
    // No POST has been issued yet: records are born ONLY by GET /sse (web:167-170).
    expect(calls).toHaveLength(0);
  });

  it("delivers parsed frames to subscribers (narration fixture api:434)", () => {
    const { fn } = makeFetch([{ ok: true, status: 200 }]);
    const transport = createTransport({ EventSourceCtor: ES_CTOR, fetchImpl: fn });
    const received: ServerFrame[] = [];
    transport.onFrame((f) => received.push(f));
    transport.open("conn-2");
    FakeEventSource.instances[0]?.push('{"room_id":null,"text":"You enter the tavern.","type":"narration"}');
    expect(received).toEqual([
      { type: "narration", text: "You enter the tavern.", room_id: null },
    ]);
  });

  it("warns and skips malformed data without throwing or fabricating a frame", () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const { fn } = makeFetch([{ ok: true, status: 200 }]);
    const transport = createTransport({ EventSourceCtor: ES_CTOR, fetchImpl: fn });
    const received: ServerFrame[] = [];
    transport.onFrame((f) => received.push(f));
    transport.open("conn-3");
    expect(() => FakeEventSource.instances[0]?.push("not json")).not.toThrow();
    expect(received).toHaveLength(0);
    expect(warn).toHaveBeenCalled();
  });
});

describe("transport.send (POST /inbound)", () => {
  it("posts X-Conn-Id header and JSON body to /inbound", async () => {
    const { fn, calls } = makeFetch([{ ok: true, status: 200 }]);
    const transport = createTransport({ EventSourceCtor: ES_CTOR, fetchImpl: fn });
    await transport.send("conn-9", { type: "chat", room_id: "room-1", text: "hi" });
    expect(calls).toHaveLength(1);
    expect(calls[0]?.url).toBe("/inbound");
    expect(calls[0]?.headers["X-Conn-Id"]).toBe("conn-9");
    expect(JSON.parse(calls[0]?.body ?? "{}")).toEqual({
      type: "chat",
      room_id: "room-1",
      text: "hi",
    });
  });

  it("throws TransportError with status and body message on 400", async () => {
    const { fn } = makeFetch([
      {
        ok: false,
        status: 400,
        body: JSON.stringify({ error: "missing or unknown connection id (X-Conn-Id)" }),
      },
    ]);
    const transport = createTransport({ EventSourceCtor: ES_CTOR, fetchImpl: fn });
    let caught: unknown = null;
    try {
      await transport.send("bad-conn", { type: "chat", room_id: "r", text: "x" });
    } catch (err) {
      caught = err;
    }
    expect(caught).toBeInstanceOf(TransportError);
    expect((caught as TransportError).status).toBe(400);
    expect((caught as TransportError).message).toBe(
      "missing or unknown connection id (X-Conn-Id)",
    );
  });
});
