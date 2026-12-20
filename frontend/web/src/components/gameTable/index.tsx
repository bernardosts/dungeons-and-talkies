// GameTable composition (D4, web:649-684 zones): header bar (title, phase
// chip, seats, roster toggle) / RunRibbon row + room-wide FailureBanner /
// two-pane body (narration stage left/center; right rail = roster panel +
// DM deck) / Chat composer bottom; ApprovalGate (DM) and ApprovalNotice
// (player) overlay the gate state. Responsive per U9 + ruling R8: two-pane
// at >= 1024px (lg:, NOT md:), tablet stage full width with the roster
// drawer (unit-4 toggle behavior kept) and the DM deck as a bottom sheet,
// mobile single column. CLOSED read-only per R1: neutral-gray phase chip +
// "closed room: read-only replay" note, composer and DM controls disabled.
// No local game state: components are folds over frames (web:784-785).
import { useEffect, useState } from "react";
import { useRoomStore, type RoomPhase } from "../../state/roomStore";
import { useRunStore } from "../../state/runStore";
import type { Transport } from "../../api/transport";
import { RosterPanel } from "../roster";
import { CharacterPicker } from "../characterPicker";
import { InviteCard } from "./inviteCard";
import { RunRibbon, FailureBanner } from "../runLifecycle";
import { NarrationStage } from "../narration";
import { Chat } from "../chat";
import { ApprovalGate, ApprovalNotice } from "../approvalGate";
import { DmControls } from "../dmControls";
import { SettingsDrawer } from "../settingsDrawer";

export interface GameTableProps {
  // App owns the transport (api/transport.ts) and the active conn id; the
  // send paths (Chat, DmControls, ApprovalGate) receive them as props. Null
  // in non-browser envs: the surface renders, sends are simply unavailable.
  transport?: Transport | null;
  connId?: string | null;
}

// Phase chip colors (web:532 green=ACTIVE). R1 (web:651-652): CLOSED turns
// NEUTRAL-GRAY with the read-only note -- not red.
const PHASE_CHIP_CLASS: Record<RoomPhase, string> = {
  OPEN: "border-parchment-dim text-parchment-dim",
  ACTIVE: "border-signal-green text-signal-green",
  CLOSED: "border-parchment-dim text-parchment-dim",
};

const PLAYER_CAP = 5; // api:273-275: room cap is 5 players.

// U9 desktop breakpoint (web:860-861): two-pane >= 1024px (ruling R8).
// Below it the DM deck collapses behind a labeled "DM" toggle (bottom
// sheet); jsdom's matchMedia stub reports matches=false, so tests exercise
// the collapsed path deterministically.
const DESKTOP_QUERY = "(min-width: 1024px)";

function useIsDesktop(): boolean {
  const [isDesktop, setIsDesktop] = useState(() =>
    typeof window.matchMedia === "function"
      ? window.matchMedia(DESKTOP_QUERY).matches
      : false,
  );
  useEffect(() => {
    if (typeof window.matchMedia !== "function") {
      return;
    }
    const query = window.matchMedia(DESKTOP_QUERY);
    const onChange = (): void => setIsDesktop(query.matches);
    query.addEventListener("change", onChange);
    return () => query.removeEventListener("change", onChange);
  }, []);
  return isDesktop;
}

export function GameTable({ transport = null, connId = null }: GameTableProps) {
  const title = useRoomStore((s) => s.title);
  const phase = useRoomStore((s) => s.phase);
  const roster = useRoomStore((s) => s.roster);
  const isDm = useRoomStore((s) => s.isDm);
  const inviteCode = useRoomStore((s) => s.inviteCode);
  const localIdentity = useRoomStore((s) => s.localIdentity);
  const [rosterOpen, setRosterOpen] = useState(false);
  const [dmOpen, setDmOpen] = useState(false);
  // web:651: the header carries a settings entry point (DM only, web:717):
  // it opens the settings drawer holding the GateLedger + token honesty.
  const [settingsOpen, setSettingsOpen] = useState(false);
  const isDesktop = useIsDesktop();
  // R7: the ribbon "gate pending" chip is the reopen affordance for the
  // visually-dismissed approval card (dismissed state lives in runStore).
  const reopenGate = useRunStore((s) => s.reopenGate);

  const seats = Object.keys(roster).length;
  const chipClass = phase === null ? PHASE_CHIP_CLASS.OPEN : PHASE_CHIP_CLASS[phase];
  const closed = phase === "CLOSED";
  const dm = isDm === true;
  // Unit 9b: the local player is UNBOUND when their roster entry exists and
  // is null (api 4.2 membership shape). localIdentity null (resumed rejoin)
  // or a missing row = unknown, never gated -- a raced wire Error covers it.
  const unbound =
    localIdentity !== null && roster[localIdentity] === null;
  // Send paths need both the transport and an open conn (stream-first,
  // web:167-170); without them the interactive rails stay hidden.
  const canSend = transport !== null && connId !== null;
  const deckVisible = dm && (isDesktop || dmOpen) && canSend;

  return (
    // Unit 7b no-clip layout: fixed h-dvh flex column; the body row is
    // min-h-0 so the panes (not the viewport) absorb the overflow, and the
    // composer stays shrink-0 at the bottom (1280x720 critique 06/07/11).
    <div className="flex h-dvh flex-col bg-stage-bg">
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
        {closed ? (
          <span
            className="font-chrome text-xs text-parchment-dim"
            data-testid="closed-note"
          >
            closed room: read-only replay
          </span>
        ) : null}
        <span className="font-chrome text-xs text-parchment-dim" data-testid="seats">
          {`seats ${seats}/${PLAYER_CAP}`}
        </span>
        <div className="ml-auto flex items-center gap-2">
          {dm && !isDesktop ? (
            <button
              type="button"
              aria-expanded={dmOpen}
              onClick={() => setDmOpen((open) => !open)}
              className="min-h-11 min-w-11 border border-parchment-dim px-3 font-chrome text-sm text-stage-ink"
              data-testid="dm-toggle"
            >
              DM
            </button>
          ) : null}
          {!isDesktop ? (
            <button
              type="button"
              aria-expanded={rosterOpen}
              aria-controls="roster-panel"
              onClick={() => setRosterOpen((open) => !open)}
              className="min-h-11 min-w-11 border border-parchment-dim px-3 font-chrome text-sm text-stage-ink"
            >
              Roster
            </button>
          ) : null}
          {dm ? (
            <button
              type="button"
              aria-expanded={settingsOpen}
              aria-controls="settings-drawer"
              onClick={() => setSettingsOpen((open) => !open)}
              className="min-h-11 min-w-11 border border-parchment-dim px-3 font-chrome text-sm text-stage-ink"
              data-testid="settings-toggle"
            >
              Settings
            </button>
          ) : null}
        </div>
      </header>
      <RunRibbon onReopenGate={reopenGate} />
      <FailureBanner />
      <div className="flex min-h-0 flex-1 flex-col gap-3 p-4 lg:flex-row">
        {rosterOpen && !isDesktop ? (
          <div id="roster-panel">
            <RosterPanel />
          </div>
        ) : null}
        <main className="flex min-h-0 flex-1 flex-col gap-3">
          {/* Unit 9b: the unbound player's only way to play is the picker --
              rendered above the stage, purpose stated in its caption. */}
          {unbound && canSend ? (
            <CharacterPicker transport={transport} connId={connId} />
          ) : null}
          <NarrationStage />
          {/* Players are the audience: read-only gate notice, no actions
              (web:711-714). The DM gets the interactive card instead. */}
          {!dm ? <ApprovalNotice /> : null}
        </main>
        <div className="flex min-h-0 flex-col gap-3 overflow-y-auto lg:w-96">
          {/* web:860-861: at >= 1024px the roster is a PERSISTENT right-rail
              panel (no header toggle); below lg it stays behind the drawer. */}
          {isDesktop ? <RosterPanel /> : null}
          {dm && inviteCode !== null ? <InviteCard /> : null}
          {deckVisible ? (
            <div
              className={
                isDesktop
                  ? undefined
                  : "fixed inset-x-0 bottom-0 z-40 max-h-[60vh] overflow-y-auto border-t border-parchment-dim bg-stage-bg p-3"
              }
            >
              <DmControls
                transport={transport}
                connId={connId}
                isDm={dm}
                disabled={closed}
              />
            </div>
          ) : null}
        </div>
      </div>
      {canSend ? <Chat transport={transport} connId={connId} disabled={closed} /> : null}
      {/* R7: the card opens on arrival; Esc closes the visual card only and
          the gate stays parked (ApprovalGate owns that state). */}
      {dm && canSend ? <ApprovalGate transport={transport} connId={connId} /> : null}
      {/* DM-only settings drawer (web:651, web:717): GateLedger + token
          honesty. Players get no entry point at all. */}
      {dm ? (
        <SettingsDrawer open={settingsOpen} onClose={() => setSettingsOpen(false)} />
      ) : null}
    </div>
  );
}
