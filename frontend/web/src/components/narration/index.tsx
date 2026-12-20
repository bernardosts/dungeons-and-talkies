// NarrationStage: the theatrical line log (web:659-666). Reads the runStore
// stage line log (ruling R4) and renders it: narration lines in serif with an
// optional small-caps speaker plate above the line; chat lines in sans,
// name-prefixed with the role label (AMBIGUOUS-4 ruling: role label until a
// name source exists -- "player" / "DM steer"); turn markers as a thin rule
// plus "turn N" (ruling R5, client-side only, never sent). The dual-shape
// fold (api L2) happens in runStore; live and replayed narration render
// identically here. aria-live="polite" region (web:562-563): speaker names
// are part of the announced text because the plate renders inside the line.
// Line-by-line stagger reveal (web:550-552, <= 400 ms/line); every animation
// is off under prefers-reduced-motion (web:557-558): lines appear instantly.
import { motion, useReducedMotion } from "motion/react";
import { useRunStore, type StageLine } from "../../state/runStore";
import { MarkdownLine } from "../markdown";

// Role labels for chat lines (AMBIGUOUS-4 ruling: role label until a name
// source exists; do not invent display names).
const CHAT_ROLE_LABEL: Record<string, string> = {
  player: "player",
  dm_steer: "DM steer",
};

function StageRow({ line, reduceMotion }: { line: StageLine; reduceMotion: boolean }) {
  if (line.kind === "turn") {
    // Thin rule + "turn N" (web:663-665): a client-side visual convention.
    return (
      <li className="flex items-center gap-3 py-2" data-testid="turn-marker">
        <span className="h-px flex-1 bg-parchment-dim" aria-hidden="true" />
        <span className="font-chrome text-xs text-parchment-dim">
          {`turn ${line.turn}`}
        </span>
        <span className="h-px flex-1 bg-parchment-dim" aria-hidden="true" />
      </li>
    );
  }
  if (line.kind === "chat") {
    // Chat line: sans, name-prefixed (web:665-666), visually distinct from
    // narration serif. The role label is the announced prefix.
    return (
      <motion.li
        initial={reduceMotion ? false : { opacity: 0 }}
        animate={reduceMotion ? undefined : { opacity: 1 }}
        transition={{ duration: 0.3 }}
        className="font-chrome text-sm text-stage-ink"
        data-testid="chat-line"
      >
        <span className="text-parchment-dim">{`${CHAT_ROLE_LABEL[line.role] ?? line.role}: `}</span>
        <MarkdownLine text={line.text} />
      </motion.li>
    );
  }
  // Narration line: serif >= 17px (web:541-542); speaker plate small-caps
  // sans above the line when speaker is present (web:542).
  return (
    <motion.li
      initial={reduceMotion ? false : { opacity: 0 }}
      animate={reduceMotion ? undefined : { opacity: 1 }}
      transition={{ duration: 0.3 }}
      className="flex flex-col gap-1 py-1"
      data-testid="narration-line"
    >
      {line.speaker !== undefined ? (
        <span
          className="font-chrome text-xs uppercase tracking-wide text-amber-accent [font-variant-caps:small-caps]"
          data-testid="speaker-plate"
        >
          {line.speaker}
        </span>
      ) : null}
      <span className="font-narration text-narration text-stage-ink">
        <MarkdownLine text={line.text} />
      </span>
    </motion.li>
  );
}

export function NarrationStage() {
  const lines = useRunStore((s) => s.stageLines);
  const reduceMotion = useReducedMotion() === true;
  const empty = lines.length === 0;

  return (
    <section
      aria-live="polite"
      aria-label="narration stage"
      className="flex flex-1 flex-col gap-1 overflow-y-auto border border-parchment-dim p-4"
      data-testid="narration-stage"
    >
      {empty ? (
        // Empty state (unit 7a): a bare bordered box read as a render
        // failure; the label says what the panel is, the placeholder says
        // why it is dark. Header + placeholder render ONLY while empty --
        // a non-empty stage renders exactly as before (no header above it).
        <div
          className="flex flex-1 flex-col items-center justify-center gap-2"
          data-testid="stage-empty"
        >
          <span
            className="font-chrome text-xs uppercase tracking-wider text-narration-muted"
            data-testid="stage-empty-header"
          >
            Scene log
          </span>
          <p
            className="font-narration text-narration-muted"
            data-testid="stage-empty-placeholder"
          >
            The stage is dark -- nothing has been narrated yet.
          </p>
        </div>
      ) : (
        <ul className="flex flex-col gap-1">
          {lines.map((line, index) => (
            <StageRow
              key={`${index}-${line.kind}`}
              line={line}
              reduceMotion={reduceMotion}
            />
          ))}
        </ul>
      )}
    </section>
  );
}