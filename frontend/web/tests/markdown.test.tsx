// Unit 6: markdown rendering on every stage line (narration + player chat +
// DM steer). Staking out react-markdown element mapping (bold/list/code/
// link), raw-HTML sanitization (escaped text, never a live element), and
// plain-text parity (no regression for lines with no markdown).
import { act, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import { useRoomStore } from "../src/state/roomStore";
import { foldStageLine, useRunStore, type StageLine } from "../src/state/runStore";
import { NarrationStage } from "../src/components/narration";
import type { ServerFrame } from "../src/wire/frames";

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

function chatEvent(seq: number, role: string, text: string): ServerFrame {
  return { type: "event", seq, kind: "chat_appended", room_id: null, payload: { role, text } };
}

function pushLine(line: StageLine) {
  act(() => {
    useRunStore.setState((s) => ({ stageLines: foldStageLine(s.stageLines, line) }));
  });
}

beforeEach(() => {
  useRoomStore.getState().reset();
  useRunStore.getState().reset();
});

describe("stage markdown rendering", () => {
  it("renders **bold** as <strong> in a narration line", () => {
    pushLine({ kind: "narration", text: "the **candle** gutters" });
    render(<NarrationStage />);
    const line = screen.getByTestId("narration-line");
    const strong = line.querySelector("strong");
    expect(strong?.textContent).toBe("candle");
  });

  it("renders a - list as <ul><li> in a narration line", () => {
    pushLine({ kind: "narration", text: "- torch\n- sword" });
    render(<NarrationStage />);
    const line = screen.getByTestId("narration-line");
    const items = line.querySelectorAll("ul > li");
    expect(items).toHaveLength(2);
    expect(items[0]?.textContent).toBe("torch");
    expect(items[1]?.textContent).toBe("sword");
  });

  it("renders `code` as <code> in a narration line", () => {
    pushLine({ kind: "narration", text: "cast `light` now" });
    render(<NarrationStage />);
    const code = screen.getByTestId("narration-line").querySelector("code");
    expect(code?.textContent).toBe("light");
  });

  it("renders [link](http://x) as <a href> in a narration line", () => {
    pushLine({ kind: "narration", text: "see [here](http://x) for lore" });
    render(<NarrationStage />);
    const a = screen.getByTestId("narration-line").querySelector("a");
    expect(a?.getAttribute("href")).toBe("http://x");
    expect(a?.textContent).toBe("here");
  });

  it("renders markdown on player chat and DM steer lines too", () => {
    act(() => {
      useRunStore.getState().applyFrame(chatEvent(1, "player", "use **torch**"));
      useRunStore.getState().applyFrame(chatEvent(2, "dm_steer", "roll `d20`"));
    });
    render(<NarrationStage />);
    const chatLines = screen.getAllByTestId("chat-line");
    expect(chatLines[0]?.querySelector("strong")?.textContent).toBe("torch");
    expect(chatLines[1]?.querySelector("code")?.textContent).toBe("d20");
  });

  it("escapes raw HTML: no script/img element, literal text survives", () => {
    pushLine({ kind: "narration", text: "<script>alert(1)</script>" });
    pushLine({ kind: "narration", text: "<img src=x onerror=alert(1)>" });
    render(<NarrationStage />);
    const stage = screen.getByTestId("narration-stage");
    expect(stage.querySelector("script")).toBeNull();
    expect(stage.querySelector("img")).toBeNull();
    const lines = screen.getAllByTestId("narration-line");
    expect(lines[0]?.textContent).toContain("<script>alert(1)</script>");
    expect(lines[1]?.textContent).toContain("<img src=x onerror=alert(1)>");
  });

  it("renders plain text lines identically (no regression)", () => {
    pushLine({ kind: "narration", text: "You enter the tavern." });
    render(<NarrationStage />);
    const line = screen.getByTestId("narration-line");
    expect(line.textContent).toBe("You enter the tavern.");
    expect(line.querySelector("strong,em,code,a,ul,ol,blockquote,script,img")).toBeNull();
  });
});