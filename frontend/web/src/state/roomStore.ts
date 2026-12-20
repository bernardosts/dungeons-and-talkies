// Room store: event-sourced fold over server frames (roster, phase, identity);
// frontend-web.md sec 3.3 (web:127-129, web:145-151): "components are folds
// over frames". The seq anchor lives OUTSIDE the state object (web:146-149):
// only durable "event" frames move it; history never anchors. The roster NEVER
// shrinks (api:363: room.leave preserves membership, no shrink events).
import { create } from "zustand";
import type { ServerFrame } from "../wire/frames";
import { createSeqAnchor, type SeqAnchor } from "../wire/seq";

export type RoomPhase = "OPEN" | "ACTIVE" | "CLOSED";

export interface RoomStore {
  roster: Record<string, string | null>;
  phase: RoomPhase | null;
  roomId: string | null;
  title: string | null;
  isDm: boolean | null;
  playerId: string | null;
  // The LOCAL player's identity as the roster keys it: the display name
  // (backend membership is keyed by display_name). Folded from the
  // room_created owner.display_name; joiners get it from App (the room_joined
  // frame carries no display name). Null when unknown (e.g. resumed rejoin):
  // the roster then simply shows no "You" badge.
  localIdentity: string | null;
  dmPlayerId: string | null;
  inviteCode: string | null;
  applyFrame(frame: ServerFrame): void;
  lastSeq(): number | null;
  reset(): void;
}

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isCharacterId(value: unknown): value is string | null {
  return value === null || typeof value === "string";
}

function isRosterMap(value: unknown): value is Record<string, string | null> {
  return isPlainRecord(value) && Object.values(value).every(isCharacterId);
}

export const useRoomStore = create<RoomStore>((set) => {
  // Internal seq anchor: NOT exposed as state; reset() recreates it.
  let seqAnchor: SeqAnchor = createSeqAnchor();

  return {
    roster: {},
    phase: null,
    roomId: null,
    title: null,
    isDm: null,
    playerId: null,
    localIdentity: null,
    dmPlayerId: null,
    inviteCode: null,

    applyFrame: (frame: ServerFrame): void => {
      if (frame.type === "history") {
        // Seed roster from the snapshot (api:586-588: status-only use). Merge
        // INTO the existing roster so entries already live-updated are never
        // erased. History NEVER touches the anchor (web:146-149).
        set((state) => ({ roster: { ...state.roster, ...frame.roster } }));
        return;
      }
      // Every other frame type passes through the anchor; anchor.record()
      // ignores non-event frames (history returned above; harness_state,
      // narration, room_status, pending_approval and error carry no seq).
      seqAnchor.record(frame);
      if (frame.type !== "event") {
        if (frame.type === "room_status") {
          set({ phase: frame.status });
        } else if (frame.type === "auth_ok") {
          set({ isDm: frame.is_dm, roomId: frame.room_id, playerId: frame.player_id });
        }
        return;
      }
      // Event frame: kind-specific fold; the roster never shrinks.
      const payload = frame.payload;
      switch (frame.kind) {
        case "membership_changed": {
          // Dual shape (api:463, web:673-679): live {roster: {...}} snapshot
          // or replay fold {identity, character_id}; detect by key presence.
          // Live and replay of the same seq are the same seq -- the anchor
          // recorded the frame once above, so there is no double-counting.
          if (!isPlainRecord(payload)) {
            return;
          }
          if ("roster" in payload) {
            const snapshot = payload.roster;
            if (isRosterMap(snapshot)) {
              set((state) => ({ roster: { ...state.roster, ...snapshot } }));
            }
            return;
          }
          const identity = payload.identity;
          const characterId = payload.character_id;
          if (typeof identity === "string" && isCharacterId(characterId)) {
            set((state) => ({ roster: { ...state.roster, [identity]: characterId } }));
          }
          return;
        }
        case "room_joined": {
          // Payload {room_id, player_id, player_token} (api:154-158); token
          // persistence is the CALLER's job (web:243-244), never the store's.
          if (!isPlainRecord(payload)) {
            return;
          }
          const roomId = payload.room_id;
          const playerId = payload.player_id;
          if (typeof roomId === "string" && typeof playerId === "string") {
            set({ roomId, playerId });
          }
          return;
        }
        case "room_created": {
          // Payload carries room_id, title, dm_player_id, player_id and
          // invite_code (api:127-135); the creator is the DM.
          if (!isPlainRecord(payload)) {
            return;
          }
          const roomId = payload.room_id;
          const title = payload.title;
          const dmPlayerId = payload.dm_player_id;
          const playerId = payload.player_id;
          const inviteCode = payload.invite_code;
          // The creator IS the DM: owner.display_name is the local identity
          // (the roster keys membership by display name). Defensive fold:
          // a payload without a usable owner leaves localIdentity null.
          const owner = payload.owner;
          const ownerDisplayName =
            isPlainRecord(owner) && typeof owner.display_name === "string"
              ? owner.display_name
              : null;
          if (
            typeof roomId === "string" &&
            typeof title === "string" &&
            typeof dmPlayerId === "string" &&
            typeof playerId === "string"
          ) {
            set({
              roomId,
              title,
              dmPlayerId,
              playerId,
              localIdentity: ownerDisplayName,
              isDm: true,
              inviteCode: typeof inviteCode === "string" ? inviteCode : null,
            });
          }
          return;
        }
        default:
          // room_left / room_closed / others: anchor only; the roster never
          // shrinks (api:363: leave preserves membership, no shrink event).
          return;
      }
    },

    lastSeq: (): number | null => seqAnchor.current(),

    reset: (): void => {
      seqAnchor = createSeqAnchor();
      set({
        roster: {},
        phase: null,
        roomId: null,
        title: null,
        isDm: null,
        playerId: null,
        localIdentity: null,
        dmPlayerId: null,
        inviteCode: null,
      });
    },
  };
});
