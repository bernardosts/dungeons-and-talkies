// Narration stage tests (D2): the api L2 dual-shape fold (live narration
// frames vs replayed event narration render identically, deduped by seq),
// the chat_appended dual key shape (payload vs payload.turn_request) with
// missing-text skip (ruling R2), turn marker insertion (ruling R5), and the
// stage rendering (speaker plates, role labels, aria-live).
import { act, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import { useRoomStore } from "../src/state/roomStore";
import {
  foldStageLine,
  parseChatPayload,
  useRunStore,
  type StageLine,
} from "../src/state/runStore";
import { NarrationStage } from "../src/components/narration";
import type { ServerFrame } from "../src/wire/frames";

// jsdom lacks matchMedia; MotionConfig/useReducedMotion may query it.
if (!window.matchMedia) {
  window.matchMedia = ((query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addListener: () => {},
    removeListener: () => {},
    addEventListener: () => {},
    removeEventListener: () => {},
    dispatchEvent: () => false,
  })) as unknown as typeof window.matchMedia;
}

function liveNarration(text: string, speaker?: string): ServerFrame {
  return {
    type: "narration",
    text,
    ...(speaker !== undefined ? { speaker } : {}),
    room_id: null,
  };
}

function replayedNarration(seq: number, text: string, speaker?: string): ServerFrame {
  return {
    type: "event",
    seq,
    kind: "narration",
    room_id: null,
    payload: { text, ...(speaker !== undefined ? { speaker } : {}) },
  };
}

function chatEvent(seq: number, payload: unknown): ServerFrame {
  return { type: "event", seq, kind: "chat_appended", room_id: null, payload };
}

function started(turnSeq: number): ServerFrame {
  return { type: "harness_state", state: "started", turn_seq: turnSeq, room_id: null };
}

function runState() {
  return useRunStore.getState();
}

beforeEach(() => {
  useRoomStore.getState().reset();
  useRunStore.getState().reset();
});

describe("stage line fold (runStore)", () => {
  it("folds live and replayed narration into identical lines (api L2 dual shape)", () => {
    act(() => {
      runState().applyFrame(liveNarration("You enter the tavern.", "Goblin"));
      runState().applyFrame(replayedNarration(7, "You enter the tavern.", "Goblin"));
    });
    const lines = runState().stageLines;
    expect(lines).toHaveLength(2);
    // Same words, same speaker: the dual shapes render identically.
    const [first, second] = lines;
    expect(first?.kind).toBe("narration");
    expect(second?.kind).toBe("narration");
    if (first?.kind === "narration" && second?.kind === "narration") {
      expect(first.text).toBe("You enter the tavern.");
      expect(first.speaker).toBe("Goblin");
      expect(second.text).toBe(first.text);
      expect(second.speaker).toBe(first.speaker);
      // Only the replayed half carries a seq.
      expect(first.seq).toBeUndefined();
      expect(second.seq).toBe(7);
    }
  });

  it("dedupes replay-vs-live by seq anchor where both carry a seq", () => {
    const line: StageLine = { kind: "narration", text: "x", seq: 5 };
    const once = foldStageLine([], line);
    expect(foldStageLine(once, line)).toEqual(once);
    // Live narration has no seq: it is always appended (nothing to dedupe by).
    const live: StageLine = { kind: "narration", text: "x" };
    expect(foldStageLine(once, live)).toHaveLength(2);
  });

  it("skips a replayed narration event whose seq already landed", () => {
    act(() => {
      runState().applyFrame(replayedNarration(5, "echo", "DM"));
      runState().applyFrame(replayedNarration(5, "echo", "DM"));
    });
    expect(runState().stageLines).toHaveLength(1);
  });

  it("reads chat role/text from payload OR payload.turn_request (ruling R2)", () => {
    expect(parseChatPayload(3, { role: "player", text: "hi" })).toMatchObject({
      kind: "chat",
      role: "player",
      text: "hi",
      seq: 3,
    });
    expect(
      parseChatPayload(4, { turn_request: { role: "dm_steer", text: "veto it" } }),
    ).toMatchObject({ kind: "chat", role: "dm_steer", text: "veto it", seq: 4 });
  });

  it("skips chat lines with missing text or unknown role; folds both roles", () => {
    expect(parseChatPayload(1, { role: "player" })).toBeNull();
    expect(parseChatPayload(2, { role: "player", text: "ok" })).not.toBeNull();
    expect(parseChatPayload(3, { role: "system", text: "x" })).toBeNull();
    expect(parseChatPayload(4, {})).toBeNull();
    act(() => {
      runState().applyFrame(chatEvent(10, { role: "player", text: "hello" }));
      runState().applyFrame(chatEvent(11, { turn_request: { role: "dm_steer", text: "steer" } }));
      runState().applyFrame(chatEvent(12, { role: "player" }));
    });
    const chatLines = runState().stageLines.filter((l) => l.kind === "chat");
    expect(chatLines).toHaveLength(2);
    expect(chatLines[0]).toMatchObject({ role: "player", text: "hello" });
    expect(chatLines[1]).toMatchObject({ role: "dm_steer", text: "steer" });
  });

  it("inserts a client-side turn marker on harness_state started (ruling R5)", () => {
    act(() => {
      runState().applyFrame(started(3));
    });
    const lines = runState().stageLines;
    expect(lines).toHaveLength(1);
    expect(lines[0]).toEqual({ kind: "turn", turn: 3 });
    // A repeated started for the same turn never doubles the marker.
    act(() => {
      runState().applyFrame(started(3));
    });
    expect(runState().stageLines).toHaveLength(1);
    // A new run inserts a new marker after the previous lines.
    act(() => {
      runState().applyFrame(liveNarration("the tavern stirs"));
      runState().applyFrame(started(4));
    });
    const after = runState().stageLines;
    expect(after.map((l) => l.kind)).toEqual(["turn", "narration", "turn"]);
    expect(after[2]).toEqual({ kind: "turn", turn: 4 });
  });
});

describe("NarrationStage rendering", () => {
  it("empty stage: renders the header label + centered placeholder inside the stage", () => {
    render(<NarrationStage />);
    const stage = screen.getByTestId("narration-stage");
    // The empty state lives INSIDE the stage area (not beside it).
    expect(stage.querySelector('[data-testid="stage-empty"]')).not.toBeNull();
    const header = screen.getByTestId("stage-empty-header");
    expect(header.textContent).toBe("Scene log");
    expect(header.className).toContain("font-chrome");
    expect(header.className).toContain("uppercase");
    expect(header.className).toContain("tracking-wider");
    expect(header.className).toContain("text-narration-muted");
    const placeholder = screen.getByTestId("stage-empty-placeholder");
    expect(placeholder.textContent).toBe(
      "The stage is dark -- nothing has been narrated yet.",
    );
    expect(placeholder.className).toContain("font-narration");
    expect(placeholder.className).toContain("text-narration-muted");
  });

  it("placeholder + header disappear once a line exists (stage renders as before)", () => {
    act(() => {
      runState().applyFrame(liveNarration("You enter the tavern."));
    });
    render(<NarrationStage />);
    expect(screen.queryByTestId("stage-empty")).toBeNull();
    expect(screen.queryByTestId("stage-empty-header")).toBeNull();
    expect(screen.queryByText("Scene log")).toBeNull();
    const lines = screen.getAllByTestId("narration-line");
    expect(lines).toHaveLength(1);
    expect(lines[0]?.textContent).toContain("You enter the tavern.");
  });

  it("renders live and replayed narration identically, with speaker plate", () => {
    act(() => {
      runState().applyFrame(liveNarration("You enter the tavern.", "Innkeep"));
      runState().applyFrame(replayedNarration(9, "A candle gutters.", "Innkeep"));
    });
    render(<NarrationStage />);
    const stage = screen.getByTestId("narration-stage");
    expect(stage.getAttribute("aria-live")).toBe("polite");
    const lines = screen.getAllByTestId("narration-line");
    expect(lines).toHaveLength(2);
    expect(lines[0]?.textContent).toContain("You enter the tavern.");
    expect(lines[1]?.textContent).toContain("A candle gutters.");
    // Speaker name is part of the announced line text (plate inside the li).
    expect(lines[0]?.textContent).toContain("Innkeep");
    // Speaker plate (small-caps name) renders above the line.
    const plates = screen.getAllByTestId("speaker-plate");
    expect(plates).toHaveLength(2);
    expect(plates[0]?.textContent).toBe("Innkeep");
  });

  it("renders chat lines sans with role labels and turn markers as rules", () => {
    act(() => {
      runState().applyFrame(started(2));
      runState().applyFrame(chatEvent(6, { role: "player", text: "light the candle" }));
      runState().applyFrame(
        chatEvent(7, { turn_request: { role: "dm_steer", text: "the door slams" } }),
      );
    });
    render(<NarrationStage />);
    expect(screen.getByTestId("turn-marker").textContent).toContain("turn 2");
    const chatLines = screen.getAllByTestId("chat-line");
    expect(chatLines).toHaveLength(2);
    expect(chatLines[0]?.textContent).toContain("player: light the candle");
    expect(chatLines[1]?.textContent).toContain("DM steer: the door slams");
  });
});