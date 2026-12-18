// tokenStore tests: round-trip, precedence, clear, storage-denied paths;
// frontend-api.md sec 3.13 (api:93-96). jsdom provides localStorage.
import { afterEach, describe, expect, it, vi } from "vitest";
import { clearTokens, loadToken, saveOwnerToken, savePlayerToken } from "../src/api/tokenStore";

afterEach(() => {
  vi.restoreAllMocks();
  clearTokens();
});

describe("tokenStore round-trip", () => {
  it("saves and loads the owner token", () => {
    saveOwnerToken("owner-tok-123");
    expect(loadToken()).toEqual({ kind: "owner", token: "owner-tok-123" });
  });

  it("saves and loads the player token", () => {
    savePlayerToken("player-tok-456");
    expect(loadToken()).toEqual({ kind: "player", token: "player-tok-456" });
  });

  it("prefers owner over player when both are saved", () => {
    savePlayerToken("player-tok-456");
    saveOwnerToken("owner-tok-123");
    expect(loadToken()).toEqual({ kind: "owner", token: "owner-tok-123" });
    clearTokens();
    saveOwnerToken("owner-tok-789");
    savePlayerToken("player-tok-999");
    expect(loadToken()).toEqual({ kind: "owner", token: "owner-tok-789" });
  });

  it("replaces the previous token of the same kind (v1 single-room single-client)", () => {
    saveOwnerToken("first");
    saveOwnerToken("second");
    expect(loadToken()).toEqual({ kind: "owner", token: "second" });
  });

  it("preserves the token value exactly (no transformation)", () => {
    const raw = 'a b"c:{}[]<>!@#$%^&*()_+-=/\\|`;~ 0123456789 ';
    savePlayerToken(raw);
    expect(loadToken()?.token).toBe(raw);
  });
});

describe("tokenStore clear", () => {
  it("clearTokens empties the store", () => {
    saveOwnerToken("owner-tok-123");
    savePlayerToken("player-tok-456");
    clearTokens();
    expect(loadToken()).toBeNull();
  });
});

describe("tokenStore empty", () => {
  it("returns null when nothing was saved", () => {
    expect(loadToken()).toBeNull();
  });
});

describe("tokenStore storage-denied paths", () => {
  it("save does not throw when setItem throws", () => {
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("storage denied");
    });
    expect(() => saveOwnerToken("tok")).not.toThrow();
    expect(() => savePlayerToken("tok")).not.toThrow();
  });

  it("loadToken returns null when getItem throws", () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("storage denied");
    });
    expect(loadToken()).toBeNull();
  });

  it("clearTokens does not throw when storage throws", () => {
    vi.spyOn(Storage.prototype, "removeItem").mockImplementation(() => {
      throw new Error("storage denied");
    });
    expect(() => clearTokens()).not.toThrow();
  });
});
