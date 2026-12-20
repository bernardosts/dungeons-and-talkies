// Unit 4b post-join surface tests: GameTable shell (phase chip, seats, roster
// toggle), InviteCard, RosterPanel, ReconnectBanner, ErrorToast. Fixtures are
// server frames folded through roomStore.applyFrame (components are folds over
// frames, web:784-785).
import { act, render, screen, fireEvent } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useRoomStore } from "../src/state/roomStore";
import { useRunStore } from "../src/state/runStore";
import { GameTable } from "../src/components/gameTable";
import { RosterPanel } from "../src/components/roster";
import { ReconnectBanner } from "../src/components/reconnectBanner";
import { ErrorToast } from "../src/components/errorToast";
import type { Transport } from "../src/api/transport";
import type { ServerFrame } from "../src/wire/frames";

// jsdom 31 ships a native matchMedia that reports matches=true at its
// default 1024px viewport; force matches=false so GameTable's collapsed
// path (DM bottom sheet, roster drawer) is exercised deterministically, and
// so MotionConfig reducedMotion="user" sees no preference. The desktop
// describe block below pins matches=true for the >= 1024px path.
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

function roomCreated(inviteCode: string, ownerDisplayName?: string): ServerFrame {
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
      invite_code: inviteCode,
      owner_token: "ot",
      // Real wire payloads carry the owner block (host_bridge create path);
      // owner.display_name is the creator's roster identity. Omitted here
      // unless a test needs the local identity (defensive fold covers both).
      ...(ownerDisplayName !== undefined
        ? { owner: { player_id: "owner-1", display_name: ownerDisplayName } }
        : {}),
    },
  };
}

function roomStatus(status: "OPEN" | "ACTIVE" | "CLOSED"): ServerFrame {
  return { type: "room_status", status, room_id: null };
}

function membership(identity: string, characterId: string | null): ServerFrame {
  return {
    type: "event",
    seq: 2,
    kind: "membership_changed",
    room_id: null,
    payload: { identity, character_id: characterId },
  };
}

function state() {
  return useRoomStore.getState();
}

function fakeTransport(): Transport {
  return {
    open: () => {},
    send: () => Promise.resolve(),
    onFrame: () => () => {},
    close: () => {},
  };
}

beforeEach(() => {
  state().reset();
  useRunStore.getState().reset();
  vi.restoreAllMocks();
});

describe("GameTable shell", () => {
  it.each(["OPEN", "ACTIVE", "CLOSED"] as const)(
    "renders title, phase chip (%s) and seats for %s",
    (phase) => {
      act(() => {
        state().applyFrame(roomCreated("IC-42"));
        state().applyFrame(roomStatus(phase));
      });
      render(<GameTable />);
      expect(screen.getByText("The tavern")).toBeTruthy();
      const chip = screen.getByTestId("phase-chip");
      expect(chip.textContent).toBe(phase);
      expect(screen.getByTestId("seats").textContent).toBe("seats 0/5");
      // Chip color ruling: OPEN parchment-dim, ACTIVE signal-green; R1
      // (web:651-652): CLOSED turns NEUTRAL-GRAY (not red).
      const expectedColor =
        phase === "ACTIVE" ? "text-signal-green" : "text-parchment-dim";
      expect(chip.className).toContain(expectedColor);
    },
  );

  it("seats count reflects roster size over the 5-player cap", () => {
    act(() => {
      state().applyFrame(roomCreated("IC-42"));
      state().applyFrame(membership("alice", "char-1"));
      state().applyFrame(membership("bob", null));
    });
    render(<GameTable />);
    expect(screen.getByTestId("seats").textContent).toBe("seats 2/5");
  });

  it("roster toggle shows and hides the panel", () => {
    act(() => {
      state().applyFrame(roomCreated("IC-42"));
    });
    render(<GameTable />);
    expect(screen.queryByRole("complementary")).toBeNull();
    const toggle = screen.getByRole("button", { name: "Roster" });
    fireEvent.click(toggle);
    expect(screen.getByRole("complementary", { name: "roster" })).toBeTruthy();
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    fireEvent.click(toggle);
    expect(screen.queryByRole("complementary")).toBeNull();
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
  });

  it("shows the invite card only for the DM with an invite code", () => {
    act(() => {
      state().applyFrame(roomCreated("IC-42"));
    });
    const { unmount } = render(<GameTable />);
    expect(screen.getByTestId("invite-code").textContent).toBe("IC-42");
    unmount();
    act(() => {
      state().applyFrame({ type: "auth_ok", room_id: "room-1", player_id: "p-2", is_dm: false });
    });
    render(<GameTable />);
    expect(screen.queryByTestId("invite-code")).toBeNull();
  });
});

describe("GameTable composition (D4 zones, web:649-684)", () => {
  it("renders ribbon, stage and composer zones", () => {
    act(() => {
      state().applyFrame(roomCreated("IC-42"));
    });
    render(<GameTable transport={fakeTransport()} connId="conn-1" />);
    expect(screen.getByTestId("ribbon-state").textContent).toBe("turn: idle");
    expect(screen.getByTestId("narration-stage")).toBeTruthy();
    expect(screen.getByTestId("composer-input")).toBeTruthy();
  });

  it("CLOSED room renders the read-only note and disables composer + DM deck (R1)", () => {
    act(() => {
      state().applyFrame(roomCreated("IC-42"));
      state().applyFrame(roomStatus("CLOSED"));
    });
    render(<GameTable transport={fakeTransport()} connId="conn-1" />);
    expect(screen.getByTestId("closed-note").textContent).toBe(
      "closed room: read-only replay",
    );
    expect((screen.getByTestId("composer-input") as HTMLInputElement).disabled).toBe(true);
    // The deck sits behind the labeled DM toggle (collapsed path, jsdom).
    fireEvent.click(screen.getByTestId("dm-toggle"));
    expect((screen.getByTestId("run-turn") as HTMLButtonElement).disabled).toBe(true);
    // Unit 7b: the tool console sits behind the "DM tools" toggle.
    fireEvent.click(screen.getByTestId("dm-tools-toggle"));
    expect((screen.getByTestId("dm-tool-send") as HTMLButtonElement).disabled).toBe(true);
  });

  it("DM sees the deck behind the toggle; the player never does", () => {
    act(() => {
      state().applyFrame(roomCreated("IC-42"));
    });
    const { unmount } = render(<GameTable transport={fakeTransport()} connId="conn-1" />);
    expect(screen.queryByTestId("dm-controls")).toBeNull();
    fireEvent.click(screen.getByTestId("dm-toggle"));
    expect(screen.getByTestId("dm-controls")).toBeTruthy();
    unmount();
    act(() => {
      state().applyFrame({ type: "auth_ok", room_id: "room-1", player_id: "p-2", is_dm: false });
    });
    render(<GameTable transport={fakeTransport()} connId="conn-1" />);
    expect(screen.queryByTestId("dm-toggle")).toBeNull();
    expect(screen.queryByTestId("dm-controls")).toBeNull();
  });

  it("player sees the read-only gate notice; the DM sees the card instead", () => {
    act(() => {
      state().applyFrame(roomCreated("IC-42"));
      state().applyFrame({
        type: "auth_ok",
        room_id: "room-1",
        player_id: "p-2",
        is_dm: false,
      });
      useRunStore.getState().applyFrame({
        type: "pending_approval",
        approval_id: "ap-1",
        tool: "encounter.start",
        summary: "Start a goblin encounter?",
        room_id: null,
      });
    });
    const { unmount } = render(<GameTable />);
    expect(screen.getByTestId("approval-notice").textContent).toContain(
      "the DM is deciding: encounter.start",
    );
    unmount();
    act(() => {
      state().applyFrame(roomCreated("IC-42"));
    });
    render(<GameTable transport={fakeTransport()} connId="conn-1" />);
    expect(screen.queryByTestId("approval-notice")).toBeNull();
    expect(screen.getByTestId("gate-tool").textContent).toBe("encounter.start");
  });
});

describe("GameTable desktop path (web:860-861: persistent panels >= 1024px)", () => {
  afterEach(() => {
    // Restore the collapsed-path stub for the rest of the suite.
    window.matchMedia = matchMediaStub(false);
  });

  it("DM room: roster is persistent in the right rail WITHOUT the header toggle", () => {
    window.matchMedia = matchMediaStub(true);
    act(() => {
      state().applyFrame(roomCreated("IC-42"));
      state().applyFrame(membership("dm-1", "char-9"));
    });
    render(<GameTable transport={fakeTransport()} connId="conn-1" />);
    // No header toggles at >= 1024px: panels are persistent.
    expect(screen.queryByRole("button", { name: "Roster" })).toBeNull();
    expect(screen.queryByTestId("dm-toggle")).toBeNull();
    // Roster visible without any toggle (right rail).
    const roster = screen.getByRole("complementary", { name: "roster" });
    expect(roster.textContent).toContain("dm-1");
    // The DM deck is persistent on desktop too.
    expect(screen.getByTestId("dm-controls")).toBeTruthy();
  });

  it("R7: the ribbon gate-pending chip reopens the dismissed approval card", () => {
    window.matchMedia = matchMediaStub(true);
    act(() => {
      state().applyFrame(roomCreated("IC-42"));
      useRunStore.getState().applyFrame({
        type: "pending_approval",
        approval_id: "ap-1",
        tool: "encounter.start",
        summary: "Start a goblin encounter?",
        room_id: null,
      });
    });
    render(<GameTable transport={fakeTransport()} connId="conn-1" />);
    expect(screen.getByRole("dialog")).toBeTruthy();
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
    // The gate stays parked: the ribbon chip is a button (reopen affordance).
    const chip = screen.getByTestId("ribbon-state");
    expect(chip.tagName).toBe("BUTTON");
    fireEvent.click(chip);
    expect(screen.getByRole("dialog")).toBeTruthy();
  });
});

describe("InviteCard", () => {
  it("shows the code in mono, a copy button and the deep-link text", () => {
    act(() => {
      state().applyFrame(roomCreated("IC-42"));
    });
    render(<GameTable />);
    const code = screen.getByTestId("invite-code");
    expect(code.className).toContain("font-code");
    expect(screen.getByRole("button", { name: "Copy" })).toBeTruthy();
    // Unit 7b: the deep link is the FULL absolute URL, not a bare fragment.
    expect(screen.getByTestId("deep-link").textContent).toBe(
      `${window.location.origin}${window.location.pathname}?room=room-1&invite=IC-42`,
    );
    expect(screen.getByTestId("deep-link").className).toContain("truncate");
  });

  it("copy uses the clipboard API when available", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText },
      configurable: true,
    });
    act(() => {
      state().applyFrame(roomCreated("IC-42"));
    });
    render(<GameTable />);
    fireEvent.click(screen.getByRole("button", { name: "Copy" }));
    await vi.waitFor(() => {
      // Unit 7b: Copy carries the FULL URL, not the bare code.
      expect(writeText).toHaveBeenCalledWith(
        `${window.location.origin}${window.location.pathname}?room=room-1&invite=IC-42`,
      );
    });
  });

  it("copy falls back to execCommand on a hidden textarea when clipboard is absent", async () => {
    Object.defineProperty(navigator, "clipboard", {
      value: undefined,
      configurable: true,
    });
    const execCommand = vi.fn().mockReturnValue(true);
    document.execCommand = execCommand;
    act(() => {
      state().applyFrame(roomCreated("IC-42"));
    });
    render(<GameTable />);
    fireEvent.click(screen.getByRole("button", { name: "Copy" }));
    await vi.waitFor(() => {
      expect(execCommand).toHaveBeenCalledWith("copy");
    });
  });
});

describe("RosterPanel", () => {
  it("renders identities, 'no character' markers and the DM badge", () => {
    act(() => {
      state().applyFrame(roomCreated("IC-42"));
      state().applyFrame(membership("dm-1", "char-9"));
      state().applyFrame(membership("alice", null));
    });
    render(<RosterPanel />);
    const panel = screen.getByRole("complementary", { name: "roster" });
    expect(panel.textContent).toContain("dm-1");
    expect(panel.textContent).toContain("alice");
    // Unit 7a: plain wording -- "unbound" read as a connection error.
    expect(panel.textContent).toContain("no character");
    expect(panel.textContent).not.toContain("unbound");
    expect(panel.textContent).toContain("DM");
  });

  it("marks ONLY the local player's row with a 'You' badge", () => {
    act(() => {
      // room_created owner.display_name folds into roomStore.localIdentity.
      state().applyFrame(roomCreated("IC-42", "ada"));
      state().applyFrame(membership("ada", null));
      state().applyFrame(membership("bob", "char-1"));
    });
    render(<RosterPanel />);
    expect(screen.getAllByTestId("you-badge")).toHaveLength(1);
    const adaRow = screen.getByText("ada").closest("li");
    const bobRow = screen.getByText("bob").closest("li");
    expect(adaRow?.textContent).toContain("You");
    expect(bobRow?.textContent).not.toContain("You");
  });

  it("no local identity -> no row is marked 'You'", () => {
    act(() => {
      // No room_created owner block: localIdentity stays null.
      state().applyFrame(membership("alice", "char-1"));
    });
    render(<RosterPanel />);
    expect(screen.queryByTestId("you-badge")).toBeNull();
  });

  it("bound rows render the character name; unbound rows render 'no character'", () => {
    act(() => {
      state().applyFrame(membership("alice", "char-1"));
      state().applyFrame(membership("bob", null));
    });
    render(<RosterPanel />);
    const panel = screen.getByRole("complementary", { name: "roster" });
    expect(panel.textContent).toContain("char-1");
    expect(panel.textContent).toContain("no character");
    expect(panel.textContent).not.toContain("unbound");
  });

  it("new-member slide-in does not crash and shows the newcomer", () => {
    act(() => {
      state().applyFrame(membership("alice", "char-1"));
    });
    render(<RosterPanel />);
    expect(screen.getByText("alice")).toBeTruthy();
    act(() => {
      state().applyFrame(membership("bob", null));
    });
    expect(screen.getByText("bob")).toBeTruthy();
    expect(screen.getByText("no character")).toBeTruthy();
  });
});

describe("ReconnectBanner", () => {
  it("renders nothing when attempt is null", () => {
    const { container } = render(<ReconnectBanner attempt={null} />);
    expect(container.innerHTML).toBe("");
  });

  it("shows the attempt count while reconnecting", () => {
    render(<ReconnectBanner attempt={2} />);
    expect(screen.getByRole("status").textContent).toContain("reconnecting... attempt 2/3");
  });

  it("offers manual reconnect once all attempts failed", () => {
    const onManual = vi.fn();
    render(<ReconnectBanner attempt={3} maxAttempts={3} onManual={onManual} />);
    expect(screen.getByRole("status").textContent).toContain("automatic reconnect failed");
    fireEvent.click(screen.getByRole("button", { name: "Reconnect now" }));
    expect(onManual).toHaveBeenCalledTimes(1);
  });
});

describe("ErrorToast", () => {
  it("renders messages verbatim in an alert region and dismisses by id", () => {
    const onDismiss = vi.fn();
    const toasts = [
      { id: "t-1", message: "room is full: room-1" },
      { id: "t-2", message: "name already taken: bob" },
    ];
    render(<ErrorToast toasts={toasts} onDismiss={onDismiss} />);
    expect(screen.getByRole("alert").textContent).toContain("room is full: room-1");
    expect(screen.getByRole("alert").textContent).toContain("name already taken: bob");
    fireEvent.click(screen.getByRole("button", { name: /dismiss: name already taken/ }));
    expect(onDismiss).toHaveBeenCalledWith("t-2");
  });

  it("renders nothing for an empty stack", () => {
    const { container } = render(<ErrorToast toasts={[]} onDismiss={() => {}} />);
    expect(container.innerHTML).toBe("");
  });
});