// Approval gate (digest sec 6, rulings R3/R6/R7): the DM approval card is a
// Radix Dialog over a dimmed stage -- focus-trapped, opened on arrival. Esc is
// NOT mapped to reject: Esc merely closes the visual card, the gate stays
// parked (web:566-568); the ribbon "gate pending" chip is the reopen
// affordance and is D1's -- this module only renders the card. R3: Approve
// and Reject buttons ONLY; `edit` stays wire-typed but is not surfaced. R6:
// the reaper countdown is a ~30s client-side ESTIMATE labeled "est." from
// gateOpenedAt; when runStore says reaped, the estimate is replaced by the
// auto-decline note. Decisions POST {approval_id, decision, room_id} through
// the App-owned transport (same send path as the composer); transport-level
// failures display the message VERBATIM.
import { useEffect, useState } from "react";
import * as Dialog from "@radix-ui/react-dialog";
import type { ClientFrame } from "../../wire/frames";
import { TransportError, type Transport } from "../../api/transport";
import { useRoomStore } from "../../state/roomStore";
import { useRunStore } from "../../state/runStore";

// api:541-544: the reaper auto-declines after a 30s timeout. The wire never
// transmits the deadline, so the client counts down an estimate (R6).
const REAPER_ESTIMATE_SECONDS = 30;

export interface ApprovalGateProps {
  transport: Transport;
  connId: string;
}

export function ApprovalGate({ transport, connId }: ApprovalGateProps) {
  const gate = useRunStore((s) => s.gate);
  const gateOpenedAt = useRunStore((s) => s.gateOpenedAt);
  const display = useRunStore((s) => s.display);
  const roomId = useRoomStore((s) => s.roomId);
  // R7: Esc closes the VISUAL card only; the gate stays parked in runStore.
  // The dismissed flag lives in runStore (gateDismissed): reset to false on
  // a new pending_approval, cleared by the ribbon chip reopen action.
  const gateDismissed = useRunStore((s) => s.gateDismissed);
  const [wireError, setWireError] = useState<string | null>(null);
  const approvalId = gate?.approvalId ?? null;

  // Adjust state during render when a NEW gate arrives (React-sanctioned
  // pattern; no effect): a fresh approval resets the wire error (dismissed
  // is store-owned and openGate resets it).
  const [lastApprovalId, setLastApprovalId] = useState(approvalId);
  if (lastApprovalId !== approvalId) {
    setLastApprovalId(approvalId);
    setWireError(null);
  }

  const open = gate !== null && !gateDismissed;

  const decide = (decision: "approve" | "reject"): void => {
    if (gate === null || roomId === null) {
      return;
    }
    const frame: ClientFrame = {
      type: "approval",
      approval_id: gate.approvalId,
      decision,
      room_id: roomId,
    };
    // Zero ack frames from the handler (api:343-345): the lifecycle follows
    // via gate_resolved / terminal frames. The ledger records the decision
    // ONLY after the transport send resolved: on TransportError the decision
    // never reached the server, so it must not enter the ledger.
    void transport
      .send(connId, frame)
      .then(() => {
        useRunStore.getState().recordGateDecision(decision);
      })
      .catch((err: unknown) => {
        // Routing errors ("only the DM may approve", "approval requires an
        // open gate") arrive as error frames on the stream; a transport-level
        // failure message is displayed VERBATIM (web:726-727).
        setWireError(err instanceof TransportError ? err.message : "send failed");
      });
  };

  return (
    <>
      {open && gate !== null ? (
        <Dialog.Root
          open={open}
          onOpenChange={(next: boolean) => {
            // Esc / outside interaction: visual close ONLY, never a decision.
            if (!next) {
              useRunStore.getState().dismissGate();
            }
          }}
        >
          <Dialog.Portal>
            <Dialog.Overlay className="fixed inset-0 bg-black/60" data-testid="gate-overlay" />
            <Dialog.Content className="fixed left-1/2 top-1/2 w-full max-w-md -translate-x-1/2 -translate-y-1/2 border border-parchment-dim bg-stage-bg p-4">
              <Dialog.Title className="font-chrome text-base text-stage-ink">
                approval required
              </Dialog.Title>
              <Dialog.Description className="mt-2 flex flex-col gap-1 font-chrome text-sm text-stage-ink">
                <span data-testid="gate-tool">{gate.tool}</span>
                <span data-testid="gate-summary">{gate.summary}</span>
              </Dialog.Description>
              <p className="mt-2 font-chrome text-xs text-parchment-dim" data-testid="gate-countdown">
                <EstCountdown gateOpenedAt={gateOpenedAt} />
              </p>
              <div className="mt-3 flex gap-2">
                <button
                  type="button"
                  disabled={roomId === null}
                  onClick={() => decide("approve")}
                  className="min-h-11 min-w-11 border border-signal-green px-4 font-chrome text-sm text-signal-green"
                  data-testid="gate-approve"
                >
                  Approve
                </button>
                <button
                  type="button"
                  disabled={roomId === null}
                  onClick={() => decide("reject")}
                  className="min-h-11 min-w-11 border border-parchment-dim px-4 font-chrome text-sm text-stage-ink"
                  data-testid="gate-reject"
                >
                  Reject
                </button>
              </div>
              {wireError !== null ? (
                <p role="alert" className="mt-2 font-chrome text-xs text-signal-red" data-testid="gate-error">
                  {wireError}
                </p>
              ) : null}
            </Dialog.Content>
          </Dialog.Portal>
        </Dialog.Root>
      ) : null}
      {display === "reaped" ? (
        // R6: when runStore says reaped, the estimate is replaced by the
        // truth; the fixed narration line ("the DM is slow to respond;
        // nothing happens") arrives as a frame and is never hardcoded here.
        <p className="font-chrome text-xs text-parchment-dim" data-testid="gate-reaped-note">
          the gate was auto-declined by the watchdog (reaped)
        </p>
      ) : null}
    </>
  );
}

// R6 countdown: a separate component mounted ONLY while the gate is held, so
// the ~1s tick never runs outside a gate and no state is set inside an effect
// body beyond the interval callback (react-hooks/set-state-in-effect).
function EstCountdown({ gateOpenedAt }: { gateOpenedAt: number | null }) {
  const [nowMs, setNowMs] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNowMs(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);
  if (gateOpenedAt === null) {
    return <>est. ?s</>;
  }
  const remaining = Math.min(
    REAPER_ESTIMATE_SECONDS,
    Math.max(0, REAPER_ESTIMATE_SECONDS - Math.floor((nowMs - gateOpenedAt) / 1000)),
  );
  return <>{`est. ${remaining}s to auto-decline`}</>;
}

// Player-facing read-only inline notice (web:711-714, web:774): no actions,
// no countdown -- players are the audience and audience is the point.
export function ApprovalNotice() {
  const gate = useRunStore((s) => s.gate);
  if (gate === null) {
    return null;
  }
  return (
    <p className="font-chrome text-sm text-stage-ink" data-testid="approval-notice">
      {`the DM is deciding: ${gate.tool} -- "${gate.summary}"`}
    </p>
  );
}
