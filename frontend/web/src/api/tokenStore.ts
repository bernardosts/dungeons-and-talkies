// Browser persistence of owner_token/player_token; frontend-api.md sec 3.13.
// api:93-96: the token is issued exactly once and NEVER re-sent by the
// server; persist it the moment received -- a lost token means a lost
// identity (no recovery path in v1). v1 is single-room single-client:
// one token pair at a time; saving replaces the previous token.
const OWNER_KEY = "dnt.owner_token";
const PLAYER_KEY = "dnt.player_token";

function safeSetItem(key: string, value: string): void {
  try {
    localStorage.setItem(key, value);
  } catch {
    // Storage denied (private mode/blocked storage): no-op, never throw.
  }
}

export function saveOwnerToken(token: string): void {
  safeSetItem(OWNER_KEY, token);
}

export function savePlayerToken(token: string): void {
  safeSetItem(PLAYER_KEY, token);
}

export function loadToken(): { kind: "owner" | "player"; token: string } | null {
  // Owner takes precedence when both are present (v1 single-room, single-client).
  try {
    const owner = localStorage.getItem(OWNER_KEY);
    if (owner !== null) {
      return { kind: "owner", token: owner };
    }
    const player = localStorage.getItem(PLAYER_KEY);
    if (player !== null) {
      return { kind: "player", token: player };
    }
    return null;
  } catch {
    // Storage denied (private mode/blocked storage): no token recoverable.
    return null;
  }
}

export function clearTokens(): void {
  try {
    localStorage.removeItem(OWNER_KEY);
    localStorage.removeItem(PLAYER_KEY);
  } catch {
    // Storage denied: no-op, never throw.
  }
}
