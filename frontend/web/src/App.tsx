// Top-level shell: candlelit-stage surface placeholder; units 4-5 replace view routing.
import { useState } from "react";
import { MotionConfig } from "motion/react";

export function App() {
  // Placeholder view switch; units 4-5 replace it with join/room routing (frontend-web.md sec 3.1).
  const [view] = useState<"join" | "room">("join");

  return (
    <MotionConfig reducedMotion="user">
      <main className="flex min-h-screen flex-col items-center justify-center gap-6 bg-stage-bg px-6">
        <h1 className="font-chrome text-2xl text-stage-ink">Dungeons &amp; Talkies</h1>
        <p className="font-narration text-narration max-w-prose text-center text-stage-ink">
          {view === "join"
            ? "The stage is dark. Join a room to raise the curtain."
            : "The room is open. The DM awaits."}
        </p>
        <p className="font-chrome text-sm text-parchment-dim">
          scaffold placeholder -- units 4-5 render narration, roster, and gates
        </p>
      </main>
    </MotionConfig>
  );
}