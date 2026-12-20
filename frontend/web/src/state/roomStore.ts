// Room store: event-sourced fold over server frames (roster, phase, identity);
// frontend-web.md sec 3.3 (web:127-129, web:145-151): "components are folds
// over frames". The seq anchor lives OUTSIDE the state object (web:146-149):
// only durable "event" frames move it; history never anchors. The roster NEVER
// shrinks (api:363: room.leave preserves membership, no shrink events).
import { create } from "zustand";
import type { ServerFrame } from "../wire/frames";
import { createSeqAnchor, type SeqAnchor } from "../wire/seq";

export type RoomPhase = "OPEN" | "ACTIVE" | "CLOSED";

// One picker entry from the characters_available event payload (api 4.2):
// {id, name, class, level}, UNASSIGNED-only. class/level are engine display
// data and may be absent -> null. id is the character_select argument.
export interface CharacterOption {
  id: string;
  name: string;
  class: string | null;
  level: number | null;
}

// The local player's bound character display data, derived from the SERVER
// bind fact (unit 9c wire): a folded membership_changed ROSTER SNAPSHOT in
// which the local identity carries a non-null character_id IS the bind --
// myCharacter is captured there from the frame's character_id, with the
// display data looked up in the last characters_available snapshot (the
// re-fan arrives AFTER the membership frame, so the pre-bind list is still
// intact at fold time). The wire never carries names for BOUND characters
// (api 4.2: the available list excludes bound ids; design sec 5: no name on
// the roster), so a missed lookup leaves this null: create (the form name
// never rides the wire) and resume fall back to the roster's raw-id
// rendering. No send-resolution capture exists -- HTTP acceptance proves
// nothing about the bind.
export interface BoundCharacterInfo {
  name: string;
  class: string | null;
  level: number | null;
}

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
  // The UNASSIGNED-only picker list (characters_available event, api 4.2).
  // Snapshot-replaced on every fan-out -- see the fold comment.
  characters: CharacterOption[];
  // The local player's bound character display data (see BoundCharacterInfo):
  // captured ONLY from the folded membership_changed roster-snapshot bind
  // fact; never from a send resolution.
  myCharacter: BoundCharacterInfo | null;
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

// Defensive fold of one characters_available entry (api 4.2 payload shape):
// id + name must be strings (an entry without them cannot be picked or
// labelled); class must be a string, level a number -- anything else is
// null (engine display data, optional).
// D3 divergence note: the backend includes entries with name=None
// best-effort (host_bridge.py _characters_available_payload: entry.get("name")),
// while this frontend deliberately DROPS nameless entries (they can be
// neither picked nor labelled). Defensive-only: engine character.create
// requires a name, so the projection always carries one in practice.
function parseCharacterOption(value: unknown): CharacterOption | null {
  if (!isPlainRecord(value)) {
    return null;
  }
  const { id, name } = value;
  if (typeof id !== "string" || typeof name !== "string") {
    return null;
  }
  return {
    id,
    name,
    class: typeof value.class === "string" ? value.class : null,
    level: typeof value.level === "number" ? value.level : null,
  };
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
    characters: [],
    myCharacter: null,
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
              set((state) => {
                const roster = { ...state.roster, ...snapshot };
                // Unit 9c bind fact (D2 fix): the bind fans membership_changed
                // room-wide with this roster snapshot -- for the binder too.
                // When the folded snapshot shows the LOCAL identity with a
                // non-null character_id, that frame IS the server truth of the
                // bind: capture myCharacter HERE (never on send resolution --
                // HTTP acceptance proves nothing; a raced Error frame binds
                // nothing). Display data: look the id up in the last
                // characters_available snapshot -- the re-fan arrives AFTER
                // this frame (join-path order), so the pre-bind list is still
                // intact and the claimed entry is present (select path). A
                // missed lookup (create -- the name never rides the wire; any
                // stale list) leaves myCharacter null: the roster row falls
                // back to the raw-id rendering (D4).
                let myCharacter = state.myCharacter;
                const local = state.localIdentity;
                if (local !== null && myCharacter === null) {
                  const boundId = snapshot[local];
                  if (typeof boundId === "string") {
                    const entry = state.characters.find(
                      (option) => option.id === boundId,
                    );
                    if (entry !== undefined) {
                      myCharacter = {
                        name: entry.name,
                        class: entry.class,
                        level: entry.level,
                      };
                    }
                  }
                }
                return { roster, myCharacter };
              });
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
        case "characters_available": {
          // Unit 9b (api 4.2): the UNASSIGNED-only picker list. SNAPSHOT
          // replacement, NOT seq-dedupe: the frame is LIVE-ONLY and carries a
          // REUSED anchor-neutral seq (the room's latest store seq), so every
          // re-fan (join/create/select/DM create) can carry the SAME seq with
          // a DIFFERENT list -- seq-dedupe would drop the update that proves a
          // bind landed. Last frame wins, full stop. The anchor recorded the
          // frame once above; the reused seq never moves it backwards.
          if (!isPlainRecord(payload)) {
            return;
          }
          const characters = payload.characters;
          if (!Array.isArray(characters)) {
            return;
          }
          const parsed = characters
            .map(parseCharacterOption)
            .filter((option): option is CharacterOption => option !== null);
          set({ characters: parsed });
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
        characters: [],
        myCharacter: null,
        dmPlayerId: null,
        inviteCode: null,
      });
    },
  };
});
