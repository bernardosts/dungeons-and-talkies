// roomStore fold tests: event-sourced fold over server frames; frontend-web.md
// web:145-151 ("components are folds over frames"), api:463/471-473 (membership
// dual shapes, no double-counting), api:586-588/621-622 (history/anchor rules),
// api:363 (roster never shrinks).
import { beforeEach, describe, expect, it } from "vitest";
import { useRoomStore } from "../src/state/roomStore";
import type { ServerFrame } from "../src/wire/frames";

function event(seq: number, kind: string, payload: Record<string, unknown>): ServerFrame {
  return { type: "event", seq, kind, payload, room_id: null };
}

function history(roster: Record<string, string | null>): ServerFrame {
  return { type: "history", narration: [], roster, encounter: {}, room_id: null };
}

function state() {
  return useRoomStore.getState();
}

beforeEach(() => {
  state().reset();
});

describe("membership_changed dual shape", () => {
  it("live shape merges the roster snapshot", () => {
    state().applyFrame(event(1, "membership_changed", { roster: { alice: "char-1", bob: null } }));
    expect(state().roster).toEqual({ alice: "char-1", bob: null });
    expect(state().lastSeq()).toBe(1);
  });

  it("replay shape folds a single entry (both character_id kinds)", () => {
    state().applyFrame(event(2, "membership_changed", { identity: "carol", character_id: "char-3" }));
    expect(state().roster).toEqual({ carol: "char-3" });
    state().applyFrame(event(3, "membership_changed", { identity: "dave", character_id: null }));
    expect(state().roster).toEqual({ carol: "char-3", dave: null });
    expect(state().lastSeq()).toBe(3);
  });

  it("records the same seq once: identical event twice does not move the anchor", () => {
    const frame = event(10, "membership_changed", { identity: "erin", character_id: "char-5" });
    state().applyFrame(frame);
    expect(state().lastSeq()).toBe(10);
    state().applyFrame(frame);
    expect(state().lastSeq()).toBe(10);
    expect(state().roster).toEqual({ erin: "char-5" });
  });

  it("live + replay of the same seq are one seq (no double-counting)", () => {
    state().applyFrame(event(11, "membership_changed", { roster: { fiona: "char-6" } }));
    state().applyFrame(event(11, "membership_changed", { identity: "fiona", character_id: "char-6" }));
    expect(state().lastSeq()).toBe(11);
    expect(state().roster).toEqual({ fiona: "char-6" });
  });
});

describe("history", () => {
  it("seeds the roster and never anchors", () => {
    state().applyFrame(history({ alice: "char-1", bob: null }));
    expect(state().roster).toEqual({ alice: "char-1", bob: null });
    expect(state().lastSeq()).toBeNull();
  });

  it("merge does not erase live membership entries", () => {
    state().applyFrame(event(5, "membership_changed", { identity: "alice", character_id: "char-1" }));
    state().applyFrame(history({ bob: "char-2" }));
    expect(state().roster).toEqual({ alice: "char-1", bob: "char-2" });
    // History still never anchors.
    expect(state().lastSeq()).toBe(5);
  });
});

describe("identity events", () => {
  it("room_joined sets roomId/playerId and anchors on the join seq", () => {
    state().applyFrame(
      event(7, "room_joined", {
        room_id: "room-x",
        player_id: "player-1",
        player_token: "tok",
      }),
    );
    expect(state().roomId).toBe("room-x");
    expect(state().playerId).toBe("player-1");
    expect(state().lastSeq()).toBe(7);
    // Token persistence is the caller's job; the store never touches storage.
    expect(localStorage.getItem("dnt:room-x:player_token")).toBeNull();
  });

  it("room_created sets title/dmPlayerId/isDm and anchors", () => {
    state().applyFrame(
      event(3, "room_created", {
        room_id: "room-y",
        title: "The tavern",
        dm_player_id: "dm-1",
        player_id: "owner-1",
        invite_code: "IC",
        owner_token: "ot",
      }),
    );
    expect(state().roomId).toBe("room-y");
    expect(state().title).toBe("The tavern");
    expect(state().dmPlayerId).toBe("dm-1");
    expect(state().playerId).toBe("owner-1");
    expect(state().isDm).toBe(true);
    expect(state().lastSeq()).toBe(3);
    // No owner block in this payload: the defensive fold leaves null.
    expect(state().localIdentity).toBeNull();
  });

  it("room_created folds owner.display_name into localIdentity", () => {
    state().applyFrame(
      event(3, "room_created", {
        room_id: "room-y",
        title: "The tavern",
        dm_player_id: "owner-1",
        player_id: "owner-1",
        invite_code: "IC",
        owner_token: "ot",
        owner: { player_id: "owner-1", display_name: "ada" },
      }),
    );
    // The roster keys membership by display name: localIdentity IS the key.
    expect(state().localIdentity).toBe("ada");
  });

  it("auth_ok sets isDm/roomId/playerId without anchoring", () => {
    state().applyFrame({
      type: "auth_ok",
      room_id: "room-z",
      player_id: "player-9",
      is_dm: false,
    });
    expect(state().isDm).toBe(false);
    expect(state().roomId).toBe("room-z");
    expect(state().playerId).toBe("player-9");
    expect(state().lastSeq()).toBeNull();
  });
});

describe("phase and non-shrinking roster", () => {
  it("room_status sets the phase", () => {
    state().applyFrame({ type: "room_status", status: "ACTIVE", room_id: null });
    expect(state().phase).toBe("ACTIVE");
    state().applyFrame({ type: "room_status", status: "OPEN", room_id: null });
    expect(state().phase).toBe("OPEN");
    // room_status carries no seq: anchor untouched.
    expect(state().lastSeq()).toBeNull();
  });

  it("roster never shrinks on room_left", () => {
    state().applyFrame(history({ alice: "char-1" }));
    state().applyFrame(event(9, "room_left", { room_id: "room-x" }));
    expect(state().roster).toEqual({ alice: "char-1" });
    // room_left is a durable event: it anchors, but changes no state.
    expect(state().lastSeq()).toBe(9);
  });

  it("other event kinds anchor without touching state", () => {
    state().applyFrame(event(4, "turn_complete", {}));
    expect(state().lastSeq()).toBe(4);
    expect(state().roster).toEqual({});
    expect(state().phase).toBeNull();
  });
});

describe("reset", () => {
  it("clears all state and the anchor", () => {
    state().applyFrame(history({ alice: "char-1" }));
    state().applyFrame(event(12, "room_joined", { room_id: "room-x", player_id: "player-1" }));
    state().applyFrame({ type: "room_status", status: "CLOSED", room_id: null });
    state().applyFrame({ type: "auth_ok", room_id: "room-x", player_id: "player-1", is_dm: true });
    state().reset();
    expect(state().roster).toEqual({});
    expect(state().phase).toBeNull();
    expect(state().roomId).toBeNull();
    expect(state().title).toBeNull();
    expect(state().isDm).toBeNull();
    expect(state().playerId).toBeNull();
    expect(state().localIdentity).toBeNull();
    expect(state().dmPlayerId).toBeNull();
    expect(state().lastSeq()).toBeNull();
  });
});
