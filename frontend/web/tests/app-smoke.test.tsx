// App smoke test: renders <App/> and asserts the stage surface text; frontend-web.md sec 10.
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { App } from "../src/App";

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

describe("App smoke", () => {
  it("renders the candlelit stage surface", () => {
    render(<App />);
    expect(screen.getByText("Dungeons & Talkies")).toBeTruthy();
    expect(screen.getByText(/The stage is dark/)).toBeTruthy();
  });
});