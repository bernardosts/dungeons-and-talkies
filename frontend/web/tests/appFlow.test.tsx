// App flow integration tests (unit 4c): stream lifecycle, submit wire bodies,
// room_created/room_joined persistence + view switch, join-refusal vs toast
// error routing, rejoin recipe. Fake EventSource/fetch pattern from
// tests/transport.test.ts; no real network.
import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/App";
import { useRoomStore } from "../src/state/roomStore";
import { useRunStore } from "../src/state/runStore";
import { clearSession, clearTokens, savePlayerToken, saveSession } from "../src/api/tokenStore";

// jsdom lacks matchMedia; MotionConfig reducedMotion="user" may query it.
if (!window.matchMedia) {
  window.matchMedia = ((query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addListener: () => {},
    removeListener: () => {},
    addEventListener: () => {},
    removeEventListener: () => {},
    dispatchEvent: () => false,
  })) as unknown as typeof window.matchMedia;
}

// Fake EventSource: records constructed urls, exposes push(json)/close.
class FakeEventSource {
  static instances: FakeEventSource[] = [];
  readonly url: string;
  closed = false;
  onmessage: ((ev: MessageEvent) => void) | null = null;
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
  close(): void {
    this.closed = true;
  }
}

interface FetchCall {
  url: string;
  headers: Record<string, string>;
  body: string;
}

function makeFetch(onCall?: (call: FetchCall) => void): { fn: typeof fetch; calls: FetchCall[] } {
  const calls: FetchCall[] = [];
  const fn = (async (url: string | URL | Request, init?: RequestInit): Promise<Response> => {
    const headers = (init?.headers ?? {}) as Record<string, string>;
    const call: FetchCall = { url: String(url), headers, body: String(init?.body ?? "") };
    calls.push(call);
    if (onCall) {
      onCall(call);
    }
    return { ok: true, status: 200, text: async () => "" } as unknown as Response;
  }) as unknown as typeof fetch;
  return { fn, calls };
}

function installFakes(onCall?: (call: FetchCall) => void): FetchCall[] {
  vi.stubGlobal("EventSource", FakeEventSource as unknown as typeof EventSource);
  const { fn, calls } = makeFetch(onCall);
  vi.stubGlobal("fetch", fn);
  return calls;
}

function fillCreate(name: string, title: string, worldBackground = ""): void {
  const create = screen.getByTestId("create-card");
  const [nameInput, titleInput] = create.querySelectorAll("input");
  const textarea = create.querySelector("textarea");
  if (!nameInput || !titleInput || !textarea) {
    throw new Error("create form fields missing");
  }
  fireEvent.change(nameInput, { target: { value: name } });
  fireEvent.change(titleInput, { target: { value: title } });
  fireEvent.change(textarea, { target: { value: worldBackground } });
  fireEvent.submit(create);
}

beforeEach(() => {
  useRoomStore.getState().reset();
  useRunStore.getState().reset();
  localStorage.clear();
  FakeEventSource.instances = [];
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  clearTokens("room-1");
  clearTokens("room-2");
  clearTokens("room-9");
  clearSession();
});

describe("App stream lifecycle", () => {
  it("(a) opens its own stream on mount BEFORE any POST (no session)", () => {
    installFakes();
    render(<App />);
    // STREAM FIRST (web:167-170): the stream exists, no POST has been issued.
    expect(FakeEventSource.instances).toHaveLength(1);
    expect(FakeEventSource.instances[0]?.url).toMatch(/^\/sse\/[0-9a-f-]{36}$/);
    expect(document.querySelectorAll("form").length).toBeGreaterThan(0);
  });

  it("(g2) with a session present, no stream is opened on mount", () => {
    installFakes();
    saveSession({ room_id: "room-9", title: "The tavern", is_dm: true });
    savePlayerToken("room-9", "tok-9");
    render(<App />);
    // Stream ownership belongs to reconnect() (fresh conn per attempt).
    expect(FakeEventSource.instances).toHaveLength(0);
    expect(screen.getByRole("button", { name: "Rejoin The tavern" })).toBeTruthy();
  });
});

describe("App submit wire bodies", () => {
  it("(b) posts room.create with room_id null and world_background omitted when empty", () => {
    const calls = installFakes();
    render(<App />);
    fillCreate("alice", "Tavern");
    expect(calls).toHaveLength(1);
    expect(calls[0]?.url).toBe("/inbound");
    expect(calls[0]?.headers["X-Conn-Id"]).toBe(FakeEventSource.instances[0]?.url.slice(5));
    expect(JSON.parse(calls[0]?.body ?? "{}")).toEqual({
      type: "room.create",
      name: "alice",
      title: "Tavern",
      room_id: null,
    });
    // Filled world background is included verbatim.
    fillCreate("alice", "Tavern", "rain-soaked cobbles");
    expect(calls).toHaveLength(2);
    expect(JSON.parse(calls[1]?.body ?? "{}")).toEqual({
      type: "room.create",
      name: "alice",
      title: "Tavern",
      world_background: "rain-soaked cobbles",
      room_id: null,
    });
  });

  it("(b2) posts room.join with room_id null (invite code resolves)", () => {
    const calls = installFakes();
    render(<App />);
    const join = screen.getByTestId("join-card");
    const [nameInput, inviteInput] = join.querySelectorAll("input");
    if (!nameInput || !inviteInput) {
      throw new Error("join form fields missing");
    }
    fireEvent.change(nameInput, { target: { value: "bob" } });
    fireEvent.change(inviteInput, { target: { value: "IC-42" } });
    fireEvent.submit(join);
    expect(calls).toHaveLength(1);
    expect(JSON.parse(calls[0]?.body ?? "{}")).toEqual({
      type: "room.join",
      name: "bob",
      invite_code: "IC-42",
      room_id: null,
    });
  });
});

describe("App frame routing", () => {
  it("(c) room_created persists owner token + session, switches to GameTable with InviteCard", () => {
    installFakes();
    render(<App />);
    act(() => {
      FakeEventSource.instances[0]?.push(
        JSON.stringify({
          type: "event",
          seq: 1,
          kind: "room_created",
          room_id: null,
          payload: {
            room_id: "room-1",
            invite_code: "IC-42",
            owner_token: "ot-1",
            owner: { player_id: "owner-1", display_name: "alice" },
            dm_player_id: "dm-1",
            player_id: "owner-1",
            title: "The tavern",
            world_background: null,
            rpg_system: "dnd",
          },
        }),
      );
    });
    // Persisted IMMEDIATELY (web:243-244): token keying per web:241.
    expect(localStorage.getItem("dnt:room-1:owner_token")).toBe("ot-1");
    expect(JSON.parse(localStorage.getItem("dnt.session") ?? "{}")).toEqual({
      room_id: "room-1",
      title: "The tavern",
      is_dm: true,
    });
    // View switched to the table; InviteCard shows the code (DM + code).
    expect(screen.getByTestId("seats")).toBeTruthy();
    expect(screen.getByTestId("invite-code").textContent).toBe("IC-42");
    expect(screen.queryByTestId("create-card")).toBeNull();
  });

  it("(d) room_joined persists player token and switches to GameTable (joiner)", () => {
    installFakes();
    render(<App />);
    act(() => {
      FakeEventSource.instances[0]?.push(
        JSON.stringify({
          type: "event",
          seq: 1,
          kind: "room_joined",
          room_id: null,
          payload: { room_id: "room-2", player_id: "p-2", player_token: "pt-2" },
        }),
      );
    });
    expect(localStorage.getItem("dnt:room-2:player_token")).toBe("pt-2");
    // Ruling: joiners save title "" (unknown at join) and is_dm false.
    expect(JSON.parse(localStorage.getItem("dnt.session") ?? "{}")).toEqual({
      room_id: "room-2",
      title: "",
      is_dm: false,
    });
    expect(screen.getByTestId("seats")).toBeTruthy();
    // Joiner: no invite card (not DM).
    expect(screen.queryByTestId("invite-code")).toBeNull();
  });

  it("(e) join-refusal error frame renders verbatim in the status line, no toast", () => {
    installFakes();
    render(<App />);
    const message = "room is full: room-1";
    act(() => {
      FakeEventSource.instances[0]?.push(
        JSON.stringify({ type: "error", message, room_id: null }),
      );
    });
    expect(screen.getByRole("status").textContent).toBe(message);
    // NEVER rephrased (web:610-612); refusals do not hit the toast stack.
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("(f) other error frame pushes a toast that auto-dismisses after 8s", () => {
    vi.useFakeTimers();
    installFakes();
    render(<App />);
    const message = "internal: harness bookkeeping failed";
    act(() => {
      FakeEventSource.instances[0]?.push(
        JSON.stringify({ type: "error", message, room_id: null }),
      );
    });
    // Sender-only error -> toast stack (role=alert region), not status line.
    expect(screen.getByRole("alert").textContent).toContain(message);
    expect(screen.queryByRole("status")).toBeNull();
    act(() => {
      vi.advanceTimersByTime(8000);
    });
    expect(screen.queryByRole("alert")).toBeNull();
  });
});

describe("App run-scoped routing (U5 D4)", () => {
  function pushRoomCreated(): void {
    act(() => {
      FakeEventSource.instances[0]?.push(
        JSON.stringify({
          type: "event",
          seq: 1,
          kind: "room_created",
          room_id: null,
          payload: {
            room_id: "room-1",
            invite_code: "IC-42",
            owner_token: "ot-1",
            dm_player_id: "owner-1",
            player_id: "owner-1",
            title: "The tavern",
          },
        }),
      );
    });
  }

  it("a started -> complete harness_state sequence drives the ribbon", () => {
    installFakes();
    render(<App />);
    pushRoomCreated();
    expect(screen.getByTestId("ribbon-state").textContent).toBe("turn: idle");
    act(() => {
      FakeEventSource.instances[0]?.push(
        JSON.stringify({ type: "harness_state", state: "started", turn_seq: 1, room_id: null }),
      );
    });
    expect(screen.getByTestId("ribbon-state").textContent).toBe("turn: started");
    act(() => {
      FakeEventSource.instances[0]?.push(
        JSON.stringify({ type: "harness_state", state: "complete", turn_seq: 1, room_id: null }),
      );
    });
    expect(screen.getByTestId("ribbon-state").textContent).toBe("turn: complete");
  });

  it("gate pending opens the ApprovalGate through App (DM)", () => {
    installFakes();
    render(<App />);
    pushRoomCreated();
    act(() => {
      FakeEventSource.instances[0]?.push(
        JSON.stringify({
          type: "pending_approval",
          approval_id: "ap-1",
          tool: "encounter.start",
          summary: "Start a goblin encounter?",
          room_id: null,
        }),
      );
    });
    expect(screen.getByTestId("gate-tool").textContent).toBe("encounter.start");
    expect(screen.getByTestId("gate-approve")).toBeTruthy();
    // The ribbon reflects the gate state too (web:834): with onReopenGate
    // wired (R7), the "gate pending" chip is the reopen button and carries
    // the gated tool.
    expect(screen.getByTestId("ribbon-state").textContent).toBe(
      "turn: gate pending -- encounter.start",
    );
  });

  it("failed run + paired error shows the banner verbatim, not a toast", () => {
    installFakes();
    render(<App />);
    pushRoomCreated();
    const message = "recorded provider error: upstream closed the stream";
    act(() => {
      FakeEventSource.instances[0]?.push(
        JSON.stringify({ type: "harness_state", state: "failed", turn_seq: 1, room_id: null }),
      );
      FakeEventSource.instances[0]?.push(
        JSON.stringify({ type: "error", message, room_id: null }),
      );
    });
    expect(screen.getByTestId("ribbon-state").textContent).toBe("turn: failed");
    expect(screen.getByTestId("failure-banner").textContent).toBe(message);
    // The paired error never hits the sender-only toast stack (web:678-680):
    // exactly one alert region (the banner) exists.
    expect(screen.getAllByRole("alert")).toHaveLength(1);
  });

  it("room_closed event switches the room to read-only replay (R1)", () => {
    installFakes();
    render(<App />);
    pushRoomCreated();
    expect(screen.queryByTestId("closed-note")).toBeNull();
    act(() => {
      // Payload-less signal (room_session.py:638 appends {}).
      FakeEventSource.instances[0]?.push(
        JSON.stringify({ type: "event", seq: 2, kind: "room_closed", room_id: null, payload: {} }),
      );
    });
    expect(screen.getByTestId("closed-note").textContent).toBe(
      "closed room: read-only replay",
    );
    expect(screen.getByTestId("phase-chip").textContent).toBe("CLOSED");
  });
});

describe("App rejoin recipe", () => {
  it("(g) session present -> rejoin click runs auth+resume on a fresh stream -> GameTable", async () => {
    const authOk = {
      type: "auth_ok",
      room_id: "room-9",
      player_id: "p-9",
      is_dm: true,
    };
    // Answer auth with auth_ok on the freshest stream (reconnect owns it;
    // the stream is already open when the auth POST is issued).
    const calls = installFakes((call) => {
      const body: unknown = JSON.parse(call.body);
      if (typeof body === "object" && body !== null && (body as { type?: string }).type === "auth") {
        const latest = FakeEventSource.instances[FakeEventSource.instances.length - 1];
        latest?.push(JSON.stringify(authOk));
      }
    });
    saveSession({ room_id: "room-9", title: "The tavern", is_dm: true });
    savePlayerToken("room-9", "tok-9");
    render(<App />);
    // No stream on mount: reconnect() owns it (fresh conn per attempt).
    expect(FakeEventSource.instances).toHaveLength(0);
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Rejoin The tavern" }));
    });
    expect(FakeEventSource.instances).toHaveLength(1);
    const connId = FakeEventSource.instances[0]?.url.slice(5);
    expect(connId).toMatch(/^[0-9a-f-]{36}$/);
    // auth + resume POSTs observed on the fresh conn id.
    expect(calls).toHaveLength(2);
    expect(calls[0]?.headers["X-Conn-Id"]).toBe(connId);
    expect(JSON.parse(calls[0]?.body ?? "{}")).toEqual({
      type: "auth",
      room_id: "room-9",
      token: "tok-9",
    });
    expect(calls[1]?.headers["X-Conn-Id"]).toBe(connId);
    expect(JSON.parse(calls[1]?.body ?? "{}")).toEqual({
      type: "resume",
      room_id: "room-9",
      seq: 0,
    });
    // Success -> GameTable; the rejoin offer is gone.
    expect(screen.getByTestId("seats")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Rejoin/ })).toBeNull();
  });
});
