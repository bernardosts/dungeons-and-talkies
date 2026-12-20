// DM controls deck (digest sec 7, web:742-746): Run turn (primary), Cancel
// (danger, disabled unless a run is live), Session start (disabled once
// ACTIVE), Close room (confirm step; the ack IS the room-wide CLOSED
// fan-out), the dm_tool_call form (tool + args JSON, client-side validated),
// and the DmToolResultPanel drawer (collapsible verbatim monospace, web:779;
// result shape {tool, result} verified in api 3.9 / digest sec 7). DM-only
// visibility is enforced backend-side (unit 1); the frontend renders per the
// isDm role prop. Sends go through the App-owned transport -- the same
// transport.send(connId, frame) path as the composer. Zero-frame intents
// (run_turn, cancel) get a local send-feedback chip; no server ack is
// awaited (web:671-672). The steer veto warning lives in chat/ (D2 owns
// it); it is NOT duplicated here.
import { useEffect, useState } from "react";
import type { ClientFrame } from "../../wire/frames";
import { TransportError, type Transport } from "../../api/transport";
import { useRoomStore } from "../../state/roomStore";
import { useRunStore } from "../../state/runStore";

export interface DmControlsProps {
  transport: Transport;
  connId: string;
  // Role source per web:724 (auth_ok.is_dm / room_created fold); the deck
  // renders only for the DM.
  isDm: boolean;
  // R1 (web:651-652): CLOSED rooms are read-only -- the composition layer
  // (gameTable) disables the deck; additive seam, default false.
  disabled?: boolean;
}

// Minimal view of the last dm_tool_result event payload (api 3.9).
interface ToolResult {
  tool: string;
  result: unknown;
}

function DmDeck({
  transport,
  connId,
  disabled = false,
}: {
  transport: Transport;
  connId: string;
  disabled?: boolean;
}) {
  const roomId = useRoomStore((s) => s.roomId);
  const phase = useRoomStore((s) => s.phase);
  const display = useRunStore((s) => s.display);
  const gate = useRunStore((s) => s.gate);
  // Local send-feedback chip for zero-frame intents (web:671-672).
  const [chip, setChip] = useState<string | null>(null);
  // Verbatim transport-level error line (routing errors arrive as error
  // frames on the stream and route through the app's toast stack).
  const [wireError, setWireError] = useState<string | null>(null);
  const [confirmClose, setConfirmClose] = useState(false);
  const [tool, setTool] = useState("");
  const [argsText, setArgsText] = useState("{}");
  const [argsError, setArgsError] = useState<string | null>(null);
  const [toolResult, setToolResult] = useState<ToolResult | null>(null);
  const [resultOpen, setResultOpen] = useState(false);
  // Unit 7b: the tool console lives in a "DM tools" collapsible section,
  // closed by default (state toggle, matching the resultOpen pattern).
  const [toolsOpen, setToolsOpen] = useState(false);

  // dm_tool_result is a DM-only event (players never see it live or in
  // replay); capture the latest payload for the drawer.
  useEffect(() => {
    return transport.onFrame((frame) => {
      if (frame.type !== "event" || frame.kind !== "dm_tool_result") {
        return;
      }
      const payload = frame.payload;
      if (typeof payload === "object" && payload !== null && !Array.isArray(payload)) {
        const record = payload as Record<string, unknown>;
        if (typeof record.tool === "string") {
          setToolResult({ tool: record.tool, result: record.result });
          // A result must be reachable: open the DM tools section and the
          // result drawer together.
          setToolsOpen(true);
          setResultOpen(true);
        }
      }
    });
  }, [transport]);

  const send = (frame: ClientFrame, chipText: string | null): void => {
    if (disabled) {
      return;
    }
    if (chipText !== null) {
      setChip(chipText);
    }
    void transport.send(connId, frame).catch((err: unknown) => {
      setWireError(err instanceof TransportError ? err.message : "send failed");
    });
  };

  const runLive = display === "started" || display === "gate pending";
  const gateOpen = gate !== null;
  // Every deck control is inert in a CLOSED room (R1 read-only replay).
  const btnOff = disabled;
  // Unit 7b disabled-reason copy: derived from the REAL conditions below
  // (roomId null / closed room / gate open / no live run / empty tool
  // name). Each disabled control carries the reason as a title; the visible
  // caption joins them tersely (" / ").
  const roomMissing = roomId === null;
  const roomClosed = disabled || phase === "CLOSED";
  const runTurnReason = roomMissing
    ? "no room joined yet"
    : roomClosed
      ? "room is closed: read-only"
      : gateOpen
        ? "approval gate is open"
        : null;
  const cancelReason = roomMissing
    ? "no room joined yet"
    : roomClosed
      ? "room is closed: read-only"
      : !runLive
        ? "no turn is running"
        : null;
  const sessionReason = roomMissing
    ? "no room joined yet"
    : phase === "ACTIVE"
      ? "session already active"
      : roomClosed
        ? "room is closed: read-only"
        : null;
  const toolSendReason = roomMissing
    ? "no room joined yet"
    : roomClosed
      ? "room is closed: read-only"
      : tool.trim() === ""
        ? "tool name is required"
        : null;
  const disabledReasons = [
    runTurnReason,
    cancelReason,
    sessionReason,
    toolSendReason,
  ].filter((reason): reason is string => reason !== null);
  const disabledCaption = [...new Set(disabledReasons)].join(" / ");

  const submitToolCall = (): void => {
    if (disabled || roomId === null) {
      return;
    }
    const name = tool.trim();
    if (name === "") {
      setArgsError("tool name is required");
      return;
    }
    let parsed: unknown;
    try {
      parsed = JSON.parse(argsText);
    } catch {
      // Client-side JSON validation: invalid JSON blocks the send, the
      // error shows inline and is never sent (api 3.9 requires an object).
      setArgsError("invalid JSON arguments");
      return;
    }
    if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
      setArgsError("arguments must be a JSON object");
      return;
    }
    setArgsError(null);
    send(
      { type: "dm_tool_call", tool: name, args: parsed as Record<string, unknown>, room_id: roomId },
      null,
    );
  };

  const btn = "min-h-11 min-w-11 border border-parchment-dim px-3 font-chrome text-sm text-stage-ink";
  const disabledCls = "opacity-50";

  return (
    <section
      aria-label="dm controls"
      className="flex flex-col gap-2 border border-parchment-dim p-3"
      data-testid="dm-controls"
    >
      <div className="flex flex-wrap gap-2">
        <button
          type="button"
          disabled={btnOff || roomId === null || gateOpen}
          title={runTurnReason ?? undefined}
          onClick={() =>
            roomId !== null &&
            send({ type: "run_turn", room_id: roomId }, "run turn sent (local note -- no ack awaited)")
          }
          className={`${btn}${btnOff || roomId === null || gateOpen ? ` ${disabledCls}` : ""}`}
          data-testid="run-turn"
        >
          Run turn
        </button>
        <button
          type="button"
          disabled={btnOff || !runLive || roomId === null}
          title={cancelReason ?? undefined}
          onClick={() =>
            roomId !== null &&
            send({ type: "cancel", room_id: roomId }, "cancel sent (local note -- no ack awaited)")
          }
          className={`min-h-11 min-w-11 border border-signal-red px-3 font-chrome text-sm text-signal-red${
            btnOff || !runLive || roomId === null ? ` ${disabledCls}` : ""
          }`}
          data-testid="cancel-run"
        >
          Cancel
        </button>
        <button
          type="button"
          disabled={btnOff || roomId === null || phase === "ACTIVE" || phase === "CLOSED"}
          title={sessionReason ?? undefined}
          onClick={() =>
            roomId !== null && send({ type: "session_start", room_id: roomId }, null)
          }
          className={`${btn}${btnOff || roomId === null || phase === "ACTIVE" || phase === "CLOSED" ? ` ${disabledCls}` : ""}`}
          data-testid="session-start"
        >
          Session start
        </button>
        <button
          type="button"
          disabled={btnOff || roomId === null}
          onClick={() => {
            if (!confirmClose) {
              setConfirmClose(true);
              return;
            }
            if (roomId !== null) {
              send({ type: "room.close", room_id: roomId }, null);
            }
            setConfirmClose(false);
          }}
          className={`min-h-11 min-w-11 border border-parchment-dim px-3 font-chrome text-sm text-stage-ink${
            btnOff || roomId === null ? ` ${disabledCls}` : ""
          }`}
          data-testid="close-room"
        >
          {confirmClose ? "confirm close?" : "Close room"}
        </button>
        {confirmClose ? (
          <button
            type="button"
            onClick={() => setConfirmClose(false)}
            className={btn}
            data-testid="close-room-cancel"
          >
            cancel
          </button>
        ) : null}
      </div>
      {disabledCaption !== "" ? (
        <p className="font-chrome text-xs text-narration-muted" data-testid="dm-disabled-reason">
          {disabledCaption}
        </p>
      ) : null}
      {chip !== null ? (
        <p className="font-chrome text-xs text-parchment-dim" data-testid="dm-send-chip">
          {chip}
        </p>
      ) : null}
      {wireError !== null ? (
        <p role="alert" className="font-chrome text-xs text-signal-red" data-testid="dm-error">
          {wireError}
        </p>
      ) : null}
      <button
        type="button"
        aria-expanded={toolsOpen}
        onClick={() => setToolsOpen((open) => !open)}
        className="self-start font-chrome text-xs text-narration-muted"
        data-testid="dm-tools-toggle"
      >
        DM tools
      </button>
      {toolsOpen ? (
      <form
        className="flex flex-col gap-1"
        onSubmit={(event) => {
          event.preventDefault();
          submitToolCall();
        }}
        data-testid="dm-tool-form"
      >
        <label className="font-chrome text-xs text-stage-ink" htmlFor="dm-tool-name">
          tool
          <input
            id="dm-tool-name"
            type="text"
            value={tool}
            onChange={(event) => setTool(event.target.value)}
            className="ml-2 min-h-11 border border-parchment-dim bg-stage-bg px-2 font-chrome text-sm text-stage-ink"
            data-testid="dm-tool-input"
          />
        </label>
        <label className="font-chrome text-xs text-stage-ink" htmlFor="dm-tool-args">
          args (JSON)
          <textarea
            id="dm-tool-args"
            value={argsText}
            onChange={(event) => setArgsText(event.target.value)}
            rows={3}
            className="mt-1 w-full border border-parchment-dim bg-stage-bg px-2 font-mono text-xs text-stage-ink"
            data-testid="dm-tool-args"
          />
        </label>
        {argsError !== null ? (
          <p role="alert" className="font-chrome text-xs text-signal-red" data-testid="dm-tool-args-error">
            {argsError}
          </p>
        ) : null}
        <button
          type="submit"
          disabled={btnOff || roomId === null || tool.trim() === ""}
          title={toolSendReason ?? undefined}
          className={`self-start ${btn}${btnOff || roomId === null || tool.trim() === "" ? ` ${disabledCls}` : ""}`}
          data-testid="dm-tool-send"
        >
          call tool
        </button>
      </form>
      ) : null}
      {toolsOpen ? (
      <div data-testid="dm-tool-result-panel">
        {/* Unit 7b: the result toggle is plain muted text, never
            button-styled (no border box). */}
        <button
          type="button"
          aria-expanded={resultOpen}
          onClick={() => setResultOpen((open) => !open)}
          disabled={toolResult === null}
          className="self-start font-chrome text-xs text-narration-muted disabled:opacity-50"
          data-testid="dm-tool-result-toggle"
        >
          {toolResult === null ? "tool result (none)" : `tool result: ${toolResult.tool}`}
        </button>
        {resultOpen && toolResult !== null ? (
          <pre className="mt-1 overflow-auto font-mono text-xs text-narration-muted" data-testid="dm-tool-result-body">
            {JSON.stringify(toolResult.result, null, 2)}
          </pre>
        ) : null}
      </div>
      ) : null}
    </section>
  );
}

export function DmControls({ transport, connId, isDm, disabled = false }: DmControlsProps) {
  // Role gating: the deck renders for the DM only. Server enforcement is the
  // truth (web:725-727); a hidden control is a courtesy.
  if (!isDm) {
    return null;
  }
  return <DmDeck transport={transport} connId={connId} disabled={disabled} />;
}
