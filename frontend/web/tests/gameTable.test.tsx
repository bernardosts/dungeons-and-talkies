// Unit 4b post-join surface tests: GameTable shell (phase chip, seats, roster
// toggle), InviteCard, RosterPanel, ReconnectBanner, ErrorToast. Fixtures are
// server frames folded through roomStore.applyFrame (components are folds over
// frames, web:784-785).
import { act, render, screen, fireEvent } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useRoomStore } from "../src/state/roomStore";
import { GameTable } from "../src/components/gameTable";
import { RosterPanel } from "../src/components/roster";
import { ReconnectBanner } from "../src/components/reconnectBanner";
import { ErrorToast } from "../src/components/errorToast";
import type { ServerFrame } from "../src/wire/frames";

// jsdom lacks matchMedia; MotionConfig reducedMotion="user" may query it.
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

function roomCreated(inviteCode: string): ServerFrame {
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

beforeEach(() => {
  state().reset();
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
      // Chip color ruling: OPEN parchment-dim, ACTIVE signal-green, CLOSED signal-red.
      const expectedColor =
        phase === "ACTIVE" ? "text-signal-green" : phase === "CLOSED" ? "text-signal-red" : "text-parchment-dim";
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

describe("InviteCard", () => {
  it("shows the code in mono, a copy button and the deep-link text", () => {
    act(() => {
      state().applyFrame(roomCreated("IC-42"));
    });
    render(<GameTable />);
    const code = screen.getByTestId("invite-code");
    expect(code.className).toContain("font-code");
    expect(screen.getByRole("button", { name: "Copy" })).toBeTruthy();
    expect(screen.getByTestId("deep-link").textContent).toBe("?room=room-1&invite=IC-42");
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
      expect(writeText).toHaveBeenCalledWith("IC-42");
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
  it("renders identities, unbound markers and the DM badge", () => {
    act(() => {
      state().applyFrame(roomCreated("IC-42"));
      state().applyFrame(membership("dm-1", "char-9"));
      state().applyFrame(membership("alice", null));
    });
    render(<RosterPanel />);
    const panel = screen.getByRole("complementary", { name: "roster" });
    expect(panel.textContent).toContain("dm-1");
    expect(panel.textContent).toContain("alice");
    expect(panel.textContent).toContain("unbound");
    expect(panel.textContent).toContain("DM");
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
    expect(screen.getByText("unbound")).toBeTruthy();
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