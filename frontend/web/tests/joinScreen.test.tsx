// JoinScreen component tests (unit 4c): forms, R6 deep-link pre-fill, verbatim
// status line, rejoin offer + fallback. Fixtures are props only; no wire.
import { fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ComponentProps } from "react";
import { JoinScreen } from "../src/components/joinScreen";

// jsdom lacks matchMedia; not strictly needed here, kept for parity.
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

const NOOP = (): void => {};

function renderJoin(overrides: Partial<ComponentProps<typeof JoinScreen>> = {}) {
  return render(
    <JoinScreen
      session={null}
      statusLine={null}
      onRejoin={NOOP}
      onReconnectManual={NOOP}
      onSubmitCreate={NOOP}
      onSubmitJoin={NOOP}
      rejoinFailed={false}
      {...overrides}
    />,
  );
}

afterEach(() => {
  // Restore the URL after deep-link tests.
  window.history.replaceState({}, "", "/");
  vi.restoreAllMocks();
});

describe("JoinScreen forms", () => {
  it("renders create and join cards with the static [dnd] system", () => {
    renderJoin();
    const create = screen.getByTestId("create-card");
    const join = screen.getByTestId("join-card");
    // Create: display name, room title, world background textarea (R2: no
    // engine_config field); rpg system shown "[dnd]" static default.
    expect(within(create).getByLabelText("display name")).toBeTruthy();
    expect(within(create).getByLabelText("room title")).toBeTruthy();
    expect(within(create).getByLabelText("world background (optional)")).toBeTruthy();
    expect(create.textContent).toContain("[dnd]");
    expect(within(create).queryByLabelText(/engine/i)).toBeNull();
    // Join: display name + invite code.
    expect(within(join).getByLabelText("display name")).toBeTruthy();
    expect(within(join).getByLabelText("invite code")).toBeTruthy();
  });

  it("submits create and join forms with the field values", () => {
    const onSubmitCreate = vi.fn();
    const onSubmitJoin = vi.fn();
    renderJoin({ onSubmitCreate, onSubmitJoin });
    const create = within(screen.getByTestId("create-card"));
    fireEvent.change(create.getByLabelText("display name"), { target: { value: "alice" } });
    fireEvent.change(create.getByLabelText("room title"), { target: { value: "Tavern" } });
    fireEvent.change(create.getByLabelText("world background (optional)"), {
      target: { value: "rain" },
    });
    fireEvent.submit(screen.getByTestId("create-card"));
    expect(onSubmitCreate).toHaveBeenCalledWith({
      name: "alice",
      title: "Tavern",
      world_background: "rain",
    });
    const join = within(screen.getByTestId("join-card"));
    fireEvent.change(join.getByLabelText("display name"), { target: { value: "bob" } });
    fireEvent.change(join.getByLabelText("invite code"), { target: { value: "IC-7" } });
    fireEvent.submit(screen.getByTestId("join-card"));
    expect(onSubmitJoin).toHaveBeenCalledWith({ name: "bob", invite_code: "IC-7" });
  });
});

describe("JoinScreen deep link (R6)", () => {
  it("pre-fills ONLY the invite field from ?invite=", () => {
    window.history.replaceState({}, "", "/?room=room-9&invite=IC-42");
    renderJoin();
    const join = within(screen.getByTestId("join-card"));
    expect((join.getByLabelText("invite code") as HTMLInputElement).value).toBe("IC-42");
    // Pre-fill ONLY: no other field is touched, room id is not stored in UI.
    expect((join.getByLabelText("display name") as HTMLInputElement).value).toBe("");
    const create = within(screen.getByTestId("create-card"));
    expect((create.getByLabelText("room title") as HTMLInputElement).value).toBe("");
  });
});

describe("JoinScreen status line", () => {
  it("renders the wire message verbatim in a role=status region", () => {
    const message = "room is full: room-1";
    renderJoin({ statusLine: message });
    expect(screen.getByRole("status").textContent).toBe(message);
  });
});

describe("JoinScreen rejoin offer", () => {
  const session = { room_id: "room-1", title: "The tavern", is_dm: true };

  it("offers 'Rejoin <title>' INSTEAD of the forms when a session is present", () => {
    renderJoin({ session });
    const button = screen.getByRole("button", { name: "Rejoin The tavern" });
    expect(button.className).toContain("min-h-11");
    expect(button.className).toContain("text-amber-accent");
    // Forms are replaced by the offer.
    expect(screen.queryByTestId("create-card")).toBeNull();
    expect(screen.queryByTestId("join-card")).toBeNull();
    fireEvent.click(button);
  });

  it("'join again instead' takes the rejoinFailed=true path (forms return)", () => {
    const onReconnectManual = vi.fn();
    renderJoin({ session, onReconnectManual });
    fireEvent.click(screen.getByRole("button", { name: "join again instead" }));
    expect(onReconnectManual).toHaveBeenCalled();
  });

  it("shows forms + honest message when rejoinFailed, in signal-red text", () => {
    const message =
      "stored identity could not be restored -- join again (a lost DM token cannot be recovered in v1)";
    renderJoin({ session, rejoinFailed: true, statusLine: message });
    expect(screen.queryByRole("button", { name: /Rejoin/ })).toBeNull();
    expect(screen.getByTestId("create-card")).toBeTruthy();
    expect(screen.getByTestId("join-card")).toBeTruthy();
    const status = screen.getByRole("status");
    expect(status.textContent).toBe(message);
    expect(status.className).toContain("text-signal-red");
  });
});

describe("JoinScreen a11y sanity", () => {
  it("all actionable controls are keyboard-reachable roles >= 44px", () => {
    renderJoin({ session: { room_id: "r", title: "T", is_dm: false } });
    const button = screen.getByRole("button", { name: /Rejoin/ });
    expect(button.className).toContain("min-h-11");
    renderJoin();
    for (const name of ["create room", "join room"]) {
      const el = screen.getByRole("button", { name });
      expect(el.className).toContain("min-h-11");
    }
    for (const el of screen.getAllByRole("textbox")) {
      expect(el.className).toContain("min-h-11");
    }
  });
});
