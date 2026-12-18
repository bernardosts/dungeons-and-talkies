// seq anchor tests: last-seen highest-seq rules; frontend-api.md sec 5 (api:609-624).
import { describe, expect, it } from "vitest";
import { createSeqAnchor } from "../src/wire/seq";
import { parseServerFrame } from "../src/wire/frames";
import type { ServerFrame } from "../src/wire/frames";

function event(seq: number): ServerFrame {
  return { type: "event", seq, kind: "turn_complete", payload: {}, room_id: null };
}

describe("seq anchor", () => {
  it("anchors on the highest event seq (last-wins highest)", () => {
    const anchor = createSeqAnchor();
    expect(anchor.current()).toBeNull();
    anchor.record(event(3));
    anchor.record(event(7));
    anchor.record(event(5));
    expect(anchor.current()).toBe(7);
  });

  it("keeps the higher seq when a lower one arrives later", () => {
    const anchor = createSeqAnchor();
    anchor.record(event(10));
    anchor.record(event(2));
    expect(anchor.current()).toBe(10);
  });

  it("never anchors from non-event frames", () => {
    const anchor = createSeqAnchor();
    anchor.record(
      parseServerFrame('{"room_id":null,"text":"You enter the tavern.","type":"narration"}'),
    );
    anchor.record(
      parseServerFrame(
        '{"encounter":{},"narration":[],"room_id":null,"roster":{},"type":"history"}',
      ),
    );
    anchor.record(parseServerFrame('{"room_id":null,"status":"ACTIVE","type":"room_status"}'));
    anchor.record(parseServerFrame('{"message":"x","room_id":null,"type":"error"}'));
    expect(anchor.current()).toBeNull();
    anchor.record(event(4));
    anchor.record(
      parseServerFrame('{"room_id":null,"text":"more","type":"narration"}'),
    );
    expect(anchor.current()).toBe(4);
  });

  it("history never anchors even with a stray seq field", () => {
    const anchor = createSeqAnchor();
    const strayHistory = {
      type: "history",
      narration: [],
      roster: {},
      encounter: {},
      room_id: null,
      seq: 99,
    } as unknown as ServerFrame;
    anchor.record(strayHistory);
    expect(anchor.current()).toBeNull();
    anchor.record(event(4));
    anchor.record(strayHistory);
    expect(anchor.current()).toBe(4);
  });

  it("anchors are independent", () => {
    const first = createSeqAnchor();
    const second = createSeqAnchor();
    first.record(event(5));
    expect(first.current()).toBe(5);
    expect(second.current()).toBeNull();
    second.record(event(8));
    expect(first.current()).toBe(5);
    expect(second.current()).toBe(8);
  });
});