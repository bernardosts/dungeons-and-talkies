// Unit 9b character-flow frontend tests: the characters_available store fold,
// the unbound picker (list + create form), chat gating with the visible
// reason, the ErrorToast race route, and the roster bound state. Fixtures are
// server frames folded through roomStore.applyFrame (components are folds over
// frames); wire strings are the SHIPPED backend vocabulary (host_bridge.py
// unit 9a handlers, frontend-api.md 3.14/3.15/4.2).
import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/App";
import { useRoomStore } from "../src/state/roomStore";
import { useRunStore } from "../src/state/runStore";
import { GameTable } from "../src/components/gameTable";
import type { Transport } from "../src/api/transport";
import type { ClientFrame, ServerFrame } from "../src/wire/frames";

// jsdom matchMedia: force the collapsed path (roster behind its toggle) so
// roster assertions are deterministic (same stub as gameTable.test.tsx).
function matchMediaStub(matches: boolean): typeof window.matchMedia {
  return ((query: string) => ({
    matches,
    media: query,
    onchange: null,
    addListener: () => {},
    removeListener: () => {},
    addEventListener: () => {},
    removeEventListener: () => {},
    dispatchEvent: () => false,
  })) as unknown as typeof window.matchMedia;
}

window.matchMedia = matchMediaStub(false);

function roomCreatedAlice(): ServerFrame {
  return {
    type: "event",
    seq: 1,
    kind: "room_created",
    room_id: null,
    payload: {
      room_id: "room-1",
      title: "The tavern",
      dm_player_id: "dm-1",
      player_id: "owner-1",
      invite_code: "IC-42",
      owner_token: "ot",
      owner: { player_id: "owner-1", display_name: "alice" },
    },
  };
}

function membership(identity: string, characterId: string | null, seq = 2): ServerFrame {
  return {
    type: "event",
    seq,
    kind: "membership_changed",
    room_id: null,
    payload: { identity, character_id: characterId },
  };
}

// Unit 9c live-bind frame: membership_changed with a roster SNAPSHOT payload
// ({roster: {identity: character_id-or-null}}), fanned room-wide on
// join/select/create (host_bridge.py). For the binder, THIS frame is the
// server truth of the bind (the D2 capture source).
function rosterSnapshot(roster: Record<string, string | null>, seq = 2): ServerFrame {
  return {
    type: "event",
    seq,
    kind: "membership_changed",
    room_id: null,
    payload: { roster },
  };
}

// characters_available carries a REUSED anchor-neutral seq (api 4.2): the
// default below mirrors the join-time push (latest store seq at fan-out).
function charactersAvailable(characters: unknown[], seq = 1): ServerFrame {
  return {
    type: "event",
    seq,
    kind: "characters_available",
    room_id: null,
    payload: { characters },
  };
}

const THORIN = { id: "char-1", name: "Thorin", class: "fighter", level: 3 };

function fakeTransport(): Transport & { sent: ClientFrame[] } {
  const sent: ClientFrame[] = [];
  return {
    sent,
    open: () => {},
    send: (_connId: string, frame: ClientFrame): Promise<void> => {
      sent.push(frame);
      return Promise.resolve();
    },
    onFrame: () => () => {},
    close: () => {},
  };
}

function state() {
  return useRoomStore.getState();
}

// Unbound local player: room + identity + null binding + the picker list.
function foldUnbound(): void {
  act(() => {
    state().applyFrame(roomCreatedAlice());
    state().applyFrame(membership("alice", null));
    state().applyFrame(charactersAvailable([THORIN]));
  });
}

beforeEach(() => {
  state().reset();
  useRunStore.getState().reset();
  vi.restoreAllMocks();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("roomStore characters_available fold", () => {
  it("replaces the snapshot list on every fan-out, even at the SAME reused seq", () => {
    act(() => {
      state().applyFrame(charactersAvailable([THORIN, { id: "char-2", name: "Pip" }], 5));
    });
    expect(state().characters).toEqual([
      { id: "char-1", name: "Thorin", class: "fighter", level: 3 },
      { id: "char-2", name: "Pip", class: null, level: null },
    ]);
    // The select re-fan proves a bind landed: same seq, smaller list. A
    // seq-dedupe would wrongly drop this update.
    act(() => {
      state().applyFrame(charactersAvailable([{ id: "char-2", name: "Pip" }], 5));
    });
    expect(state().characters).toEqual([{ id: "char-2", name: "Pip", class: null, level: null }]);
  });

  it("skips malformed entries and non-object payloads (defensive fold)", () => {
    act(() => {
      state().applyFrame(charactersAvailable([THORIN, { id: "char-3" }, "nope"], 1));
    });
    expect(state().characters.map((c) => c.id)).toEqual(["char-1"]);
    act(() => {
      state().applyFrame({ type: "event", seq: 1, kind: "characters_available", room_id: null, payload: {} });
    });
    // A payload without the characters array leaves the list untouched.
    expect(state().characters.map((c) => c.id)).toEqual(["char-1"]);
  });

  it("reset clears the picker list and the captured bound character", () => {
    foldUnbound();
    act(() => {
      // The bind fact arrives via the folded roster snapshot (unit 9c).
      state().applyFrame(rosterSnapshot({ alice: "char-1" }, 2));
    });
    expect(state().myCharacter).toEqual({ name: "Thorin", class: "fighter", level: 3 });
    state().reset();
    expect(state().characters).toEqual([]);
    expect(state().myCharacter).toBeNull();
  });
});

describe("character picker (unbound surface)", () => {
  it("renders for the unbound player with the list from the folded event", () => {
    foldUnbound();
    render(<GameTable transport={fakeTransport()} connId="conn-1" />);
    expect(screen.getByTestId("character-picker")).toBeTruthy();
    expect(screen.getByTestId("picker-caption").textContent).toBe(
      "choose a character to join the scene",
    );
    // name + class + level from the event payload.
    expect(screen.getByTestId("picker-entry-char-1").textContent).toContain("Thorin");
    expect(screen.getByTestId("picker-entry-char-1").textContent).toContain("fighter");
    expect(screen.getByTestId("picker-entry-char-1").textContent).toContain("Lv 3");
  });

  it("stays hidden once the local identity is bound", () => {
    foldUnbound();
    act(() => {
      state().applyFrame(membership("alice", "char-1", 3));
    });
    render(<GameTable transport={fakeTransport()} connId="conn-1" />);
    expect(screen.queryByTestId("character-picker")).toBeNull();
  });

  it("select sends character_select with room_id + character_id; NO capture on resolution alone", async () => {
    foldUnbound();
    const transport = fakeTransport();
    render(<GameTable transport={transport} connId="conn-1" />);
    await act(async () => {
      fireEvent.click(screen.getByTestId("picker-select-char-1"));
    });
    expect(transport.sent).toEqual([
      { type: "character_select", room_id: "room-1", character_id: "char-1" },
    ]);
    // D2: HTTP acceptance proves nothing -- the bind fact has NOT arrived,
    // so nothing is captured and the gating stays shut.
    expect(state().myCharacter).toBeNull();
    expect((screen.getByTestId("composer-input") as HTMLInputElement).disabled).toBe(true);
    expect(screen.getByTestId("chat-disabled-reason").textContent).toBe(
      "character required -- create or select one",
    );
  });

  it("create form: name required; valid submit sends name/template/data; bad JSON refuses inline", async () => {
    foldUnbound();
    const transport = fakeTransport();
    render(<GameTable transport={transport} connId="conn-1" />);
    const submit = screen.getByTestId("create-submit");
    // Empty name: nothing sends.
    expect((submit as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(screen.getByTestId("create-name"), { target: { value: "Pip" } });
    expect((submit as HTMLButtonElement).disabled).toBe(false);
    // Invalid data JSON: inline error, still disabled, nothing sent.
    fireEvent.change(screen.getByTestId("create-data"), { target: { value: '{"hp":' } });
    expect(screen.getByTestId("create-data-error").textContent).toBe("data must be valid JSON");
    expect((submit as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(screen.getByTestId("create-data"), { target: { value: '{"hp":9}' } });
    expect(screen.queryByTestId("create-data-error")).toBeNull();
    fireEvent.change(screen.getByTestId("create-template"), { target: { value: "thief" } });
    await act(async () => {
      fireEvent.submit(screen.getByTestId("character-create"));
    });
    expect(transport.sent).toEqual([
      {
        type: "character_create",
        room_id: "room-1",
        name: "Pip",
        template: "thief",
        data: { hp: 9 },
      },
    ]);
    // D2: NO capture on resolution alone -- the bind fact is the server
    // frame, not the accepted POST.
    expect(state().myCharacter).toBeNull();
  });
});

describe("bind fact via folded membership_changed (unit 9c wire)", () => {
  it("the roster snapshot binds the local identity: gating opens, the roster row upgrades, myCharacter captured", async () => {
    foldUnbound();
    const transport = fakeTransport();
    render(<GameTable transport={transport} connId="conn-1" />);
    // The picker claims a character; the send resolves WITHOUT any capture
    // (HTTP acceptance is not the bind fact).
    await act(async () => {
      fireEvent.click(screen.getByTestId("picker-select-char-1"));
    });
    expect(state().myCharacter).toBeNull();
    // The server frame lands: membership_changed roster snapshot (unit 9c)
    // shows alice bound -- THAT is the bind fact.
    act(() => {
      state().applyFrame(rosterSnapshot({ alice: "char-1" }, 3));
    });
    // Gating + picker visibility key off the SAME folded fact.
    expect((screen.getByTestId("composer-input") as HTMLInputElement).disabled).toBe(false);
    expect(screen.queryByTestId("chat-disabled-reason")).toBeNull();
    expect(screen.queryByTestId("character-picker")).toBeNull();
    // myCharacter captured from the folded frame (display data: the pre-bind
    // picker list still holds the claimed entry at fold time).
    expect(state().myCharacter).toEqual({ name: "Thorin", class: "fighter", level: 3 });
    // The roster row upgrades to the captured name; 'You' badge kept.
    fireEvent.click(screen.getByRole("button", { name: "Roster" }));
    const panel = screen.getByRole("complementary", { name: "roster" });
    expect(panel.textContent).toContain("Thorin");
    expect(panel.textContent).not.toContain("no character");
    expect(screen.getAllByTestId("you-badge")).toHaveLength(1);
  });

  it("a create bind whose id is absent from the wire leaves myCharacter null (raw-id fallback)", () => {
    foldUnbound();
    act(() => {
      // The create re-fan's list excludes the bound id; the name never rode
      // any frame (api 4.2), so the fold-time lookup misses.
      state().applyFrame(charactersAvailable([], 2));
      state().applyFrame(rosterSnapshot({ alice: "char-9" }, 3));
    });
    expect(state().myCharacter).toBeNull();
    // The bind fact still lands: gating opens off the roster fold.
    expect(state().roster.alice).toBe("char-9");
  });
});

describe("chat gating while unbound", () => {
  it("disables the composer WITH the reason, then re-enables once the binding lands", () => {
    foldUnbound();
    render(<GameTable transport={fakeTransport()} connId="conn-1" />);
    const input = screen.getByTestId("composer-input") as HTMLInputElement;
    expect(input.disabled).toBe(true);
    expect(input.getAttribute("title")).toBe("character required -- create or select one");
    expect(screen.getByTestId("chat-disabled-reason").textContent).toBe(
      "character required -- create or select one",
    );
    // The server fold lands: membership_changed roster snapshot (unit 9c)
    // binds the local identity.
    act(() => {
      state().applyFrame(rosterSnapshot({ alice: "char-1" }, 3));
    });
    expect((screen.getByTestId("composer-input") as HTMLInputElement).disabled).toBe(false);
    expect(screen.queryByTestId("chat-disabled-reason")).toBeNull();
  });
});

describe("roster bound state", () => {
  it("the local row shows the captured character name after binding; 'You' badge kept", async () => {
    foldUnbound();
    const transport = fakeTransport();
    render(<GameTable transport={transport} connId="conn-1" />);
    // Unbound: the row says "no character".
    fireEvent.click(screen.getByRole("button", { name: "Roster" }));
    expect(screen.getByText("no character")).toBeTruthy();
    // Select resolves WITHOUT capture (D2), then the roster-snapshot fold
    // lands the binding.
    await act(async () => {
      fireEvent.click(screen.getByTestId("picker-select-char-1"));
    });
    act(() => {
      state().applyFrame(rosterSnapshot({ alice: "char-1" }, 3));
    });
    const panel = screen.getByRole("complementary", { name: "roster" });
    expect(panel.textContent).toContain("Thorin");
    expect(panel.textContent).not.toContain("no character");
    expect(screen.getAllByTestId("you-badge")).toHaveLength(1);
    expect(transport.sent).toHaveLength(1);
  });

  it("bound rows for OTHER identities keep the raw-id rendering (wire carries no names)", () => {
    act(() => {
      state().applyFrame(membership("bob", "char-7"));
    });
    render(<GameTable />);
    fireEvent.click(screen.getByRole("button", { name: "Roster" }));
    expect(screen.getByRole("complementary", { name: "roster" }).textContent).toContain("char-7");
  });
});

describe("ErrorToast race route", () => {
  it("a backend Error frame (character not available) renders in the toast stack", async () => {
    class FakeEventSource {
      static instances: FakeEventSource[] = [];
      onmessage: ((ev: MessageEvent) => void) | null = null;
      // The constructor argument (stream url) is unused here; omitting the
      // parameter keeps the no-unused-vars rule happy (transport passes one).
      constructor() {
        FakeEventSource.instances.push(this);
      }
      push(json: string): void {
        this.onmessage?.({ data: json } as unknown as MessageEvent);
      }
      close(): void {}
    }
    vi.stubGlobal("EventSource", FakeEventSource as unknown as typeof EventSource);
    vi.stubGlobal(
      "fetch",
      (async () => ({ ok: true, status: 200, text: async () => "" })) as unknown as typeof fetch,
    );
    render(<App />);
    // App's own stream (no session) carries the backend Error frame verbatim.
    await act(async () => {
      FakeEventSource.instances[0]?.push(
        JSON.stringify({
          type: "error",
          message: "character not available: choose an id from characters_available",
          room_id: null,
        }),
      );
    });
    expect(
      screen.getByText("character not available: choose an id from characters_available"),
    ).toBeTruthy();
  });
});