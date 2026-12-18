// Approval gate tests (D3): approve/reject POST with the explicit approval
// id, Esc closes VISUALLY only and never sends a decision (R7 / web:566-568),
// no edit affordance (R3), the est. reaper countdown labeled "est." is
// replaced by the auto-decline note when reaped lands (R6), and wire errors
// display verbatim.
import { act, fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useRoomStore } from "../src/state/roomStore";
import { useRunStore } from "../src/state/runStore";
import { ApprovalGate, ApprovalNotice } from "../src/components/approvalGate";
import { TransportError, type Transport } from "../src/api/transport";
import type { ClientFrame, ServerFrame } from "../src/wire/frames";

function roomCreated(): ServerFrame {
  return {
    type: "event",
    seq: 1,
    kind: "room_created",
    room_id: null,
    payload: {
      room_id: "room-1",
      title: "The tavern",
      dm_player_id: "dm-1",
      player_id: "owner-1",
      invite_code: "ab12cd34ef567890",
      owner_token: "ot",
    },
  };
}

function pendingApproval(): ServerFrame {
  return {
    type: "pending_approval",
    approval_id: "ap-1",
    tool: "encounter.start",
    summary: "Start a goblin encounter?",
    room_id: null,
  };
}

function fakeTransport(sendImpl?: (frame: ClientFrame) => Promise<void>): Transport & { sent: ClientFrame[] } {
  const sent: ClientFrame[] = [];
  return {
    sent,
    open: () => {},
    send: (
      _connId: string,
      frame: ClientFrame,
    ): Promise<void> => {
      sent.push(frame);
      return sendImpl !== undefined ? sendImpl(frame) : Promise.resolve();
    },
    onFrame: () => () => {},
    close: () => {},
  };
}

function setup(transport: Transport) {
  act(() => {
    useRoomStore.getState().applyFrame(roomCreated());
    useRunStore.getState().applyFrame(pendingApproval());
  });
  return render(<ApprovalGate transport={transport} connId="conn-1" />);
}

beforeEach(() => {
  useRoomStore.getState().reset();
  useRunStore.getState().reset();
});

describe("ApprovalGate", () => {
  it("approve POSTs the decision with the explicit approval id and room id", async () => {
    const transport = fakeTransport();
    setup(transport);
    fireEvent.click(screen.getByTestId("gate-approve"));
    expect(transport.sent).toEqual([
      { type: "approval", approval_id: "ap-1", decision: "approve", room_id: "room-1" },
    ]);
    // The ledger records the decision ONLY after the send resolved
    // (zero ack; lifecycle follows).
    await vi.waitFor(() => {
      expect(useRunStore.getState().gateLedger).toEqual([
        { approvalId: "ap-1", tool: "encounter.start", decision: "approve" },
      ]);
    });
  });

  it("a failing send records NO ledger entry; the card stays with the verbatim error", async () => {
    const transport = fakeTransport(() =>
      Promise.reject(new TransportError(400, "only the DM may approve", "{}")),
    );
    setup(transport);
    fireEvent.click(screen.getByTestId("gate-approve"));
    expect(await screen.findByTestId("gate-error")).toBeTruthy();
    expect(screen.getByTestId("gate-error").textContent).toBe("only the DM may approve");
    // The decision never reached the server: nothing in the ledger.
    expect(useRunStore.getState().gateLedger).toEqual([]);
    // The card stays open so the DM can retry.
    expect(screen.getByRole("dialog")).toBeTruthy();
  });

  it("reject POSTs the decision with the explicit approval id", () => {
    const transport = fakeTransport();
    setup(transport);
    fireEvent.click(screen.getByTestId("gate-reject"));
    expect(transport.sent).toEqual([
      { type: "approval", approval_id: "ap-1", decision: "reject", room_id: "room-1" },
    ]);
  });

  it("Esc closes the card VISUALLY only and never sends a decision (R7)", () => {
    const transport = fakeTransport();
    setup(transport);
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(transport.sent).toEqual([]);
    // The gate stays parked in runStore -- ambiguity would be a game bug.
    expect(useRunStore.getState().gate?.approvalId).toBe("ap-1");
    // The dismissed flag is store-owned (the ribbon chip reopens from it).
    expect(useRunStore.getState().gateDismissed).toBe(true);
  });

  it("the ribbon chip reopen action re-shows the dismissed card, sending ZERO frames (R7)", () => {
    const transport = fakeTransport();
    setup(transport);
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
    act(() => {
      useRunStore.getState().reopenGate();
    });
    expect(screen.getByRole("dialog")).toBeTruthy();
    expect(transport.sent).toEqual([]);
  });

  it("a new pending_approval resets dismissed: the fresh card shows", () => {
    const transport = fakeTransport();
    setup(transport);
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
    act(() => {
      useRunStore.getState().applyFrame({
        type: "pending_approval",
        approval_id: "ap-2",
        tool: "scene.next",
        summary: "Move to the next scene?",
        room_id: null,
      });
    });
    expect(screen.getByRole("dialog")).toBeTruthy();
    expect(screen.getByTestId("gate-tool").textContent).toBe("scene.next");
  });

  it("offers no edit decision affordance (R3)", () => {
    setup(fakeTransport());
    expect(screen.queryByRole("button", { name: /edit/i })).toBeNull();
  });

  it("shows the est. reaper countdown labeled 'est.'; reaped replaces it with the auto-decline note (R6)", () => {
    setup(fakeTransport());
    const countdown = screen.getByTestId("gate-countdown");
    expect(countdown.textContent).toContain("est.");
    expect(countdown.textContent).toContain("30");
    act(() => {
      useRunStore.getState().applyFrame({
        type: "harness_state",
        state: "reaped",
        turn_seq: 1,
        room_id: null,
      });
    });
    // The estimate is gone; the truth replaces it.
    expect(screen.queryByTestId("gate-countdown")).toBeNull();
    expect(screen.getByTestId("gate-reaped-note")).toBeTruthy();
  });

  it("displays a transport-level wire error verbatim", async () => {
    const transport = fakeTransport(() =>
      Promise.reject(new TransportError(400, "only the DM may approve", "{}")),
    );
    setup(transport);
    fireEvent.click(screen.getByTestId("gate-approve"));
    expect(await screen.findByTestId("gate-error")).toBeTruthy();
    expect(screen.getByTestId("gate-error").textContent).toBe("only the DM may approve");
  });
});

describe("ApprovalNotice", () => {
  it("player read-only inline notice: tool + summary, no actions, no countdown", () => {
    act(() => {
      useRoomStore.getState().applyFrame(roomCreated());
      useRunStore.getState().applyFrame(pendingApproval());
    });
    render(<ApprovalNotice />);
    expect(screen.getByTestId("approval-notice").textContent).toBe(
      'the DM is deciding: encounter.start -- "Start a goblin encounter?"',
    );
    expect(screen.queryByRole("button")).toBeNull();
    expect(screen.queryByText(/est\./)).toBeNull();
  });

  it("renders nothing while no gate is open", () => {
    render(<ApprovalNotice />);
    expect(screen.queryByTestId("approval-notice")).toBeNull();
  });
});
