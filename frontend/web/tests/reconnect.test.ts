// reconnect tests: recipe order (open -> auth -> auth_ok -> resume), fresh conn
// id per attempt, timeout retry + manual handoff, auth-failed frame, lastSeq
// anchoring; frontend-api.md sec 6 (api:81-98), web:190-203. Fakes only.
import { afterEach, describe, expect, it, vi } from "vitest";
import { reconnect } from "../src/api/reconnect";
import { savePlayerToken, clearTokens } from "../src/api/tokenStore";
import type { Transport } from "../src/api/transport";
import type { ClientFrame, ServerFrame } from "../src/wire/frames";

interface Call {
  kind: "open" | "send" | "close";
  connId?: string;
  frame?: ClientFrame;
}

class FakeTransport implements Transport {
  calls: Call[] = [];
  onSend: ((connId: string, frame: ClientFrame) => void) | null = null;
  private subs = new Set<(frame: ServerFrame) => void>();

  open(connId: string): void {
    this.calls.push({ kind: "open", connId });
  }
  async send(connId: string, frame: ClientFrame): Promise<void> {
    this.calls.push({ kind: "send", connId, frame });
    if (this.onSend) {
      this.onSend(connId, frame);
    }
  }
  onFrame(cb: (frame: ServerFrame) => void): () => void {
    this.subs.add(cb);
    return () => {
      this.subs.delete(cb);
    };
  }
  close(): void {
    this.calls.push({ kind: "close" });
  }
  push(frame: ServerFrame): void {
    for (const cb of this.subs) {
      cb(frame);
    }
  }
}

const AUTH_OK: ServerFrame = {
  type: "auth_ok",
  room_id: "room-aabbccddeeff",
  player_id: "player-7c3e9a1f5b2d",
  is_dm: true,
};

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  clearTokens("room-aabbccddeeff");
  clearTokens("room-x");
});

describe("reconnect happy path", () => {
  it("runs open -> auth -> auth_ok -> resume and returns identity", async () => {
    savePlayerToken("room-aabbccddeeff", "tok-123");
    const t = new FakeTransport();
    // Push auth_ok as soon as the auth frame is sent (stream already open).
    t.onSend = (_connId, frame) => {
      if (frame.type === "auth") {
        t.push(AUTH_OK);
      }
    };
    let seqCalls = 0;
    const connIdFactory = (): string => {
      seqCalls += 1;
      return `conn-${seqCalls}`;
    };
    const result = await reconnect({
      transport: t,
      connIdFactory,
      roomId: "room-aabbccddeeff",
      lastSeq: 42,
    });
    // Call order: open, send(auth), send(resume); no close on success.
    expect(t.calls.map((c) => c.kind)).toEqual(["open", "send", "send"]);
    expect(t.calls[0]?.connId).toBe("conn-1");
    const authFrame = t.calls[1]?.frame;
    expect(authFrame?.type).toBe("auth");
    expect(authFrame).toMatchObject({ room_id: "room-aabbccddeeff", token: "tok-123" });
    const resumeFrame = t.calls[2]?.frame;
    expect(resumeFrame?.type).toBe("resume");
    expect(resumeFrame).toMatchObject({ room_id: "room-aabbccddeeff", seq: 42 });
    expect(result).toEqual({
      connId: "conn-1",
      is_dm: true,
      player_id: "player-7c3e9a1f5b2d",
    });
    expect(seqCalls).toBe(1);
  });

  it("sends resume seq 0 when lastSeq is null (whole-log replay)", async () => {
    savePlayerToken("room-x", "tok-456");
    const t = new FakeTransport();
    t.onSend = (_connId, frame) => {
      if (frame.type === "auth") {
        t.push(AUTH_OK);
      }
    };
    await reconnect({
      transport: t,
      roomId: "room-x",
      lastSeq: null,
    });
    const resumeFrame = t.calls[2]?.frame;
    expect(resumeFrame).toMatchObject({ type: "resume", seq: 0 });
  });
});

describe("reconnect auth-failed error frame", () => {
  it("treats an authentication-failed error frame as attempt failure", async () => {
    savePlayerToken("room-x", "bad-tok");
    const t = new FakeTransport();
    t.onSend = (_connId, frame) => {
      if (frame.type === "auth") {
        t.push({
          type: "error",
          message: "authentication failed",
          room_id: null,
        });
      }
    };
    const onManual = vi.fn();
    const result = await reconnect({
      transport: t,
      roomId: "room-x",
      lastSeq: null,
      maxAttempts: 1,
      retryDelays: [0],
      onManual,
    });
    expect(result).toBeNull();
    expect(onManual).toHaveBeenCalled();
    // auth was sent; resume never reached.
    const sentTypes = t.calls.filter((c) => c.kind === "send").map((c) => c.frame?.type);
    expect(sentTypes).toEqual(["auth"]);
  });
});

describe("reconnect onAttempt callback", () => {
  it("reports attempt numbers 1,2,3 across 3 failed attempts", async () => {
    vi.useFakeTimers();
    savePlayerToken("room-x", "tok-onattempt");
    const t = new FakeTransport();
    // No auth_ok is ever pushed: every attempt times out.
    let seqCalls = 0;
    const connIdFactory = (): string => {
      seqCalls += 1;
      return `conn-${seqCalls}`;
    };
    const attempts: number[] = [];
    const pending = reconnect({
      transport: t,
      connIdFactory,
      roomId: "room-x",
      lastSeq: null,
      timeoutMs: 5000,
      retryDelays: [1000, 2000, 4000],
      maxAttempts: 3,
      onAttempt: (n: number) => {
        attempts.push(n);
      },
    });
    // Attempt 0 timeout, backoff, attempt 1, backoff, attempt 2, final backoff.
    await vi.advanceTimersByTimeAsync(5000);
    await vi.advanceTimersByTimeAsync(1000);
    await vi.advanceTimersByTimeAsync(5000);
    await vi.advanceTimersByTimeAsync(2000);
    await vi.advanceTimersByTimeAsync(5000);
    await vi.advanceTimersByTimeAsync(4000);
    expect(await pending).toBeNull();
    expect(attempts).toEqual([1, 2, 3]);
  });
});

describe("reconnect retry policy", () => {
  it("retries on auth timeout, uses a fresh conn id per attempt, then hands off", async () => {
    vi.useFakeTimers();
    savePlayerToken("room-x", "tok-789");
    const t = new FakeTransport();
    // No auth_ok is ever pushed: every attempt times out.
    let seqCalls = 0;
    const connIdFactory = (): string => {
      seqCalls += 1;
      return `conn-${seqCalls}`;
    };
    const onManual = vi.fn();
    const pending = reconnect({
      transport: t,
      connIdFactory,
      roomId: "room-x",
      lastSeq: null,
      timeoutMs: 5000,
      retryDelays: [1000, 2000, 4000],
      maxAttempts: 3,
      onManual,
    });
    // Attempt 0 auth timeout, backoff, attempt 1, backoff, attempt 2, final backoff.
    await vi.advanceTimersByTimeAsync(5000);
    await vi.advanceTimersByTimeAsync(1000);
    await vi.advanceTimersByTimeAsync(5000);
    await vi.advanceTimersByTimeAsync(2000);
    await vi.advanceTimersByTimeAsync(5000);
    await vi.advanceTimersByTimeAsync(4000);
    const result = await pending;
    expect(result).toBeNull();
    expect(onManual).toHaveBeenCalled();
    // Fresh conn id per attempt: 3 attempts -> 3 ids.
    expect(seqCalls).toBe(3);
    const openIds = t.calls.filter((c) => c.kind === "open").map((c) => c.connId);
    expect(openIds).toEqual(["conn-1", "conn-2", "conn-3"]);
    // Stream closed after each failed attempt (3 closes).
    expect(t.calls.filter((c) => c.kind === "close")).toHaveLength(3);
  });
});
