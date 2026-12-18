// seq anchor state machine (last-seen rules); frontend-api.md sec 5 (api:609-624).
// Only "event" frames carry a durable seq; the anchor is the highest seq ever
// received on any event (live or replayed). Resume is exclusive: it replays
// events with seq > anchor. history/narration/room_status/harness_state/
// pending_approval/error never move the anchor.
import type { ServerFrame } from "./frames";

export interface SeqAnchor {
  record(frame: ServerFrame): void;
  current(): number | null;
}

export function createSeqAnchor(): SeqAnchor {
  let highest: number | null = null;
  return {
    record(frame: ServerFrame): void {
      // Non-event frames have no seq and never anchor (api:609-613).
      if (frame.type !== "event") {
        return;
      }
      const seq = frame.seq;
      if (typeof seq !== "number" || !Number.isInteger(seq)) {
        return;
      }
      // Last-seen = highest seq seen; out-of-order lower seqs are ignored.
      if (highest === null || seq > highest) {
        highest = seq;
      }
    },
    current(): number | null {
      return highest;
    },
  };
}