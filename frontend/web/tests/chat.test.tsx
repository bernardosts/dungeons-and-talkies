// Chat composer tests (D2): role-shaped rail (DM chat|steer toggle vs player
// chat-only, web:667-672), local echo on send without a delivered-ack claim
// (L1, api:687-690), steer veto warning while a gate is open (api 3.6), and
// the POST path through the App-owned transport (transport.send signature).
import { act, fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import { useRoomStore } from "../src/state/roomStore";
import { useRunStore } from "../src/state/runStore";
import { Chat } from "../src/components/chat";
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

function pendingApproval(): ServerFrame {
  return {
    type: "pending_approval",
    approval_id: "ap-1",
    tool: "encounter.start",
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

function renderComposer(transport: Transport, isDm: boolean) {
  act(() => {
    useRoomStore.getState().applyFrame(roomCreated());
    if (!isDm) {
      // Player identity: re-auth shape sets is_dm false (web:724).
      useRoomStore.getState().applyFrame({
        type: "auth_ok",
        room_id: "room-1",
        player_id: "p-1",
        is_dm: false,
      });
    }
  });
  return render(<Chat transport={transport} connId="conn-1" />);
}

function stageLines() {
  return useRunStore.getState().stageLines;
}

beforeEach(() => {
  useRoomStore.getState().reset();
  useRunStore.getState().reset();
});

describe("Chat composer", () => {
  it("player: chat-only rail, echoes locally on send, never claims a delivered ack", () => {
    const transport = fakeTransport();
    renderComposer(transport, false);
    expect(screen.queryByTestId("mode-steer")).toBeNull();

    fireEvent.change(screen.getByTestId("composer-input"), {
      target: { value: "light the candle" },
    });
    fireEvent.click(screen.getByTestId("composer-send"));

    // POST went through the transport with a chat frame (api 3.5).
    expect(transport.sent).toEqual([
      { type: "chat", room_id: "room-1", text: "light the candle" },
    ]);
    // Local echo landed in the stage line log (L1).
    expect(stageLines()).toHaveLength(1);
    expect(stageLines()[0]).toMatchObject({ kind: "chat", role: "player" });
    // The chip is a local note; it must not claim delivery.
    const chip = screen.getByTestId("send-chip");
    expect(chip.textContent).toContain("echoed locally");
    // Honest wording: the chip names the absence of an ack, never claims one.
    expect(chip.textContent).toContain("no delivered ack");
    // Input cleared for the next line.
    expect((screen.getByTestId("composer-input") as HTMLInputElement).value).toBe("");
  });

  it("DM: steer mode sends a steer frame with the local 'steer sent' note", () => {
    const transport = fakeTransport();
    renderComposer(transport, true);
    fireEvent.click(screen.getByTestId("mode-steer"));
    fireEvent.change(screen.getByTestId("composer-input"), {
      target: { value: "the door slams" },
    });
    fireEvent.click(screen.getByTestId("composer-send"));

    expect(transport.sent).toEqual([
      { type: "steer", room_id: "room-1", text: "the door slams" },
    ]);
    expect(stageLines()[0]).toMatchObject({ kind: "chat", role: "dm_steer" });
    expect(screen.getByTestId("send-chip").textContent).toContain("steer sent");
  });

  it("DM steer while a gate is open shows the veto warning (api 3.6)", () => {
    const transport = fakeTransport();
    act(() => {
      useRunStore.getState().applyFrame(pendingApproval());
    });
    renderComposer(transport, true);
    fireEvent.click(screen.getByTestId("mode-steer"));
    expect(screen.getByTestId("steer-veto-warning").textContent).toBe(
      "steering now vetoes the pending gate",
    );
    // Chat mode does not carry the warning (it is a steer-mode guard).
    fireEvent.click(screen.getByTestId("mode-chat"));
    expect(screen.queryByTestId("steer-veto-warning")).toBeNull();
  });

  it("send is disabled without text", () => {
    const transport = fakeTransport();
    renderComposer(transport, false);
    expect((screen.getByTestId("composer-send") as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(screen.getByTestId("composer-input"), { target: { value: "hi" } });
    expect((screen.getByTestId("composer-send") as HTMLButtonElement).disabled).toBe(false);
  });

  it("send is disabled without a room id (no ghost sends)", () => {
    // No room_created fold: roomId stays null, so nothing can be sent.
    const transport = fakeTransport();
    render(<Chat transport={transport} connId="conn-1" />);
    fireEvent.change(screen.getByTestId("composer-input"), { target: { value: "hi" } });
    expect((screen.getByTestId("composer-send") as HTMLButtonElement).disabled).toBe(true);
    expect(transport.sent).toHaveLength(0);
  });

  it("unit 7b: the mode caption names what the active mode actually does", () => {
    const transport = fakeTransport();
    renderComposer(transport, true);
    // Chat mode (default).
    expect(screen.getByTestId("mode-caption").textContent).toContain("chat:");
    fireEvent.click(screen.getByTestId("mode-steer"));
    expect(screen.getByTestId("mode-caption").textContent).toContain("steer:");
    // The steer-veto warning is untouched by the caption (api 3.6).
    act(() => {
      useRunStore.getState().applyFrame(pendingApproval());
    });
    expect(screen.getByTestId("steer-veto-warning")).toBeTruthy();
  });
});