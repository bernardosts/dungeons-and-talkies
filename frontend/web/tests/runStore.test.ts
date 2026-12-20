// runStore fold tests: the mandated sec-10 run lifecycle cases (web:455-459,
// item 4) -- canceled-after-complete, queued prediction, repeated
// gate_resolved, failed+error pairing -- plus basic transitions. Rules from
// api 4.4 (api:503-527): harness_state is the only lifecycle truth;
// turn_complete never touches the ribbon (api L7).
import { beforeEach, describe, expect, it } from "vitest";
import { useRunStore } from "../src/state/runStore";
import type { HarnessState, ServerFrame } from "../src/wire/frames";

function harness(state: HarnessState, turnSeq: number): ServerFrame {
  return { type: "harness_state", state, turn_seq: turnSeq, room_id: null };
}

function pendingApproval(approvalId: string, tool: string): ServerFrame {
  return {
    type: "pending_approval",
    approval_id: approvalId,
    tool,
    summary: "test gate",
    room_id: null,
  };
}

function errorFrame(message: string): ServerFrame {
  return { type: "error", message, room_id: null };
}

function turnCompleteEvent(seq: number): ServerFrame {
  return { type: "event", seq, kind: "turn_complete", payload: {}, room_id: null };
}

function state() {
  return useRunStore.getState();
}

beforeEach(() => {
  state().reset();
});

describe("basic transitions", () => {
  it("idle -> queued -> started -> complete, with per-turn ledger records", () => {
    expect(state().display).toBe("idle");
    state().applyFrame(harness("queued", 1));
    expect(state().display).toBe("queued");
    state().applyFrame(harness("started", 1));
    expect(state().display).toBe("started");
    expect(state().turnSeq).toBe(1); // R5: marker source is started only.
    state().applyFrame(harness("complete", 1));
    expect(state().display).toBe("complete");
    // Ledger keyed by turn_seq: started created, complete terminal-ized.
    expect(state().ledger[1]).toEqual({ turnSeq: 1, status: "complete" });
  });

  it("turn_complete never touches the ribbon (api:503-505)", () => {
    state().applyFrame(harness("started", 2));
    state().applyFrame(turnCompleteEvent(1));
    expect(state().display).toBe("started");
  });

  it("started supersedes a previous failed run (web:679-680)", () => {
    state().applyFrame(harness("started", 3));
    state().applyFrame(harness("failed", 3));
    state().applyFrame(errorFrame("boom"));
    expect(state().failureMessage).toBe("boom");
    state().applyFrame(harness("started", 4));
    expect(state().display).toBe("started");
    expect(state().failureMessage).toBeNull();
  });
});

describe("canceled-after-complete (api:506-508)", () => {
  it("canceled stays truth: a later complete for the same run does not flip it", () => {
    state().applyFrame(harness("started", 5));
    state().applyFrame(harness("canceled", 5));
    expect(state().display).toBe("canceled");
    state().applyFrame(harness("complete", 5));
    expect(state().display).toBe("canceled");
    expect(state().ledger[5]?.status).toBe("canceled");
  });

  it("a complete for a DIFFERENT run still lands (cancel-of-parked-run nuance)", () => {
    state().applyFrame(harness("started", 6));
    state().applyFrame(harness("canceled", 6));
    state().applyFrame(harness("started", 7));
    state().applyFrame(harness("complete", 7));
    expect(state().display).toBe("complete");
  });
});

describe("queued prediction (api:509-511)", () => {
  it("two queued predictions with the same seq stay separate (no collapse)", () => {
    state().applyFrame(harness("started", 1));
    state().applyFrame(harness("queued", 2));
    state().applyFrame(harness("queued", 2)); // second trigger, same predicted seq
    expect(state().display).toBe("queued");
    expect(state().queuedPredictions).toBe(2);
    // The prediction never becomes the pairing key: turnSeq stays on started.
    expect(state().turnSeq).toBe(1);
  });

  it("never matches queued to a later started by seq", () => {
    state().applyFrame(harness("queued", 3)); // predicts seq 3
    state().applyFrame(harness("started", 4)); // drains with a different seq
    expect(state().display).toBe("started");
    expect(state().turnSeq).toBe(4);
  });
});

describe("repeated gate_resolved (api:512-513)", () => {
  it("is idempotent for the same turn_seq", () => {
    state().applyFrame(harness("started", 8));
    state().applyFrame(pendingApproval("ap-1", "encounter.start"));
    expect(state().display).toBe("gate pending");
    expect(state().gate).toEqual({
      approvalId: "ap-1",
      tool: "encounter.start",
      summary: "test gate",
    });
    state().applyFrame(harness("gate_resolved", 8));
    const once = state();
    expect(once.display).toBe("gate resolved");
    expect(once.gate).toBeNull();
    // Repeat (per-gate resolution + run-exit close): state unchanged.
    state().applyFrame(harness("gate_resolved", 8));
    const twice = state();
    expect(twice.display).toBe("gate resolved");
    expect(twice.gate).toBeNull();
    expect(twice.gateLedger).toEqual(once.gateLedger);
    expect(twice.ledger).toEqual(once.ledger);
  });

  it("gate opened timestamp exists for the ~30s est. countdown (R6)", () => {
    const before = Date.now();
    state().applyFrame(pendingApproval("ap-2", "tool.x"));
    const after = Date.now();
    expect(state().gateOpenedAt).toBeGreaterThanOrEqual(before);
    expect(state().gateOpenedAt).toBeLessThanOrEqual(after);
  });
});

describe("failed + error pairing (api:514-520)", () => {
  it("failed pairs with the NEXT error frame; ribbon failed AND banner message", () => {
    state().applyFrame(harness("started", 9));
    state().applyFrame(harness("failed", 9));
    expect(state().display).toBe("failed");
    // No message yet: the paired error has not landed.
    expect(state().failureMessage).toBeNull();
    state().applyFrame(errorFrame("provider error: connection reset"));
    expect(state().display).toBe("failed");
    expect(state().failureMessage).toBe("provider error: connection reset");
    expect(state().ledger[9]).toEqual({ turnSeq: 9, status: "failed" });
  });

  it("an unpaired error (sender-only, e.g. routing rejection) does not set the banner", () => {
    state().applyFrame(errorFrame("only the DM may approve"));
    expect(state().failureMessage).toBeNull();
    expect(state().display).toBe("idle");
  });
});

describe("reaped (api:521-523)", () => {
  it("held gate lands in the ledger as reaped; a later started continues the run", () => {
    state().applyFrame(harness("started", 10));
    state().applyFrame(pendingApproval("ap-3", "encounter.start"));
    state().applyFrame(harness("reaped", 10));
    expect(state().display).toBe("reaped");
    expect(state().gate).toBeNull();
    expect(state().gateOpenedAt).toBeNull();
    expect(state().gateLedger).toEqual([
      { approvalId: "ap-3", tool: "encounter.start", decision: "reaped" },
    ]);
    // The run then continues (auto-decided).
    state().applyFrame(harness("started", 11));
    expect(state().display).toBe("started");
  });
});

describe("gate_resolved vs terminal truth + double emission (dispatcher.py)", () => {
  // The backend emits gate_resolved at EVERY run exit (finally ~250-256)
  // with the run's turn_seq, and twice per gated run (park resolution
  // :369 + exit close) with the SAME seq. Terminal truth never flips.
  it("complete stays truth: the run-exit gate_resolved(1) does not flip it", () => {
    state().applyFrame(harness("started", 1));
    state().applyFrame(harness("complete", 1));
    state().applyFrame(harness("gate_resolved", 1));
    expect(state().display).toBe("complete");
    expect(state().ledger[1]?.status).toBe("complete");
  });

  it("failed stays truth with its banner: gate_resolved(1) does not flip it", () => {
    state().applyFrame(harness("started", 1));
    state().applyFrame(harness("failed", 1));
    state().applyFrame(errorFrame("boom"));
    state().applyFrame(harness("gate_resolved", 1));
    expect(state().display).toBe("failed");
    expect(state().failureMessage).toBe("boom");
  });

  it("canceled stays truth: gate_resolved(1) does not flip it", () => {
    state().applyFrame(harness("started", 1));
    state().applyFrame(harness("canceled", 1));
    state().applyFrame(harness("gate_resolved", 1));
    expect(state().display).toBe("canceled");
  });

  it("a NEW gated run with a NEW seq after a terminal run still works", () => {
    state().applyFrame(harness("started", 1));
    state().applyFrame(harness("complete", 1));
    state().applyFrame(harness("gate_resolved", 1)); // exit close: ignored
    state().applyFrame(harness("started", 2));
    state().applyFrame(pendingApproval("ap-g2", "tool.g"));
    expect(state().display).toBe("gate pending");
    state().applyFrame(harness("gate_resolved", 2));
    expect(state().display).toBe("gate resolved");
  });
});

describe("gate dismissed state (R7, lives in runStore)", () => {
  it("dismissGate/reopenGate toggle gateDismissed; a new pending_approval resets it", () => {
    expect(state().gateDismissed).toBe(false);
    state().applyFrame(pendingApproval("ap-d1", "tool.d"));
    state().dismissGate();
    expect(state().gateDismissed).toBe(true);
    state().reopenGate();
    expect(state().gateDismissed).toBe(false);
    state().dismissGate();
    // A fresh approval always shows: dismissed does not carry over.
    state().applyFrame(pendingApproval("ap-d2", "tool.d2"));
    expect(state().gateDismissed).toBe(false);
  });
});

describe("gate decision recording (web:715-718)", () => {
  it("approve/reject/steer-veto decisions append to the gate ledger", () => {
    state().applyFrame(harness("started", 12));
    state().applyFrame(pendingApproval("ap-4", "tool.y"));
    state().recordGateDecision("approve");
    expect(state().gateLedger).toEqual([
      { approvalId: "ap-4", tool: "tool.y", decision: "approve" },
    ]);
    // The gate stays open until gate_resolved; once closed, a stray
    // decision records nothing.
    state().applyFrame(harness("gate_resolved", 12));
    state().recordGateDecision("reject");
    expect(state().gateLedger.length).toBe(1);
  });
});
describe("chat_appended fold (U8: the server fan-out is the only chat source)", () => {
  function chatAck(seq: number): ServerFrame {
    return {
      type: "event",
      seq,
      kind: "chat_appended",
      room_id: null,
      payload: { turn_request: { role: "player", text: "hello" } },
    };
  }

  it("live server event folds into ONE line; same-seq replay dedupes; distinct seq lands", () => {
    state().applyFrame(chatAck(2));
    expect(state().stageLines).toHaveLength(1);
    expect(state().stageLines[0]).toMatchObject({
      kind: "chat",
      role: "player",
      text: "hello",
      seq: 2,
    });
    // Resume/replay of the SAME seq: dedupe, no duplicate line.
    state().applyFrame(chatAck(2));
    expect(state().stageLines).toHaveLength(1);
    // A DISTINCT seq is a different line (seq-dedupe only, never content).
    state().applyFrame(chatAck(3));
    expect(state().stageLines).toHaveLength(2);
  });
});
