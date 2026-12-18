// tokenStore tests: per-room keying (web:241 "dnt:<room_id>:owner_token|player_token"),
// session record round-trip (web:618-620 ruling), storage-denied paths;
// frontend-api.md sec 3.13 (api:93-96). jsdom provides localStorage.
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  clearSession,
  clearTokens,
  loadSession,
  loadToken,
  saveOwnerToken,
  savePlayerToken,
  saveSession,
} from "../src/api/tokenStore";

const ROOM_A = "room-aabbccddeeff";
const ROOM_B = "room-112233445566";

afterEach(() => {
  vi.restoreAllMocks();
  clearTokens(ROOM_A);
  clearTokens(ROOM_B);
  clearSession();
});

describe("tokenStore round-trip (per-room)", () => {
  it("saves and loads the owner token", () => {
    saveOwnerToken(ROOM_A, "owner-tok-123");
    expect(loadToken(ROOM_A)).toEqual({ kind: "owner", token: "owner-tok-123" });
  });

  it("saves and loads the player token", () => {
    savePlayerToken(ROOM_A, "player-tok-456");
    expect(loadToken(ROOM_A)).toEqual({ kind: "player", token: "player-tok-456" });
  });

  it("prefers owner over player when both are saved for the room", () => {
    savePlayerToken(ROOM_A, "player-tok-456");
    saveOwnerToken(ROOM_A, "owner-tok-123");
    expect(loadToken(ROOM_A)).toEqual({ kind: "owner", token: "owner-tok-123" });
    clearTokens(ROOM_A);
    saveOwnerToken(ROOM_A, "owner-tok-789");
    savePlayerToken(ROOM_A, "player-tok-999");
    expect(loadToken(ROOM_A)).toEqual({ kind: "owner", token: "owner-tok-789" });
  });

  it("replaces the previous token of the same kind for the room", () => {
    saveOwnerToken(ROOM_A, "first");
    saveOwnerToken(ROOM_A, "second");
    expect(loadToken(ROOM_A)).toEqual({ kind: "owner", token: "second" });
  });

  it("preserves the token value exactly (no transformation)", () => {
    const raw = 'a b"c:{}[]<>!@#$%^&*()_+-=/\\|`;~ 0123456789 ';
    savePlayerToken(ROOM_A, raw);
    expect(loadToken(ROOM_A)?.token).toBe(raw);
  });

  it("keeps rooms independent (no collision across rooms)", () => {
    // DM identity for room A, player identity for room B (web:241-242).
    saveOwnerToken(ROOM_A, "owner-a");
    savePlayerToken(ROOM_B, "player-b");
    expect(loadToken(ROOM_A)).toEqual({ kind: "owner", token: "owner-a" });
    expect(loadToken(ROOM_B)).toEqual({ kind: "player", token: "player-b" });
  });

  it("returns null for a room with no stored token", () => {
    expect(loadToken("room-unknown")).toBeNull();
  });
});

describe("tokenStore clear", () => {
  it("clearTokens clears only the given room", () => {
    saveOwnerToken(ROOM_A, "owner-a");
    savePlayerToken(ROOM_A, "player-a");
    savePlayerToken(ROOM_B, "player-b");
    clearTokens(ROOM_A);
    expect(loadToken(ROOM_A)).toBeNull();
    expect(loadToken(ROOM_B)).toEqual({ kind: "player", token: "player-b" });
  });
});

describe("tokenStore session record", () => {
  it("round-trips room_id/title/is_dm exactly", () => {
    const session = { room_id: ROOM_A, title: "The tavern", is_dm: true };
    saveSession(session);
    expect(loadSession()).toEqual(session);
    saveSession({ room_id: ROOM_B, title: "Sea legs", is_dm: false });
    expect(loadSession()).toEqual({ room_id: ROOM_B, title: "Sea legs", is_dm: false });
  });

  it("returns null when no session was saved", () => {
    expect(loadSession()).toBeNull();
  });

  it("returns null on malformed JSON", () => {
    localStorage.setItem("dnt.session", "{not json");
    expect(loadSession()).toBeNull();
  });

  it("returns null on a valid JSON record with the wrong shape", () => {
    localStorage.setItem("dnt.session", '{"room_id": 1, "title": "x", "is_dm": true}');
    expect(loadSession()).toBeNull();
  });

  it("clearSession removes the record", () => {
    saveSession({ room_id: ROOM_A, title: "T", is_dm: false });
    clearSession();
    expect(loadSession()).toBeNull();
  });
});

describe("tokenStore storage-denied paths", () => {
  it("save does not throw when setItem throws", () => {
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("storage denied");
    });
    expect(() => saveOwnerToken(ROOM_A, "tok")).not.toThrow();
    expect(() => savePlayerToken(ROOM_A, "tok")).not.toThrow();
    expect(() => saveSession({ room_id: ROOM_A, title: "T", is_dm: true })).not.toThrow();
  });

  it("loadToken returns null when getItem throws", () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("storage denied");
    });
    expect(loadToken(ROOM_A)).toBeNull();
  });

  it("loadSession returns null when getItem throws", () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("storage denied");
    });
    expect(loadSession()).toBeNull();
  });

  it("clearTokens does not throw when storage throws", () => {
    vi.spyOn(Storage.prototype, "removeItem").mockImplementation(() => {
      throw new Error("storage denied");
    });
    expect(() => clearTokens(ROOM_A)).not.toThrow();
    expect(() => clearSession()).not.toThrow();
  });
});
