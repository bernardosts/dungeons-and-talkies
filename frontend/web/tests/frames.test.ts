// Wire frame parser tests: verbatim server fixtures, client type-checks,
// malformed input; frontend-api.md sec 2-4 (fixtures at api:123-599).
import { describe, expect, it } from "vitest";
import { parseServerFrame, WireParseError } from "../src/wire/frames";
import type { ClientFrame, ServerFrame } from "../src/wire/frames";

// Verbatim server fixture frames from digest sec 4, parsed field-exact.
const SERVER_FIXTURES: Array<[string, ServerFrame]> = [
  [
    '{"room_id":null,"text":"You enter the tavern.","type":"narration"}',
    { type: "narration", text: "You enter the tavern.", room_id: null },
  ],
  [
    '{"kind":"turn_complete","payload":{},"room_id":null,"seq":7,"type":"event"}',
    { type: "event", seq: 7, kind: "turn_complete", payload: {}, room_id: null },
  ],
  [
    '{"room_id":null,"status":"ACTIVE","type":"room_status"}',
    { type: "room_status", status: "ACTIVE", room_id: null },
  ],
  [
    '{"room_id":null,"state":"started","turn_seq":3,"type":"harness_state"}',
    { type: "harness_state", state: "started", turn_seq: 3, room_id: null },
  ],
  [
    '{"approval_id":"ap-1","room_id":null,"summary":"Start a goblin encounter?","tool":"encounter.start","type":"pending_approval"}',
    {
      type: "pending_approval",
      approval_id: "ap-1",
      tool: "encounter.start",
      summary: "Start a goblin encounter?",
      room_id: null,
    },
  ],
  [
    '{"message":"session not started","room_id":null,"type":"error"}',
    { type: "error", message: "session not started", room_id: null },
  ],
  [
    '{"encounter":{},"narration":["You enter the tavern."],"room_id":null,"roster":{"Alice":null},"type":"history"}',
    {
      type: "history",
      narration: ["You enter the tavern."],
      roster: { Alice: null },
      encounter: {},
      room_id: null,
    },
  ],
  [
    '{"is_dm":true,"player_id":"player-7c3e9a1f5b2d","room_id":"room-aabbccddeeff","type":"auth_ok"}',
    {
      type: "auth_ok",
      room_id: "room-aabbccddeeff",
      player_id: "player-7c3e9a1f5b2d",
      is_dm: true,
    },
  ],
];

// The 13 client fixture frames (digest sec 4, api:123-402) plus the
// approval "edit" decision variant; type-checked at compile time by tsc.
const CLIENT_FIXTURES: ClientFrame[] = [
  { type: "room.create", name: "Waterdeep", title: "Waterdeep", room_id: null },
  { type: "room.join", name: "Alice", invite_code: "ab12cd34ef567890", room_id: null },
  { type: "resume", room_id: "room-aabbccddeeff", seq: 42 },
  { type: "session_start", room_id: "room-aabbccddeeff", title: "The Lost Mine" },
  { type: "chat", room_id: "room-aabbccddeeff", text: "hello world" },
  { type: "steer", room_id: "room-aabbccddeeff", text: "make it darker" },
  { type: "run_turn", room_id: "room-aabbccddeeff" },
  { type: "cancel", room_id: "room-aabbccddeeff" },
  {
    type: "dm_tool_call",
    tool: "npc.create",
    args: { name: "Gorm" },
    room_id: "room-aabbccddeeff",
  },
  {
    type: "approval",
    approval_id: "ap-1",
    decision: "approve",
    room_id: "room-aabbccddeeff",
  },
  {
    type: "approval",
    approval_id: "ap-2",
    decision: "edit",
    edits: { text: "make it gloomier" },
    room_id: "room-aabbccddeeff",
  },
  { type: "room.leave", room_id: "room-aabbccddeeff" },
  { type: "room.close", room_id: "room-aabbccddeeff" },
  {
    type: "auth",
    room_id: "room-aabbccddeeff",
    token: "f3a9c2e1b8d7465a9c0e1f2a3b4c5d6e",
  },
];

describe("parseServerFrame", () => {
  it("parses each verbatim server fixture field-exact", () => {
    for (const [raw, expected] of SERVER_FIXTURES) {
      expect(parseServerFrame(raw)).toEqual(expected);
    }
  });

  it("type-checks the client fixture frames as ClientFrame", () => {
    expect(CLIENT_FIXTURES).toHaveLength(14);
  });

  it.each([
    ["[]", "array JSON"],
    ["null", "null JSON"],
    ['"str"', "string JSON"],
    ["not json", "non-JSON text"],
    ['{"foo":1}', "missing type"],
    ['{"type":42}', "non-string type"],
    ['{"type":"bogus","room_id":null}', "unknown type"],
    [
      '{"type":"event","kind":"turn_complete","payload":{},"room_id":null}',
      "event missing seq",
    ],
    ['{"type":"event","seq":7,"payload":{},"room_id":null}', "event missing kind"],
    ['{"type":"narration","room_id":null}', "narration missing text"],
    ['{"type":"error","message":"x"}', "error missing room_id"],
    [
      '{"type":"harness_state","state":"bogus","turn_seq":1,"room_id":null}',
      "harness_state bad state",
    ],
  ])("throws WireParseError on %s (%s)", (raw) => {
    expect(() => parseServerFrame(raw)).toThrow(WireParseError);
  });
});