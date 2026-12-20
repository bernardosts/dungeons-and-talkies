// DM controls deck tests (D3): run_turn/cancel/session_start/room.close POST
// through the transport path, dm_tool_call client-side JSON validation blocks
// invalid sends with an inline error, role gating (player sees no deck), and
// the dm_tool_result drawer renders the {tool, result} payload.
import { act, fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import { useRoomStore } from "../src/state/roomStore";
import { useRunStore } from "../src/state/runStore";
import { DmControls } from "../src/components/dmControls";
import type { Transport } from "../src/api/transport";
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

function fakeTransport(): Transport & { sent: ClientFrame[]; emit: (frame: ServerFrame) => void } {
  const sent: ClientFrame[] = [];
  const subs = new Set<(frame: ServerFrame) => void>();
  return {
    sent,
    open: () => {},
    send: (_connId: string, frame: ClientFrame): Promise<void> => {
      sent.push(frame);
      return Promise.resolve();
    },
    onFrame: (cb) => {
      subs.add(cb);
      return () => {
        subs.delete(cb);
      };
    },
    emit: (frame: ServerFrame) => {
      for (const cb of subs) {
        cb(frame);
      }
    },
    close: () => {},
  };
}

function setupDm(isDm = true) {
  act(() => {
    useRoomStore.getState().applyFrame(roomCreated());
  });
  const transport = fakeTransport();
  render(<DmControls transport={transport} connId="conn-1" isDm={isDm} />);
  return transport;
}

beforeEach(() => {
  useRoomStore.getState().reset();
  useRunStore.getState().reset();
});

describe("DmControls", () => {
  it("player role sees no deck", () => {
    setupDm(false);
    expect(screen.queryByTestId("dm-controls")).toBeNull();
  });

  it("Run turn POSTs run_turn with the room id and a local send-feedback chip", () => {
    const transport = setupDm();
    fireEvent.click(screen.getByTestId("run-turn"));
    expect(transport.sent).toEqual([{ type: "run_turn", room_id: "room-1" }]);
    expect(screen.getByTestId("dm-send-chip")).toBeTruthy();
  });

  it("Cancel is disabled unless a run is live; enabled at started", () => {
    const transport = setupDm();
    expect((screen.getByTestId("cancel-run") as HTMLButtonElement).disabled).toBe(true);
    act(() => {
      useRunStore.getState().applyFrame({
        type: "harness_state",
        state: "started",
        turn_seq: 1,
        room_id: null,
      });
    });
    const cancel = screen.getByTestId("cancel-run") as HTMLButtonElement;
    expect(cancel.disabled).toBe(false);
    fireEvent.click(cancel);
    expect(transport.sent).toEqual([{ type: "cancel", room_id: "room-1" }]);
  });

  it("Run turn is disabled while a gate is open (api 3.7)", () => {
    setupDm();
    act(() => {
      useRunStore.getState().applyFrame({
        type: "pending_approval",
        approval_id: "ap-1",
        tool: "encounter.start",
        summary: "Start a goblin encounter?",
        room_id: null,
      });
    });
    expect((screen.getByTestId("run-turn") as HTMLButtonElement).disabled).toBe(true);
  });

  it("Session start is disabled once ACTIVE", () => {
    setupDm();
    act(() => {
      useRoomStore.getState().applyFrame({
        type: "room_status",
        status: "ACTIVE",
        room_id: null,
      });
    });
    expect((screen.getByTestId("session-start") as HTMLButtonElement).disabled).toBe(true);
  });

  it("Close room requires a confirm step before sending room.close", () => {
    const transport = setupDm();
    fireEvent.click(screen.getByTestId("close-room"));
    expect(transport.sent).toEqual([]);
    expect(screen.getByTestId("close-room").textContent).toBe("confirm close?");
    fireEvent.click(screen.getByTestId("close-room"));
    expect(transport.sent).toEqual([{ type: "room.close", room_id: "room-1" }]);
  });

  it("dm_tool_call invalid JSON blocks the send with an inline error", () => {
    const transport = setupDm();
    fireEvent.click(screen.getByTestId("dm-tools-toggle"));
    fireEvent.change(screen.getByTestId("dm-tool-input"), { target: { value: "npc.create" } });
    fireEvent.change(screen.getByTestId("dm-tool-args"), { target: { value: "{not json" } });
    fireEvent.click(screen.getByTestId("dm-tool-send"));
    expect(transport.sent).toEqual([]);
    expect(screen.getByTestId("dm-tool-args-error").textContent).toBe("invalid JSON arguments");
  });

  it("dm_tool_call valid JSON POSTs tool + parsed args", () => {
    const transport = setupDm();
    fireEvent.click(screen.getByTestId("dm-tools-toggle"));
    fireEvent.change(screen.getByTestId("dm-tool-input"), { target: { value: "npc.create" } });
    fireEvent.change(screen.getByTestId("dm-tool-args"), {
      target: { value: '{"name":"Gorm"}' },
    });
    fireEvent.click(screen.getByTestId("dm-tool-send"));
    expect(transport.sent).toEqual([
      { type: "dm_tool_call", tool: "npc.create", args: { name: "Gorm" }, room_id: "room-1" },
    ]);
    expect(screen.queryByTestId("dm-tool-args-error")).toBeNull();
  });

  it("dm_tool_result event renders in the result drawer", () => {
    const transport = setupDm();
    act(() => {
      transport.emit({
        type: "event",
        seq: 2,
        kind: "dm_tool_result",
        payload: { tool: "npc.create", result: { id: "npc-1", name: "Gorm" } },
        room_id: null,
      });
    });
    const body = screen.getByTestId("dm-tool-result-body");
    expect(body.textContent).toContain("Gorm");
    expect(body.textContent).toContain("npc-1");
  });

  // ---- Unit 7b ----

  it("unit 7b: every disabled control carries a title reason + visible caption", () => {
    setupDm();
    // Default state: no run live, tool name empty.
    expect((screen.getByTestId("cancel-run") as HTMLButtonElement).title).toBe(
      "no turn is running",
    );
    // The tool console is behind the "DM tools" toggle (collapsed default).
    fireEvent.click(screen.getByTestId("dm-tools-toggle"));
    expect((screen.getByTestId("dm-tool-send") as HTMLButtonElement).title).toBe(
      "tool name is required",
    );
    const caption = screen.getByTestId("dm-disabled-reason");
    expect(caption.textContent).toBe("no turn is running / tool name is required");
    expect(caption.className).toContain("text-narration-muted");
    // Enabled controls carry no reason.
    expect((screen.getByTestId("run-turn") as HTMLButtonElement).title).toBe("");
  });

  it("unit 7b: run-turn reason derives from the gate state", () => {
    setupDm();
    act(() => {
      useRunStore.getState().applyFrame({
        type: "pending_approval",
        approval_id: "ap-1",
        tool: "encounter.start",
        summary: "Start a goblin encounter?",
        room_id: null,
      });
    });
    expect((screen.getByTestId("run-turn") as HTMLButtonElement).title).toBe(
      "approval gate is open",
    );
    expect(screen.getByTestId("dm-disabled-reason").textContent).toContain(
      "approval gate is open",
    );
  });

  it("unit 7b: session-start reason says the session is already active", () => {
    setupDm();
    act(() => {
      useRoomStore.getState().applyFrame({
        type: "room_status",
        status: "ACTIVE",
        room_id: null,
      });
    });
    expect((screen.getByTestId("session-start") as HTMLButtonElement).title).toBe(
      "session already active",
    );
  });

  it("unit 7b: the close-room confirm step offers a cancel that sends nothing", () => {
    const transport = setupDm();
    fireEvent.click(screen.getByTestId("close-room"));
    expect(screen.getByTestId("close-room").textContent).toBe("confirm close?");
    fireEvent.click(screen.getByTestId("close-room-cancel"));
    expect(screen.getByTestId("close-room").textContent).toBe("Close room");
    expect(screen.queryByTestId("close-room-cancel")).toBeNull();
    expect(transport.sent).toEqual([]);
  });

  it("unit 7b: the DM tools section is collapsed by default and opens on toggle", () => {
    setupDm();
    expect(screen.queryByTestId("dm-tool-form")).toBeNull();
    expect(screen.queryByTestId("dm-tool-result-panel")).toBeNull();
    fireEvent.click(screen.getByTestId("dm-tools-toggle"));
    expect(screen.getByTestId("dm-tool-form")).toBeTruthy();
    expect(screen.getByTestId("dm-tool-result-panel")).toBeTruthy();
    fireEvent.click(screen.getByTestId("dm-tools-toggle"));
    expect(screen.queryByTestId("dm-tool-form")).toBeNull();
  });

  it("unit 7b: the tool result renders as plain muted text, never button-styled", () => {
    const transport = setupDm();
    fireEvent.click(screen.getByTestId("dm-tools-toggle"));
    act(() => {
      transport.emit({
        type: "event",
        seq: 2,
        kind: "dm_tool_result",
        payload: { tool: "npc.create", result: { id: "npc-1" } },
        room_id: null,
      });
    });
    const toggle = screen.getByTestId("dm-tool-result-toggle");
    expect(toggle.className).toContain("text-narration-muted");
    expect(toggle.className).not.toContain("border");
    const body = screen.getByTestId("dm-tool-result-body");
    expect(body.className).toContain("text-narration-muted");
    expect(body.className).not.toContain("border");
  });
});
