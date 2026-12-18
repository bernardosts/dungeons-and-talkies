// SSE transport: EventSource open + POST /inbound with X-Conn-Id; frontend-api.md
// sec 1-2 (api:36-64), frontend-web.md sec 8 (web:167-214).
// STREAM FIRST (web:167-170): records are born ONLY by GET /sse/{conn_id}; a
// POST /inbound with an unknown conn_id is a 400 and creates no record. Call
// open(connId) BEFORE send() for that conn_id. send() answers 200 with an empty
// body on success; results arrive as frames on the SSE stream (web:210-214).
// Malformed SSE data is warn-and-skipped; frames are never fabricated.
import { parseServerFrame, WireParseError } from "../wire/frames";
import type { ClientFrame, ServerFrame } from "../wire/frames";

export class TransportError extends Error {
  readonly status: number;
  readonly body: string;
  constructor(status: number, message: string, body: string) {
    super(message);
    this.name = "TransportError";
    this.status = status;
    this.body = body;
  }
}

export interface Transport {
  open(connId: string): void;
  send(connId: string, frame: ClientFrame): Promise<void>;
  onFrame(cb: (frame: ServerFrame) => void): () => void;
  close(): void;
}

export interface TransportOptions {
  EventSourceCtor?: typeof EventSource;
  fetchImpl?: typeof fetch;
}

export function createTransport(opts: TransportOptions = {}): Transport {
  const EventSourceCtor = opts.EventSourceCtor ?? EventSource;
  const fetchImpl = opts.fetchImpl ?? fetch;
  const subscribers = new Set<(frame: ServerFrame) => void>();
  let source: EventSource | null = null;

  function emit(frame: ServerFrame): void {
    for (const cb of subscribers) {
      cb(frame);
    }
  }

  return {
    open(connId: string): void {
      // Relative URL: same-origin static frontend (api:36-50).
      if (source !== null) {
        source.close();
      }
      const es = new EventSourceCtor("/sse/" + connId);
      es.onmessage = (ev: MessageEvent): void => {
        const data: string = ev.data;
        let frame: ServerFrame;
        try {
          frame = parseServerFrame(data);
        } catch (err) {
          if (err instanceof WireParseError) {
            // Malformed data: warn and SKIP; never fabricate frames (documented).
            console.warn("transport: skipping malformed SSE frame:", err.message);
            return;
          }
          throw err;
        }
        emit(frame);
      };
      source = es;
    },
    async send(connId: string, frame: ClientFrame): Promise<void> {
      const res = await fetchImpl("/inbound", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Conn-Id": connId,
        },
        body: JSON.stringify(frame),
      });
      if (!res.ok) {
        // Non-2xx (e.g. 400 unknown conn id): surface status + body message.
        let message = res.statusText;
        let body = "";
        try {
          body = await res.text();
          const parsed: unknown = JSON.parse(body);
          if (typeof parsed === "object" && parsed !== null && "error" in parsed) {
            const detail = (parsed as { error?: unknown }).error;
            if (typeof detail === "string") {
              message = detail;
            }
          }
        } catch {
          // Body unreadable: keep statusText as the message.
        }
        throw new TransportError(res.status, message, body);
      }
      // 200 empty body = success; results arrive via SSE (web:210-214).
    },
    onFrame(cb: (frame: ServerFrame) => void): () => void {
      subscribers.add(cb);
      return () => {
        subscribers.delete(cb);
      };
    },
    close(): void {
      if (source !== null) {
        source.close();
        source = null;
      }
    },
  };
}
