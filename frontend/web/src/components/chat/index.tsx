// Chat composer rail (web:667-672, digest sec 8): one rail, role-shaped.
// Players get a chat input only; the DM gets a chat|steer mode toggle. Role
// comes from roomStore.isDm (web:724: auth_ok.is_dm / room_created fold);
// room_id comes from roomStore.roomId. Send posts through the App-owned
// transport (transport.send(connId, frame), transport.ts) -- the component
// receives the transport and conn id as props because App owns them and the
// D4 composition pass wires them down; no transport.ts change is needed.
// L1 (api:687-690): chat is NOT in history -- it fans out live as a
// chat_appended event (sender included) and that server frame IS the delivered
// ack, so chat carries no chip. Only steer stays frame-free and gets a local
// send-feedback note. While a gate is open the steer mode shows
// "steering now vetoes the pending gate" (api 3.6: steer-at-gate ALWAYS
// declines) so the DM never fires a veto by accident.
import { useState } from "react";
import type { ClientFrame } from "../../wire/frames";
import type { Transport } from "../../api/transport";
import { useRoomStore } from "../../state/roomStore";
import { useRunStore } from "../../state/runStore";

export interface ChatProps {
  transport: Transport;
  connId: string;
  // R1 (web:651-652): CLOSED rooms are read-only -- the composition layer
  // (gameTable) disables the composer; additive seam, default false.
  disabled?: boolean;
}

type Mode = "chat" | "steer";

export function Chat({ transport, connId, disabled = false }: ChatProps) {
  const isDm = useRoomStore((s) => s.isDm);
  const roomId = useRoomStore((s) => s.roomId);
  const gate = useRunStore((s) => s.gate);
  const [mode, setMode] = useState<Mode>("chat");
  const [text, setText] = useState("");
  // Local send-feedback chip: steer (the remaining zero-frame intent) gets a
  // local note. Chat no longer echoes: U8 fans chat out as a real
  // chat_appended event whose receipt is the delivered ack.
  const [chip, setChip] = useState<string | null>(null);

  const dm = isDm === true;
  const canSend = roomId !== null && text.trim() !== "" && !disabled;

  const send = (): void => {
    if (disabled || !canSend || roomId === null) {
      return;
    }
    const trimmed = text.trim();
    // U8: NO local echo -- chat is a real chat: the server fans the line
    // back as a seq-bearing chat_appended event (host_bridge.py _on_chat),
    // and that server frame IS the delivered ack.
    const frame: ClientFrame =
      mode === "steer"
        ? { type: "steer", room_id: roomId, text: trimmed }
        : { type: "chat", room_id: roomId, text: trimmed };
    // api 3.6: steer-at-gate ALWAYS declines. The veto is a client-side
    // ledger record (how = steer-veto, web:717-718), captured at send time
    // and recorded only after the send resolves -- the same honesty
    // discipline as the approval card: a failed send vetoed nothing.
    const steerAtGate = mode === "steer" && gate !== null;
    void transport
      .send(connId, frame)
      .then(() => {
        if (steerAtGate) {
          useRunStore.getState().recordSteerVeto();
        }
      })
      .catch(() => {
        // HTTP-level failure: wire errors arrive as error frames on the stream
        // (web:210-214); nothing was echoed locally, so there is nothing to
        // walk back.
      });
    // Steer stays frame-free (host_bridge.py _on_steer), so it keeps its
    // local note. Chat no longer carries a chip: its server frame is a real
    // delivered ack (U8). Clear any chip left over from an earlier steer send
    // so a chat send never claims "no ack awaited".
    setChip(
      mode === "steer" ? "steer sent (local note -- no ack awaited)" : null,
    );
    setText("");
  };

  return (
    <form
      className="flex shrink-0 flex-col gap-2 border-t border-parchment-dim p-3"
      onSubmit={(event) => {
        event.preventDefault();
        send();
      }}
      data-testid="composer"
    >
      <div className="flex items-center gap-2">
        {dm ? (
          <div className="flex gap-1" role="group" aria-label="composer mode">
            <button
              type="button"
              disabled={disabled}
              aria-pressed={mode === "chat"}
              onClick={() => {
                setMode("chat");
                // Toggling modes clears the send-feedback chip: a stale
                // steer note must not survive into chat mode.
                setChip(null);
              }}
              className="min-h-11 border border-parchment-dim px-3 font-chrome text-sm text-stage-ink"
              data-testid="mode-chat"
            >
              chat
            </button>
            <button
              type="button"
              disabled={disabled}
              aria-pressed={mode === "steer"}
              onClick={() => {
                setMode("steer");
                setChip(null);
              }}
              className="min-h-11 border border-parchment-dim px-3 font-chrome text-sm text-stage-ink"
              data-testid="mode-steer"
            >
              steer
            </button>
          </div>
        ) : null}
        <input
          type="text"
          disabled={disabled}
          value={text}
          onChange={(event) => setText(event.target.value)}
          aria-label={mode === "steer" ? "steer text" : "chat text"}
          placeholder={mode === "steer" ? "steer the scene..." : "say something..."}
          className="min-h-11 flex-1 border border-parchment-dim bg-stage-bg px-3 font-chrome text-sm text-stage-ink"
          data-testid="composer-input"
        />
        <button
          type="submit"
          disabled={!canSend}
          className="min-h-11 min-w-11 border border-parchment-dim px-4 font-chrome text-sm text-stage-ink"
          data-testid="composer-send"
        >
          {mode === "steer" ? "steer" : "send"}
        </button>
      </div>
      {dm && mode === "steer" && gate !== null ? (
        <p className="font-chrome text-xs text-signal-red" data-testid="steer-veto-warning">
          steering now vetoes the pending gate
        </p>
      ) : null}
      {/* Unit 7b mode caption: one terse line naming what the active mode
          actually does (host_bridge.py _on_chat/_on_steer: chat is buffered
          as a player line into the room buffer; steer declines at a gate,
          otherwise folds into the next turn's dm_instruction). */}
      <p className="font-chrome text-xs text-narration-muted" data-testid="mode-caption">
        {mode === "steer"
          ? "steer: DM direction folded into the next turn; at a gate it declines the approval."
          : "chat: buffered as a player line and fed into the next turn."}
      </p>
      {chip !== null ? (
        <p className="font-chrome text-xs text-parchment-dim" data-testid="send-chip">
          {chip}
        </p>
      ) : null}
    </form>
  );
}