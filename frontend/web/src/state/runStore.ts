// Run store: run-scoped fold over harness_state frames (+ gate/ledger events).
// Owns the harness machine, the current approval gate, the gate ledger and the
// per-turn ledger. Room-scoped state stays in roomStore (ruling R4); this store
// is separate and roomStore is untouched. Rules rendered, not interpreted
// (api 4.4, api L7, web:651-655):
// - turn_complete never touches the ribbon (api:503-505).
// - canceled stays truth even if a later complete arrives for the same run
//   (api:506-508).
// - queued.turn_seq is a prediction, never a pairing key (api:509-511).
// - gate_resolved repeats are idempotent (api:512-513).
// - failed pairs with the next error frame; ribbon + banner show both
//   (api:514-520).
// - reaped shows the auto-decline note; the run then continues (api:521-523).
import { create } from "zustand";
import type { HarnessState, PendingApprovalFrame, ServerFrame } from "../wire/frames";

// The 9 ribbon display states (web:654); "idle" is the client-side initial
// state (api:527: an idle room adds nothing), the rest are wire-derived.
export type RunDisplayState =
  | "idle"
  | "queued"
  | "started"
  | "gate pending"
  | "gate resolved"
  | "complete"
  | "failed"
  | "canceled"
  | "reaped";

export type GateLedgerDecision = "approve" | "reject" | "steer-veto" | "reaped";

// Terminal run displays: truth that never flips. The backend emits
// gate_resolved at EVERY run exit (dispatcher.py finally ~250-256), even for
// runs that ended complete/failed/canceled -- those frames are ignored.
const TERMINAL_DISPLAYS: ReadonlySet<RunDisplayState> = new Set([
  "complete",
  "failed",
  "canceled",
]);

// Ephemeral, per-session gate ledger entry (web:715-718): tool, decision, how.
export interface GateLedgerEntry {
  approvalId: string;
  tool: string;
  decision: GateLedgerDecision;
}

// Per-turn ledger record, keyed by turn_seq (started creates/updates;
// complete/canceled/failed/reaped terminal-ize it).
export type LedgerStatus = HarnessState;
export interface LedgerEntry {
  turnSeq: number;
  status: LedgerStatus;
}

export interface GateState {
  approvalId: string;
  tool: string;
  summary: string;
}

// --- Stage line log (ruling R4: the stage fold lives in runStore) ---

export type ChatRole = "player" | "dm_steer";

// One stage line. Narration lines come in the api L2 dual shape: live
// `narration` frames (no seq) and replayed `event kind="narration"` (with
// seq) render identically -- the fold keeps both, deduped by seq where both
// shapes carry one. Chat lines (ruling R2) carry the role label; turn
// markers (ruling R5) are client-side grouping rules, never sent.
export type StageLine =
  | { kind: "narration"; text: string; speaker?: string; seq?: number }
  | { kind: "chat"; role: ChatRole; text: string; seq?: number }
  | { kind: "turn"; turn: number };

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

// Replayed narration event payload {text, speaker?} (api L2). Missing text ->
// skip (defensive fold, ruling R2 discipline).
export function parseNarrationPayload(
  seq: number | undefined,
  payload: unknown,
): StageLine | null {
  if (!isPlainRecord(payload)) {
    return null;
  }
  const text = payload.text;
  if (typeof text !== "string") {
    return null;
  }
  const speaker = payload.speaker;
  const line: StageLine = {
    kind: "narration",
    text,
    ...(seq !== undefined ? { seq } : {}),
  };
  if (typeof speaker === "string") {
    line.speaker = speaker;
  }
  return line;
}

// chat_appended fold (ruling R2): read role/text from payload.{role,text}
// OR payload.turn_request.{role,text} (host_bridge.py:89-105 confirms both
// key locations are real). Both player and dm_steer render; dm_steer never
// replays is a BACKEND guarantee (api:467) -- the fold stays defensive and
// seq-dedupes whatever arrives. Missing text -> skip.
export function parseChatPayload(
  seq: number | undefined,
  payload: unknown,
): StageLine | null {
  if (!isPlainRecord(payload)) {
    return null;
  }
  const sources: Record<string, unknown>[] = [payload];
  if (isPlainRecord(payload.turn_request)) {
    sources.push(payload.turn_request);
  }
  for (const source of sources) {
    const role = source.role;
    const text = source.text;
    if ((role === "player" || role === "dm_steer") && typeof text === "string") {
      return {
        kind: "chat",
        role,
        text,
        ...(seq !== undefined ? { seq } : {}),
      };
    }
  }
  return null;
}

// Pure fold: append one line, deduping by seq anchor where both shapes carry
// a seq (api L2: live narration has no seq, replayed events do -- dedupe is
// only possible when a seq is present). A repeated turn marker for the same
// turn number never doubles (defensive against repeated started frames).
export function foldStageLine(lines: StageLine[], incoming: StageLine): StageLine[] {
  if (incoming.kind === "turn") {
    const last = lines[lines.length - 1];
    if (last !== undefined && last.kind === "turn" && last.turn === incoming.turn) {
      return lines;
    }
    return [...lines, incoming];
  }
  if (incoming.seq !== undefined && lines.some((line) => "seq" in line && line.seq === incoming.seq)) {
    return lines;
  }
  return [...lines, incoming];
}

// Ruling R5: the "turn N" marker is client-side only (never sent); N is the
// turn_seq of the harness_state started frame.
export function turnMarker(turn: number): StageLine {
  return { kind: "turn", turn };
}

export interface RunStore {
  display: RunDisplayState;
  // turn_seq of the current run, from the started frame only (ruling R5: the
  // "turn N" marker is client-side only; queued predictions never set it).
  turnSeq: number | null;
  // Count of queued predictions received (they never collapse by seq: several
  // triggers can predict the same seq, api:509-511).
  queuedPredictions: number;
  gate: GateState | null;
  // Timestamp when the gate opened, for the client-side ~30s "est." countdown
  // (ruling R6); replaced by reaped truth.
  gateOpenedAt: number | null;
  gateLedger: GateLedgerEntry[];
  ledger: Record<number, LedgerEntry>;
  // R7: Esc closes the approval card VISUALLY only; the gate stays parked.
  // This flag lives in the store (not in the card) so the ribbon "gate
  // pending" chip can reopen the card; a new pending_approval resets it.
  gateDismissed: boolean;
  // Paired error message for the failed run (ribbon + banner show both);
  // null until the error frame after failed lands (api:514-520).
  failureMessage: string | null;
  // The stage line log (ruling R4): ordered narration + chat + turn-marker
  // lines folded from frames (and local echoes).
  stageLines: StageLine[];
  applyFrame(frame: ServerFrame): void;
  // Local echo of a chat line on send (L1, api:687-690): rendered locally,
  // never claimed as a delivered ack.
  echoChatLine(role: ChatRole, text: string): void;
  // DM approval decision, recorded from the approval frame the DM sends
  // (zero ack; the lifecycle follows via gate_resolved / terminal frames).
  recordGateDecision(decision: Exclude<GateLedgerDecision, "reaped">): void;
  // DM steer-at-gate veto (api 3.6: steer-at-gate ALWAYS declines):
  // a steer sent while a gate is open records the veto in the ledger
  // (how = steer-veto, web:717-718). Same open-gate guard as
  // recordGateDecision; no wire surface is added (the steer IS the decline).
  recordSteerVeto(): void;
  // R7: dismissGate closes the card visually (gate stays parked);
  // reopenGate (the ribbon chip action) re-shows it. Neither sends a frame.
  dismissGate(): void;
  reopenGate(): void;
  reset(): void;
}

// Full internal state (includes the pairing/truth tracking fields that the
// public RunStore interface does not expose).
type RunStoreFull = RunStore & {
  awaitingError: boolean;
  canceledTurnSeq: number | null;
  // turn_seqs of gate_resolved frames already folded in: the backend emits
  // gate_resolved twice per gated run (park resolution dispatcher.py:369 +
  // the unconditional run-exit close ~dispatcher.py:250-256) with the SAME
  // turn_seq; repeats are ignored (api:512-513).
  seenGateResolved: Set<number>;
};
type StoreSet = (partial: Partial<RunStoreFull>) => void;
type StoreGet = () => RunStoreFull;

function initial() {
  return {
    display: "idle" as RunDisplayState,
    turnSeq: null,
    queuedPredictions: 0,
    gate: null,
    gateOpenedAt: null,
    gateLedger: [] as GateLedgerEntry[],
    ledger: {} as Record<number, LedgerEntry>,
    failureMessage: null,
    awaitingError: false,
    canceledTurnSeq: null,
    seenGateResolved: new Set<number>(),
    gateDismissed: false,
    stageLines: [] as StageLine[],
  };
}

export const useRunStore = create<RunStoreFull>((set, get) => ({
  ...initial(),
  awaitingError: false,
  canceledTurnSeq: null,
  seenGateResolved: new Set<number>(),

  applyFrame: (frame: ServerFrame): void => {
    if (frame.type === "harness_state") {
      applyHarness(frame.state, frame.turn_seq, set, get);
      return;
    }
    if (frame.type === "pending_approval") {
      openGate(frame, set);
      return;
    }
    if (frame.type === "narration") {
      // Live narration (api L2 dual shape, live half): no seq, appended as-is.
      const line: StageLine = { kind: "narration", text: frame.text };
      if (frame.speaker !== undefined) {
        line.speaker = frame.speaker;
      }
      set((state) => ({ stageLines: foldStageLine(state.stageLines, line) }));
      return;
    }
    if (frame.type === "event") {
      if (frame.kind === "narration") {
        // Replayed narration (api L2 dual shape, replay half): dedupe by seq.
        const line = parseNarrationPayload(frame.seq, frame.payload);
        if (line !== null) {
          set((state) => ({ stageLines: foldStageLine(state.stageLines, line) }));
        }
        return;
      }
      if (frame.kind === "chat_appended") {
        const line = parseChatPayload(frame.seq, frame.payload);
        if (line !== null) {
          set((state) => ({ stageLines: foldStageLine(state.stageLines, line) }));
        }
        return;
      }
      return;
    }
    if (frame.type === "error") {
      // Only the error paired with a failed run reaches the FailureBanner;
      // sender-only errors route to the toast stack (web:678-680).
      if (get().awaitingError) {
        set({ failureMessage: frame.message, awaitingError: false });
      }
      return;
    }
    // Everything else (including turn_complete events, api:503-505) never
    // touches the run lifecycle.
  },

  echoChatLine: (role: ChatRole, text: string): void => {
    set((state) => ({
      stageLines: foldStageLine(state.stageLines, { kind: "chat", role, text }),
    }));
  },

  recordGateDecision: (decision): void => {
    appendGateLedger(decision, set, get);
  },

  recordSteerVeto: (): void => {
    appendGateLedger("steer-veto", set, get);
  },

  dismissGate: (): void => {
    set({ gateDismissed: true });
  },

  reopenGate: (): void => {
    set({ gateDismissed: false });
  },

  reset: (): void => {
    set(initial());
  },
}));

// Ledger append shared by recordGateDecision and recordSteerVeto: the
// decision frames carry no approval_id; attach to the open gate if any.
function appendGateLedger(
  decision: GateLedgerDecision,
  set: StoreSet,
  get: StoreGet,
): void {
  const current = get();
  const gate = current.gate;
  if (gate === null) {
    return;
  }
  set({
    gateLedger: [
      ...current.gateLedger,
      { approvalId: gate.approvalId, tool: gate.tool, decision },
    ],
  });
}

function openGate(frame: PendingApprovalFrame, set: StoreSet): void {
  set({
    gate: { approvalId: frame.approval_id, tool: frame.tool, summary: frame.summary },
    gateOpenedAt: Date.now(),
    display: "gate pending",
    // A fresh approval always shows: a dismissed previous card does not
    // carry over (R7).
    gateDismissed: false,
  });
}

function applyHarness(
  state: HarnessState,
  turnSeq: number,
  set: StoreSet,
  get: StoreGet,
): void {
  const current = get();
  const ledgerUp = (status: LedgerStatus) => ({
    ledger: { ...current.ledger, [turnSeq]: { turnSeq, status } },
  });

  switch (state) {
    case "started": {
      // A new run supersedes any previous failed pairing (web:679-680: the
      // banner lives until the run is superseded). Ruling R5: the client-side
      // "turn N" marker is inserted here, grouped with the lines that follow.
      set({
        display: "started",
        turnSeq,
        failureMessage: null,
        awaitingError: false,
        ...ledgerUp("started"),
        stageLines: foldStageLine(current.stageLines, turnMarker(turnSeq)),
      });
      return;
    }
    case "queued": {
      // Prediction only: never matched to a later started by seq; the count
      // keeps same-seq predictions separate (api:509-511).
      set({ display: "queued", queuedPredictions: current.queuedPredictions + 1 });
      return;
    }
    case "gate_resolved": {
      // Terminal truth never flips: a run that ended complete/failed/
      // canceled still gets an exit gate_resolved (dispatcher.py finally
      // ~250-256) -- ignore it. Otherwise: the backend emits gate_resolved
      // twice per gated run with the SAME turn_seq (park resolution
      // dispatcher.py:369 + the exit close), so a seq already seen is a
      // repeat (api:512-513) and is ignored too.
      if (TERMINAL_DISPLAYS.has(current.display)) {
        return;
      }
      if (current.seenGateResolved.has(turnSeq)) {
        return;
      }
      const seen = new Set(current.seenGateResolved);
      seen.add(turnSeq);
      set({
        display: "gate resolved",
        gate: null,
        gateOpenedAt: null,
        seenGateResolved: seen,
      });
      return;
    }
    case "complete": {
      // canceled stays truth for the same run (api:506-508).
      if (current.canceledTurnSeq === turnSeq) {
        return;
      }
      set({ display: "complete", ...ledgerUp("complete") });
      return;
    }
    case "failed": {
      // failed is paired with the next error frame; ribbon shows failed now,
      // banner shows the message when it lands (api:514-520).
      set({ display: "failed", awaitingError: true, ...ledgerUp("failed") });
      return;
    }
    case "canceled": {
      set({ display: "canceled", canceledTurnSeq: turnSeq, ...ledgerUp("canceled") });
      return;
    }
    case "reaped": {
      // Watchdog auto-decline: if a gate was held, it lands in the ledger as
      // reaped; the countdown is replaced by truth (ruling R6). The run then
      // continues auto-decided (api:521-523).
      const gate = current.gate;
      set({
        display: "reaped",
        gate: null,
        gateOpenedAt: null,
        ...(gate !== null
          ? {
              gateLedger: [
                ...current.gateLedger,
                { approvalId: gate.approvalId, tool: gate.tool, decision: "reaped" as const },
              ],
            }
          : {}),
        ...ledgerUp("reaped"),
      });
      return;
    }
  }
}