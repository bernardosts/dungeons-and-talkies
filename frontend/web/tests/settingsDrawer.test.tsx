// Unit 5 settings drawer tests (reviewer-B O1, web:651/715-718/753-757):
// the DM header settings entry point + drawer (GateLedger with the
// "local only" honesty label and the token-honesty block), DM-only
// visibility, and the ledger gap closure -- all four "how" values of
// web:717-718 now reach the ledger: approve/reject (approvalGate, recorded
// after the send resolves -- reviewer-A fix 3, unchanged), reaped (applyHarness
// while a gate is open) and steer-veto (steer sent at an open gate).
import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useRoomStore } from "../src/state/roomStore";
import { useRunStore } from "../src/state/runStore";
import { GameTable } from "../src/components/gameTable";
import { Chat } from "../src/components/chat";
import type { Transport } from "../src/api/transport";
import type { ClientFrame, ServerFrame } from "../src/wire/frames";

// Same deterministic matchMedia stub as gameTable.test.tsx: collapsed path.
function matchMediaStub(matches: boolean): typeof window.matchMedia {
  return ((query: string) => ({
    matches,
    media: query,
    onchange: null,
    addListener: () => {},
    removeListener: () => {},
    addEventListener: () => {},
    removeEventListener: () => {},
    dispatchEvent: () => false,
  })) as unknown as typeof window.matchMedia;
}

window.matchMedia = matchMediaStub(false);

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
      invite_code: "IC-42",
      owner_token: "ot",
    },
  };
}

function pendingApproval(approvalId: string, tool: string): ServerFrame {
  return {
    type: "pending_approval",
    approval_id: approvalId,
    tool,
    summary: "Start a goblin encounter?",
    room_id: null,
  };
}

function fakeTransport(): Transport & { sent: ClientFrame[] } {
  const sent: ClientFrame[] = [];
  return {
    sent,
    open: () => {},
    send: (_connId: string, frame: ClientFrame): Promise<void> => {
      sent.push(frame);
      return Promise.resolve();
    },
    onFrame: () => () => {},
    close: () => {},
  };
}

function runState() {
  return useRunStore.getState();
}

function renderAsDm() {
  act(() => {
    useRoomStore.getState().applyFrame(roomCreated());
  });
}

function renderAsPlayer() {
  act(() => {
    useRoomStore.getState().applyFrame(roomCreated());
    useRoomStore.getState().applyFrame({
      type: "auth_ok",
      room_id: "room-1",
      player_id: "p-2",
      is_dm: false,
    });
  });
}

beforeEach(() => {
  useRoomStore.getState().reset();
  runState().reset();
  vi.restoreAllMocks();
});

afterEach(() => {
  window.matchMedia = matchMediaStub(false);
});

describe("SettingsDrawer entry point + content (web:651, web:715-718, web:753-757)", () => {
  it("DM sees the settings button; the player gets no settings entry point", () => {
    renderAsDm();
    const { unmount } = render(<GameTable />);
    expect(screen.getByTestId("settings-toggle")).toBeTruthy();
    unmount();
    renderAsPlayer();
    render(<GameTable />);
    expect(screen.queryByTestId("settings-toggle")).toBeNull();
    expect(screen.queryByTestId("settings-drawer")).toBeNull();
  });

  it("drawer opens from the header, lists the ledger and closes on Esc", () => {
    renderAsDm();
    act(() => {
      runState().applyFrame(pendingApproval("ap-1", "encounter.start"));
      runState().recordGateDecision("approve");
    });
    render(<GameTable />);
    const toggle = screen.getByTestId("settings-toggle");
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    fireEvent.click(toggle);
    expect(screen.getByTestId("settings-drawer")).toBeTruthy();
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    // The ledger lists the recorded entry (tool + decision).
    expect(screen.getByTestId("ledger-entry").textContent).toBe(
      "encounter.start -- approve",
    );
    expect(screen.queryByTestId("ledger-empty")).toBeNull();
    // Esc closes the drawer (visual close only).
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByTestId("settings-drawer")).toBeNull();
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
  });

  it("empty ledger shows the 'no gates this session' state + the local-only label", () => {
    renderAsDm();
    render(<GameTable />);
    fireEvent.click(screen.getByTestId("settings-toggle"));
    // api L5 (web:718): the ledger is ephemeral client memory, labeled as such.
    expect(screen.getByTestId("ledger-local-note").textContent).toBe(
      "local only -- not replayed after reload",
    );
    expect(screen.getByTestId("ledger-empty").textContent).toBe(
      "no gates this session",
    );
  });

  it("token-honesty block states the identity hold and the no-recovery fact", () => {
    renderAsDm();
    render(<GameTable />);
    fireEvent.click(screen.getByTestId("settings-toggle"));
    // web:755: plain honesty, no fake recovery flows.
    expect(screen.getByTestId("token-identity").textContent).toBe(
      "this browser holds your room identity",
    );
    expect(screen.getByTestId("token-recovery").textContent).toBe(
      "re-join mints a fresh player; a lost DM token has no v1 recovery",
    );
  });
});

describe("ledger gap closure: all four 'how' values (web:717-718)", () => {
  it("reaped while a gate is open records a 'reaped' ledger entry", () => {
    act(() => {
      runState().applyFrame({
        type: "harness_state",
        state: "started",
        turn_seq: 1,
        room_id: null,
      });
      runState().applyFrame(pendingApproval("ap-2", "encounter.start"));
      runState().applyFrame({
        type: "harness_state",
        state: "reaped",
        turn_seq: 1,
        room_id: null,
      });
    });
    expect(runState().gateLedger).toEqual([
      { approvalId: "ap-2", tool: "encounter.start", decision: "reaped" },
    ]);
  });

  it("a steer sent while a gate is open records 'steer-veto' (api 3.6)", async () => {
    const transport = fakeTransport();
    renderAsDm();
    act(() => {
      runState().applyFrame(pendingApproval("ap-3", "tool.x"));
    });
    render(<Chat transport={transport} connId="conn-1" />);
    fireEvent.click(screen.getByTestId("mode-steer"));
    fireEvent.change(screen.getByTestId("composer-input"), {
      target: { value: "the door slams" },
    });
    fireEvent.click(screen.getByTestId("composer-send"));
    // Recorded only after the send resolves (same discipline as approve/reject).
    await vi.waitFor(() => {
      expect(runState().gateLedger).toEqual([
        { approvalId: "ap-3", tool: "tool.x", decision: "steer-veto" },
      ]);
    });
  });

  it("chat at an open gate and steer with no gate record nothing", async () => {
    const transport = fakeTransport();
    renderAsDm();
    act(() => {
      runState().applyFrame(pendingApproval("ap-4", "tool.y"));
    });
    render(<Chat transport={transport} connId="conn-1" />);
    // Chat mode while a gate is open is just chat -- no veto.
    fireEvent.change(screen.getByTestId("composer-input"), {
      target: { value: "hello" },
    });
    fireEvent.click(screen.getByTestId("composer-send"));
    // Steer with no gate open: nothing to veto.
    act(() => {
      runState().applyFrame({
        type: "harness_state",
        state: "gate_resolved",
        turn_seq: 1,
        room_id: null,
      });
    });
    fireEvent.click(screen.getByTestId("mode-steer"));
    fireEvent.change(screen.getByTestId("composer-input"), {
      target: { value: "the door slams" },
    });
    fireEvent.click(screen.getByTestId("composer-send"));
    await act(async () => {});
    expect(runState().gateLedger).toEqual([]);
  });
});