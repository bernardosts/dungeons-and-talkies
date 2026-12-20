// CharacterPicker: the unit 9b unbound surface. An unbound player (roster
// binding null) has exactly ONE way to play: claim an available character
// (character_select, api 3.14) or create AND bind one (character_create,
// api 3.15). The picker must not trap the player, so its purpose is stated
// plainly above the list ("choose a character to join the scene").
//
// List entries come from the roomStore.characters fold (characters_available
// event, api 4.2); the wire carries NO request-list verb and NO durable
// replay -- the server re-pushes on join/resume. The create form keeps the
// data field simple: ONE optional textarea holding a JSON object (the wire's
// `data` is an object, api 3.15); empty means omitted, invalid JSON is
// refused inline and nothing is sent.
//
// Sends go through the App-owned transport (same prop pattern as Chat); the
// picker captures NOTHING on send resolution (D2): the bind fact is the
// SERVER frame -- the roomStore membership_changed roster-snapshot fold
// (unit 9c) captures myCharacter when the local identity lands bound, and a
// raced error frame binds nothing (the toast stack owns that surface).
import { useState } from "react";
import type { ClientFrame } from "../../wire/frames";
import type { Transport } from "../../api/transport";
import { useRoomStore } from "../../state/roomStore";

export interface CharacterPickerProps {
  transport: Transport;
  connId: string;
}

// One display line for a list entry: "Thorin -- fighter Lv 3"; class/level
// are optional engine display data (null -> omitted).
export function formatCharacter(option: {
  name: string;
  class: string | null;
  level: number | null;
}): string {
  let line = option.name;
  if (option.class !== null) {
    line += ` -- ${option.class}`;
  }
  if (option.level !== null) {
    line += ` Lv ${option.level}`;
  }
  return line;
}

export function CharacterPicker({ transport, connId }: CharacterPickerProps) {
  const roomId = useRoomStore((s) => s.roomId);
  const characters = useRoomStore((s) => s.characters);
  const [name, setName] = useState("");
  const [template, setTemplate] = useState("");
  const [data, setData] = useState("");

  const canAct = roomId !== null;

  // Create-form validation: name required; data empty OR a JSON object.
  const dataError =
    data.trim() === ""
      ? null
      : (() => {
          try {
            const parsed: unknown = JSON.parse(data);
            if (typeof parsed === "object" && parsed !== null && !Array.isArray(parsed)) {
              return null;
            }
            return "data must be a JSON object";
          } catch {
            return "data must be valid JSON";
          }
        })();
  const canCreate = canAct && name.trim() !== "" && dataError === null;

  const select = (id: string): void => {
    if (!canAct || roomId === null) {
      return;
    }
    const frame: ClientFrame = { type: "character_select", room_id: roomId, character_id: id };
    // D2: NO capture on resolution -- HTTP acceptance proves nothing about
    // the bind. The roster bound state is derived from the server frame:
    // the roomStore membership_changed roster-snapshot fold (unit 9c) reads
    // the bind fact off the wire. A send resolving alone binds nothing.
    void transport.send(connId, frame).catch(() => {
      // HTTP-level failure: wire errors arrive as error frames on the
      // stream (toast stack); nothing was bound locally.
    });
  };

  const create = (): void => {
    if (!canCreate || roomId === null) {
      return;
    }
    const frame: ClientFrame = {
      type: "character_create",
      room_id: roomId,
      name: name.trim(),
      ...(template.trim() !== "" ? { template: template.trim() } : {}),
      ...(data.trim() !== "" ? { data: JSON.parse(data) as Record<string, unknown> } : {}),
    };
    void transport
      .send(connId, frame)
      .then(() => {
        // Resolution clears the form (a UI concern only). D2: NO bind
        // capture here -- the roomStore membership_changed fold derives
        // myCharacter from the server's roster-snapshot frame; a created
        // character's name never rides the wire (api 4.2 excludes bound ids),
        // so the local roster row keeps the raw-id fallback.
        setName("");
        setTemplate("");
        setData("");
      })
      .catch(() => {
        // See select(): the toast stack owns wire errors.
      });
  };

  return (
    <section
      className="flex flex-col gap-2 border border-parchment-dim bg-stage-bg p-3"
      data-testid="character-picker"
      aria-label="character picker"
    >
      <p className="font-chrome text-sm text-stage-ink" data-testid="picker-caption">
        choose a character to join the scene
      </p>
      {characters.length === 0 ? (
        <p className="font-chrome text-xs text-parchment-dim" data-testid="picker-empty">
          no characters available -- create one below
        </p>
      ) : (
        <ul className="flex flex-col gap-1">
          {characters.map((option) => (
            <li
              key={option.id}
              className="flex items-center gap-2 font-chrome text-sm text-stage-ink"
              data-testid={`picker-entry-${option.id}`}
            >
              <span className="flex-1">{formatCharacter(option)}</span>
              <button
                type="button"
                disabled={!canAct}
                onClick={() => select(option.id)}
                className="min-h-11 min-w-11 border border-parchment-dim px-3 font-chrome text-sm text-stage-ink"
                data-testid={`picker-select-${option.id}`}
              >
                select
              </button>
            </li>
          ))}
        </ul>
      )}
      <form
        className="flex flex-col gap-2 border-t border-parchment-dim pt-2"
        onSubmit={(event) => {
          event.preventDefault();
          create();
        }}
        data-testid="character-create"
      >
        <p className="font-chrome text-xs text-narration-muted">or create a new character</p>
        <input
          type="text"
          value={name}
          onChange={(event) => setName(event.target.value)}
          aria-label="character name"
          placeholder="name (required)"
          className="min-h-11 border border-parchment-dim bg-stage-bg px-3 font-chrome text-sm text-stage-ink"
          data-testid="create-name"
        />
        <input
          type="text"
          value={template}
          onChange={(event) => setTemplate(event.target.value)}
          aria-label="character template"
          placeholder="template (optional)"
          className="min-h-11 border border-parchment-dim bg-stage-bg px-3 font-chrome text-sm text-stage-ink"
          data-testid="create-template"
        />
        <textarea
          value={data}
          onChange={(event) => setData(event.target.value)}
          aria-label="character data"
          placeholder='data (optional JSON object), e.g. {"hp":10}'
          className="min-h-11 border border-parchment-dim bg-stage-bg px-3 font-code text-sm text-stage-ink"
          data-testid="create-data"
        />
        {dataError !== null ? (
          <p className="font-chrome text-xs text-signal-red" data-testid="create-data-error">
            {dataError}
          </p>
        ) : null}
        <button
          type="submit"
          disabled={!canCreate}
          className="min-h-11 min-w-11 self-start border border-parchment-dim px-4 font-chrome text-sm text-stage-ink"
          data-testid="create-submit"
        >
          create and join
        </button>
      </form>
    </section>
  );
}