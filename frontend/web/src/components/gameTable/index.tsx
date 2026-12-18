// GameTable shell (web:622-666 anatomy, unit-4 slice): header bar with title,
// phase chip, seat count and roster toggle; body with the toggleable roster
// panel, the DM invite card, and an honest stage placeholder (unit 5 renders
// narration there). No local game state: components are folds over frames
// (web:784-785), everything reads roomStore.
import { useState } from "react";
import { useRoomStore, type RoomPhase } from "../../state/roomStore";
import { RosterPanel } from "../roster";
import { InviteCard } from "./inviteCard";

// Phase chip colors (web:532 green=ACTIVE; OPEN/CLOSED per unit-4 ruling).
const PHASE_CHIP_CLASS: Record<RoomPhase, string> = {
  OPEN: "border-parchment-dim text-parchment-dim",
  ACTIVE: "border-signal-green text-signal-green",
  CLOSED: "border-signal-red text-signal-red",
};

const PLAYER_CAP = 5; // api:273-275: room cap is 5 players.

export function GameTable() {
  const title = useRoomStore((s) => s.title);
  const phase = useRoomStore((s) => s.phase);
  const roster = useRoomStore((s) => s.roster);
  const isDm = useRoomStore((s) => s.isDm);
  const inviteCode = useRoomStore((s) => s.inviteCode);
  const [rosterOpen, setRosterOpen] = useState(false);

  const seats = Object.keys(roster).length;
  const chipClass = phase === null ? PHASE_CHIP_CLASS.OPEN : PHASE_CHIP_CLASS[phase];

  return (
    <div className="flex min-h-screen flex-col bg-stage-bg">
      <header className="flex items-center gap-3 border-b border-parchment-dim px-4 py-2">
        <h1 className="font-chrome text-base text-stage-ink">{title ?? "room"}</h1>
        {phase !== null ? (
          <span
            className={`border px-2 py-1 font-chrome text-xs ${chipClass}`}
            data-testid="phase-chip"
          >
            {phase}
          </span>
        ) : null}
        <span className="font-chrome text-xs text-parchment-dim" data-testid="seats">
          {`seats ${seats}/${PLAYER_CAP}`}
        </span>
        <button
          type="button"
          aria-expanded={rosterOpen}
          aria-controls="roster-panel"
          onClick={() => setRosterOpen((open) => !open)}
          className="ml-auto min-h-11 min-w-11 border border-parchment-dim px-3 font-chrome text-sm text-stage-ink"
        >
          Roster
        </button>
      </header>
      <div className="flex flex-1 flex-col gap-3 p-4 md:flex-row">
        {rosterOpen ? (
          <div id="roster-panel">
            <RosterPanel />
          </div>
        ) : null}
        <main className="flex flex-1 flex-col gap-3">
          {isDm && inviteCode !== null ? <InviteCard /> : null}
          <section className="flex flex-1 items-center justify-center border border-parchment-dim p-6">
            <p className="font-narration text-narration text-stage-ink">
              the stage awaits the first turn -- unit 5 renders narration
            </p>
          </section>
        </main>
      </div>
    </div>
  );
}