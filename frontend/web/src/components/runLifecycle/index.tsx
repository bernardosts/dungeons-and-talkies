// Run lifecycle ribbon + room-wide failure banner. The ribbon is the single
// authoritative run-status surface, driven ONLY by harness_state via runStore
// (web:653-658, api 4.4): 9 display states, rules rendered, not interpreted
// (api L7: turn_complete never touches the ribbon). The failure banner shows
// the error message paired with the latest failed run (web:678-680, api
// 4.4/4.6), distinct from the sender-only toast stack.
import { useRunStore, type RunDisplayState } from "../../state/runStore";

// Labels for the 9 ribbon states (web:654). Unit 7b: the chip text carries
// a "turn: " prefix so the run state can never be misread as room phase
// (the header chip shows the room phase, e.g. "ACTIVE"). "idle" is the
// client-side initial state (api:527); "gate pending" is derived from
// pending_approval arrival (web:834); "reaped" shows the auto-decline note
// (api:521-523).
const STATE_LABEL: Record<RunDisplayState, string> = {
  idle: "idle",
  queued: "queued",
  started: "started",
  "gate pending": "gate pending",
  "gate resolved": "gate resolved",
  complete: "complete",
  failed: "failed",
  canceled: "canceled",
  reaped: "reaped",
};

// Chip colors per state; terminal states settle (no loop), web:553-554.
const STATE_CLASS: Record<RunDisplayState, string> = {
  idle: "border-parchment-dim text-parchment-dim",
  queued: "border-parchment-dim text-parchment-dim",
  started: "border-signal-green text-signal-green",
  "gate pending": "border-parchment-dim text-parchment-dim",
  "gate resolved": "border-parchment-dim text-stage-ink",
  complete: "border-signal-green text-signal-green",
  failed: "border-signal-red text-signal-red",
  canceled: "border-parchment-dim text-stage-ink",
  reaped: "border-parchment-dim text-parchment-dim",
};

export interface RunRibbonProps {
  // Ruling R7: while the gate stays parked after the card was closed with
  // Esc, the ribbon "gate pending" chip is the reopen affordance.
  onReopenGate?: () => void;
}

export function RunRibbon({ onReopenGate }: RunRibbonProps) {
  const display = useRunStore((s) => s.display);
  const turnSeq = useRunStore((s) => s.turnSeq);
  const gate = useRunStore((s) => s.gate);

  const isGateChip = display === "gate pending";
  const chipClass = `border px-2 py-1 font-chrome text-xs ${STATE_CLASS[display]}`;

  return (
    <div role="status" aria-live="polite" className="flex items-center gap-2 px-4 py-2">
      {isGateChip && onReopenGate !== undefined ? (
        <button
          type="button"
          onClick={onReopenGate}
          className={`${chipClass} min-h-11 cursor-pointer`}
          data-testid="ribbon-state"
        >
          {`turn: ${STATE_LABEL[display]}`}
          {gate !== null ? ` -- ${gate.tool}` : ""}
        </button>
      ) : (
        <span className={chipClass} data-testid="ribbon-state">
          {`turn: ${STATE_LABEL[display]}`}
        </span>
      )}
      {/* Ruling R5: client-side "turn N" marker from the started turn_seq. */}
      {display !== "idle" && turnSeq !== null ? (
        <span className="font-chrome text-xs text-parchment-dim" data-testid="ribbon-turn">
          {`turn ${turnSeq}`}
        </span>
      ) : null}
      {display === "reaped" ? (
        <span className="font-chrome text-xs text-parchment-dim" data-testid="ribbon-note">
          auto-declined by watchdog
        </span>
      ) : null}
    </div>
  );
}

// Visible when the latest run failed AND the paired error frame has landed
// (api:514-520): ribbon shows "failed", this banner shows the message
// verbatim. role="alert" for errors and failed-run banners (web:564-565).
export function FailureBanner() {
  const display = useRunStore((s) => s.display);
  const failureMessage = useRunStore((s) => s.failureMessage);
  if (display !== "failed" || failureMessage === null) {
    return null;
  }
  return (
    <div
      role="alert"
      className="border-b border-signal-red bg-stage-bg px-4 py-2 font-chrome text-sm text-signal-red"
      data-testid="failure-banner"
    >
      {failureMessage}
    </div>
  );
}