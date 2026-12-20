// Typed frame parser (15 client types, 8 server types); frontend-api.md sec 2-4.
// Server frames: parse one SSE `data:` JSON payload with parseServerFrame; the
// parser rejects by key (field order is cosmetic, api:28-29). Client frames are
// constructed inline by the UI as typed objects; there are no client builders.

export class WireParseError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "WireParseError";
  }
}

// --- Server frames (digest sec 3; api:421-605) ---

export interface NarrationFrame {
  type: "narration";
  text: string;
  speaker?: string;
  room_id: null;
}

export interface EventFrame {
  type: "event";
  // Durable, monotonic per-room seq; the resume anchor source (api:444-449).
  seq: number;
  // Free-form store kind; per-kind payload internals are a unit-5 concern.
  kind: string;
  // Opaque passthrough object; may be {}.
  payload: unknown;
  room_id: null;
}

export const ROOM_STATUSES = ["OPEN", "ACTIVE", "CLOSED"] as const;
export type RoomStatus = (typeof ROOM_STATUSES)[number];

export interface RoomStatusFrame {
  type: "room_status";
  status: RoomStatus;
  room_id: null;
}

export const HARNESS_STATES = [
  "started",
  "queued",
  "gate_resolved",
  "complete",
  "failed",
  "canceled",
  "reaped",
] as const;
export type HarnessState = (typeof HARNESS_STATES)[number];

export interface HarnessStateFrame {
  type: "harness_state";
  state: HarnessState;
  turn_seq: number;
  room_id: null;
}

export interface PendingApprovalFrame {
  type: "pending_approval";
  approval_id: string;
  tool: string;
  summary: string;
  room_id: null;
}

export interface ErrorFrame {
  type: "error";
  message: string;
  room_id: null;
}

export interface HistoryFrame {
  type: "history";
  // Tail: at most last 100 narration lines, in seq order (api:575-579).
  narration: string[];
  roster: Record<string, string | null>;
  encounter: unknown;
  room_id: null;
}

export interface AuthOkFrame {
  type: "auth_ok";
  // Real room_id, not null -- unlike other server events (api:601-605).
  room_id: string;
  player_id: string;
  is_dm: boolean;
}

export type ServerFrame =
  | NarrationFrame
  | EventFrame
  | RoomStatusFrame
  | HarnessStateFrame
  | PendingApprovalFrame
  | ErrorFrame
  | HistoryFrame
  | AuthOkFrame;

// --- Client frames (digest sec 2; api:101-417) ---

export interface RoomCreateFrame {
  type: "room.create";
  name: string;
  title: string;
  // Must be absent/null on bootstrap; server generates room_id (api:113-120).
  room_id?: null;
  world_background?: string;
  rpg_system?: string;
  engine_config?: Record<string, unknown>;
}

export interface RoomJoinFrame {
  type: "room.join";
  name: string;
  invite_code: string;
  room_id?: string | null;
}

export interface ResumeFrame {
  type: "resume";
  room_id: string;
  seq: number;
}

export interface SessionStartFrame {
  type: "session_start";
  room_id: string;
  title?: string;
}

export interface ChatFrame {
  type: "chat";
  room_id: string;
  text: string;
}

export interface SteerFrame {
  type: "steer";
  room_id: string;
  text: string;
}

export interface RunTurnFrame {
  type: "run_turn";
  room_id: string;
}

export interface CancelFrame {
  type: "cancel";
  room_id: string;
}

export interface DmToolCallFrame {
  type: "dm_tool_call";
  tool: string;
  args: Record<string, unknown>;
  room_id: string;
}

export interface ApprovalDecisionFrame {
  type: "approval";
  approval_id: string;
  decision: "approve" | "reject";
  room_id: string;
}

export interface ApprovalEditFrame {
  type: "approval";
  approval_id: string;
  decision: "edit";
  edits: Record<string, unknown>;
  room_id: string;
}

export type ApprovalFrame = ApprovalDecisionFrame | ApprovalEditFrame;

export interface RoomLeaveFrame {
  type: "room.leave";
  room_id: string;
}

export interface RoomCloseFrame {
  type: "room.close";
  room_id: string;
}

export interface AuthFrame {
  type: "auth";
  room_id: string;
  token: string;
}

// Unit 9a wire (api 3.14): bind the sender's identity to an available
// character (id from the characters_available list, api 4.2). ONE-SHOT.
export interface CharacterSelectFrame {
  type: "character_select";
  room_id: string;
  character_id: string;
}

// Unit 9a wire (api 3.15): create AND bind. template/data pass through to
// the engine when present; data is a JSON object on the wire.
export interface CharacterCreateFrame {
  type: "character_create";
  room_id: string;
  name: string;
  template?: string;
  data?: Record<string, unknown>;
}

export type ClientFrame =
  | RoomCreateFrame
  | RoomJoinFrame
  | ResumeFrame
  | SessionStartFrame
  | ChatFrame
  | SteerFrame
  | RunTurnFrame
  | CancelFrame
  | DmToolCallFrame
  | ApprovalFrame
  | RoomLeaveFrame
  | RoomCloseFrame
  | AuthFrame
  | CharacterSelectFrame
  | CharacterCreateFrame;

// --- Server frame parsing ---

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function requireString(obj: Record<string, unknown>, key: string): string {
  const value = obj[key];
  if (typeof value !== "string") {
    throw new WireParseError(`frame field "${key}" must be a string`);
  }
  return value;
}

function requireInteger(obj: Record<string, unknown>, key: string): number {
  const value = obj[key];
  if (typeof value !== "number" || !Number.isInteger(value)) {
    throw new WireParseError(`frame field "${key}" must be an integer`);
  }
  return value;
}

function requireBoolean(obj: Record<string, unknown>, key: string): boolean {
  const value = obj[key];
  if (typeof value !== "boolean") {
    throw new WireParseError(`frame field "${key}" must be a boolean`);
  }
  return value;
}

function requireEnum<T extends string>(
  obj: Record<string, unknown>,
  key: string,
  values: readonly T[],
): T {
  const value = obj[key];
  if (typeof value !== "string" || !(values as readonly string[]).includes(value)) {
    throw new WireParseError(`frame field "${key}" has an invalid value`);
  }
  return value as T;
}

// Envelope always carries room_id (api:24-26); null for every server type
// except auth_ok, which carries a real room_id (api:592-596).
function requireNullRoomId(obj: Record<string, unknown>): null {
  if (obj.room_id !== null) {
    throw new WireParseError('frame field "room_id" must be null');
  }
  return null;
}

function requirePresence(obj: Record<string, unknown>, key: string): void {
  if (!(key in obj)) {
    throw new WireParseError(`frame field "${key}" is missing`);
  }
}

export function parseServerFrame(raw: string): ServerFrame {
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    throw new WireParseError("frame is not valid JSON");
  }
  if (!isPlainObject(parsed)) {
    throw new WireParseError("frame must be a JSON object");
  }
  const type = parsed.type;
  if (typeof type !== "string") {
    throw new WireParseError('frame field "type" must be a string');
  }
  switch (type) {
    case "narration": {
      const frame: NarrationFrame = {
        type: "narration",
        text: requireString(parsed, "text"),
        room_id: requireNullRoomId(parsed),
      };
      if (parsed.speaker !== undefined) {
        if (typeof parsed.speaker !== "string") {
          throw new WireParseError('frame field "speaker" must be a string when present');
        }
        frame.speaker = parsed.speaker;
      }
      return frame;
    }
    case "event": {
      requirePresence(parsed, "payload");
      if (!isPlainObject(parsed.payload)) {
        throw new WireParseError('frame field "payload" must be an object');
      }
      return {
        type: "event",
        seq: requireInteger(parsed, "seq"),
        kind: requireString(parsed, "kind"),
        payload: parsed.payload,
        room_id: requireNullRoomId(parsed),
      };
    }
    case "room_status": {
      return {
        type: "room_status",
        status: requireEnum(parsed, "status", ROOM_STATUSES),
        room_id: requireNullRoomId(parsed),
      };
    }
    case "harness_state": {
      return {
        type: "harness_state",
        state: requireEnum(parsed, "state", HARNESS_STATES),
        turn_seq: requireInteger(parsed, "turn_seq"),
        room_id: requireNullRoomId(parsed),
      };
    }
    case "pending_approval": {
      return {
        type: "pending_approval",
        approval_id: requireString(parsed, "approval_id"),
        tool: requireString(parsed, "tool"),
        summary: requireString(parsed, "summary"),
        room_id: requireNullRoomId(parsed),
      };
    }
    case "error": {
      return {
        type: "error",
        message: requireString(parsed, "message"),
        room_id: requireNullRoomId(parsed),
      };
    }
    case "history": {
      requirePresence(parsed, "encounter");
      const narration = parsed.narration;
      if (!Array.isArray(narration) || narration.some((line) => typeof line !== "string")) {
        throw new WireParseError('frame field "narration" must be an array of strings');
      }
      const roster = parsed.roster;
      if (
        !isPlainObject(roster) ||
        Object.values(roster).some((id) => id !== null && typeof id !== "string")
      ) {
        throw new WireParseError('frame field "roster" must map strings to string-or-null');
      }
      return {
        type: "history",
        narration: narration as string[],
        roster: roster as Record<string, string | null>,
        encounter: parsed.encounter,
        room_id: requireNullRoomId(parsed),
      };
    }
    case "auth_ok": {
      return {
        type: "auth_ok",
        room_id: requireString(parsed, "room_id"),
        player_id: requireString(parsed, "player_id"),
        is_dm: requireBoolean(parsed, "is_dm"),
      };
    }
    default:
      throw new WireParseError(`unknown frame type "${type}"`);
  }
}