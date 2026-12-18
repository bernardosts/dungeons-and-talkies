// Browser persistence of owner_token/player_token + session record;
// frontend-api.md sec 3.13 (api:92-96), frontend-web.md sec 5.2 (web:240-244).
// Keying (web:241): "dnt:<room_id>:owner_token" / "dnt:<room_id>:player_token"
// so one browser can hold DM identity for one room and player identity for
// another without collision. api:93-96: the token is issued exactly once and
// NEVER re-sent by the server; persist it the moment received -- a lost token
// means a lost identity (no recovery path in v1). The session record
// ("dnt.session": {room_id, title, is_dm}) powers the "Rejoin <room title>"
// offer (web:618-620); title storage itself is a ruling, not a spec mandate.
export interface StoredSession {
  room_id: string;
  title: string;
  is_dm: boolean;
}

const SESSION_KEY = "dnt.session";

function ownerTokenKey(roomId: string): string {
  return `dnt:${roomId}:owner_token`;
}

function playerTokenKey(roomId: string): string {
  return `dnt:${roomId}:player_token`;
}

function safeSetItem(key: string, value: string): void {
  try {
    localStorage.setItem(key, value);
  } catch {
    // Storage denied (private mode/blocked storage): no-op, never throw.
  }
}

export function saveOwnerToken(roomId: string, token: string): void {
  safeSetItem(ownerTokenKey(roomId), token);
}

export function savePlayerToken(roomId: string, token: string): void {
  safeSetItem(playerTokenKey(roomId), token);
}

export function loadToken(roomId: string): { kind: "owner" | "player"; token: string } | null {
  // Owner takes precedence when both kinds are present for the room.
  try {
    const owner = localStorage.getItem(ownerTokenKey(roomId));
    if (owner !== null) {
      return { kind: "owner", token: owner };
    }
    const player = localStorage.getItem(playerTokenKey(roomId));
    if (player !== null) {
      return { kind: "player", token: player };
    }
    return null;
  } catch {
    // Storage denied (private mode/blocked storage): no token recoverable.
    return null;
  }
}

export function clearTokens(roomId: string): void {
  try {
    localStorage.removeItem(ownerTokenKey(roomId));
    localStorage.removeItem(playerTokenKey(roomId));
  } catch {
    // Storage denied: no-op, never throw.
  }
}

export function saveSession(session: StoredSession): void {
  safeSetItem(SESSION_KEY, JSON.stringify(session));
}

export function loadSession(): StoredSession | null {
  try {
    const raw = localStorage.getItem(SESSION_KEY);
    if (raw === null) {
      return null;
    }
    const parsed: unknown = JSON.parse(raw);
    if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
      return null;
    }
    const record = parsed as Record<string, unknown>;
    const roomId = record.room_id;
    const title = record.title;
    const isDm = record.is_dm;
    if (
      typeof roomId !== "string" ||
      typeof title !== "string" ||
      typeof isDm !== "boolean"
    ) {
      return null;
    }
    return { room_id: roomId, title, is_dm: isDm };
  } catch {
    // Malformed JSON or denied storage: no session recoverable.
    return null;
  }
}

export function clearSession(): void {
  try {
    localStorage.removeItem(SESSION_KEY);
  } catch {
    // Storage denied: no-op, never throw.
  }
}
