// Chat composer tests (D2): role-shaped rail (DM chat|steer toggle vs player
// chat-only, web:667-672), U8 real-chat ack (no local echo, no chip: the
// server chat_appended fan-out IS the delivered ack), steer veto warning
// while a gate is open (api 3.6), and the POST path through the App-owned
// transport (transport.send signature).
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
  it("player: chat-only rail; send posts the frame with NO local echo and NO chip (U8)", () => {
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
    // U8: no local echo -- the line renders only when the server fans it
    // back as a seq-bearing chat_appended event.
    expect(stageLines()).toHaveLength(0);
    // No chip at all: chat has a real delivered ack now (the server frame).
    expect(screen.queryByTestId("send-chip")).toBeNull();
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
    // U8: steer stays frame-free -- no local echo either.
    expect(stageLines()).toHaveLength(0);
    expect(screen.getByTestId("send-chip").textContent).toContain("steer sent");
  });

  it("U8: a live chat_appended event renders exactly ONE stage line (sender ack, seq-dedupe)", () => {
    const transport = fakeTransport();
    renderComposer(transport, false);
    fireEvent.change(screen.getByTestId("composer-input"), {
      target: { value: "light the candle" },
    });
    fireEvent.click(screen.getByTestId("composer-send"));
    // No local line before the server frame.
    expect(stageLines()).toHaveLength(0);
    // The server fan-out (seq-bearing, add_chat payload shape) folds into ONE line.
    const ack: ServerFrame = {
      type: "event",
      seq: 7,
      kind: "chat_appended",
      room_id: null,
      payload: { turn_request: { role: "player", text: "light the candle" } },
    };
    act(() => {
      useRunStore.getState().applyFrame(ack);
    });
    expect(stageLines()).toHaveLength(1);
    expect(stageLines()[0]).toMatchObject({
      kind: "chat",
      role: "player",
      text: "light the candle",
      seq: 7,
    });
    // A replay of the SAME seq (resume/reconnect) adds no second line.
    act(() => {
      useRunStore.getState().applyFrame(ack);
    });
    expect(stageLines()).toHaveLength(1);
    // A DISTINCT seq is a different line (no content-dedupe).
    act(() => {
      useRunStore.getState().applyFrame({ ...ack, seq: 8 });
    });
    expect(stageLines()).toHaveLength(2);
  });

  it("U8 fix: steer-then-chat leaves NO stale steer chip; the chat line renders from the server frame", () => {
    const transport = fakeTransport();
    renderComposer(transport, true);
    // Steer send: the local note appears (steer stays frame-free).
    fireEvent.click(screen.getByTestId("mode-steer"));
    fireEvent.change(screen.getByTestId("composer-input"), {
      target: { value: "the door slams" },
    });
    fireEvent.click(screen.getByTestId("composer-send"));
    expect(screen.getByTestId("send-chip").textContent).toContain("steer sent");
    // Toggle to chat: the stale steer note is cleared at the toggle itself.
    fireEvent.click(screen.getByTestId("mode-chat"));
    expect(screen.queryByTestId("send-chip")).toBeNull();
    // Chat send: NO chip (the server fan-out IS the delivered ack).
    fireEvent.change(screen.getByTestId("composer-input"), {
      target: { value: "light the candle" },
    });
    fireEvent.click(screen.getByTestId("composer-send"));
    expect(screen.queryByTestId("send-chip")).toBeNull();
    expect(transport.sent).toEqual([
      { type: "steer", room_id: "room-1", text: "the door slams" },
      { type: "chat", room_id: "room-1", text: "light the candle" },
    ]);
    // The chat line renders exactly once when the server fan-out arrives.
    const ack: ServerFrame = {
      type: "event",
      seq: 7,
      kind: "chat_appended",
      room_id: null,
      payload: { turn_request: { role: "player", text: "light the candle" } },
    };
    act(() => {
      useRunStore.getState().applyFrame(ack);
    });
    expect(stageLines()).toHaveLength(1);
    expect(stageLines()[0]).toMatchObject({
      kind: "chat",
      role: "player",
      text: "light the candle",
      seq: 7,
    });
    expect(screen.queryByTestId("send-chip")).toBeNull();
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