// App shell: view routing join/table (web:576-578, 765-766). Owns the
// transport (useRef), the stream lifecycle, the join status line, the toast
// stack and the banner attempt state. Stream lifecycle ruling: NO session ->
// App opens its own stream (fresh connId, STREAM FIRST, web:167-170) on mount,
// before any form send; session present -> the stream is owned by reconnect()
// (fresh conn per attempt). The transport stays mounted across the view
// switch (single-client v1).
import { useCallback, useEffect, useRef, useState } from "react";
import { MotionConfig } from "motion/react";
import { createTransport, type Transport } from "./api/transport";
import { newConnId } from "./api/connId";
import {
  clearSession,
  clearTokens,
  loadSession,
  saveOwnerToken,
  savePlayerToken,
  saveSession,
  type StoredSession,
} from "./api/tokenStore";
import { reconnect } from "./api/reconnect";
import { useRoomStore } from "./state/roomStore";
import { useRunStore } from "./state/runStore";
import type { ServerFrame } from "./wire/frames";
import { JoinScreen } from "./components/joinScreen";
import { GameTable } from "./components/gameTable";
import { ReconnectBanner } from "./components/reconnectBanner";
import { ErrorToast, type ErrorToastItem } from "./components/errorToast";

// R4 ruling: sender-only error toasts auto-dismiss after 8s.
const TOAST_DISMISS_MS = 8000;

// Join refusals render VERBATIM in the status line (web:610-612: "the UI never
// rephrases wire errors"); wire strings carry ": ..." suffixes (api:137-140,
// api:171-173), so prefix matching is the ruling's discriminator. Every OTHER
// sender-only error frame goes to the ErrorToast stack.
const JOIN_REFUSAL_PREFIXES = [
  "unknown invite code or room",
  "room is closed",
  "room is full",
  "name already taken",
  "invalid engine_config",
  "invalid rpg_system",
  "world.create failed",
  "world.create returned no usable world_id",
];

// Honest no-recovery message (web:246-248, 755-757): a lost DM token cannot be
// recovered in v1; surface it instead of pretending rejoin can succeed.
const IDENTITY_LOST_MESSAGE =
  "stored identity could not be restored -- join again (a lost DM token cannot be recovered in v1)";

export function App() {
  const [session, setSession] = useState<StoredSession | null>(() => loadSession());
  const [view, setView] = useState<"join" | "table">("join");
  const [statusLine, setStatusLine] = useState<string | null>(null);
  const [toasts, setToasts] = useState<ErrorToastItem[]>([]);
  const [bannerAttempt, setBannerAttempt] = useState<number | null>(null);
  const [rejoinFailed, setRejoinFailed] = useState(false);
  // Render mirrors of the App-owned stream (transport.ts) for the table-view
  // send paths (Chat, DmControls, ApprovalGate receive transport + connId as
  // props; D4 composition). transportRef stays the identity guard; these
  // states are what the render reads.
  const [transportState, setTransportState] = useState<Transport | null>(null);
  // Active conn id: set on every path that opens a stream -- mount (no
  // session), lazy submit open, rejoin success (reconnect() owns a fresh
  // conn per attempt and reports its connId).
  const [activeConnId, setActiveConnId] = useState<string | null>(null);
  const transportRef = useRef<Transport | null>(null);
  const openedConnIdRef = useRef<string | null>(null);
  // The typed join name: the room_joined frame carries NO display name, so
  // the local identity (roster key) can only come from the form. Stashed at
  // submit and applied to roomStore.localIdentity ONLY when room_joined
  // lands (a refused join never badges a stranger's row).
  const joinNameRef = useRef<string | null>(null);
  const timersRef = useRef<number[]>([]);
  // View mirror for the frame handler (review D2: error routing must know
  // whether the status line is a live surface).
  const viewRef = useRef<"join" | "table">("join");
  // Sync AFTER render (refs must not be written during render, react-hooks/refs);
  // the frame handler runs outside render, so it always reads the latest view.
  useEffect(() => {
    viewRef.current = view;
  }, [view]);

  // createTransport() reads the EventSource/fetch globals at call time; where
  // they are absent (non-browser test envs) no stream can open -- stay null.
  const ensureTransport = useCallback((): Transport | null => {
    if (transportRef.current === null) {
      try {
        transportRef.current = createTransport();
      } catch {
        return null;
      }
    }
    // Mirror the external system into render state (table-view send paths).
    setTransportState(transportRef.current);
    return transportRef.current;
  }, []);

  // Lazy stream open (review D1 fix): every form-submit path guarantees the
  // stream is open BEFORE the POST (stream-first, web:167-170), including the
  // rejoin-failure fallback where the mount effect never opened one.
  const ensureOpenStream = useCallback((): string | null => {
    const transport = ensureTransport();
    if (transport === null) {
      return null;
    }
    if (openedConnIdRef.current === null) {
      const connId = newConnId();
      openedConnIdRef.current = connId;
      transport.open(connId);
      setActiveConnId(connId);
    }
    return openedConnIdRef.current;
  }, [ensureTransport]);

  // Mount: subscribe frames once (both branches -- after a successful rejoin
  // the replayed frames must still fold into roomStore). NO session -> App
  // owns the stream: STREAM FIRST, open before any form send (web:167-170).
  useEffect(() => {
    const transport = ensureTransport();
    if (transport === null) {
      return;
    }
    const handleFrame = (frame: ServerFrame): void => {
      const store = useRoomStore.getState();
      // R4: run-scoped frames (harness_state, pending_approval, narration,
      // chat_appended events, the failed-run companion error) fold into
      // runStore alongside roomStore.applyFrame; runStore ignores everything
      // else (turn_complete included -- api L7).
      const run = useRunStore.getState();
      // The failed-run companion error (api:514-520) feeds the room-wide
      // FailureBanner, NOT the sender-only toast stack (web:678-680). Capture
      // the pairing BEFORE runStore consumes awaitingError.
      const pairedFailure = frame.type === "error" && run.awaitingError;
      run.applyFrame(frame);
      store.applyFrame(frame);
      if (frame.type === "error") {
        if (pairedFailure) {
          // Ribbon shows "failed", the banner shows this message verbatim.
          return;
        }
        const message = frame.message;
        const isJoinRefusal = JOIN_REFUSAL_PREFIXES.some((prefix) =>
          message.startsWith(prefix),
        );
        if (isJoinRefusal && viewRef.current === "join") {
          // Verbatim in the status line; never rephrased (web:610-612).
          setStatusLine(message);
          return;
        }
        // Review D2 fix: in the table view the status line is not a live
        // surface, so refusals route to the toast stack too (always rendered).
        // Any other sender-only error: toast stack, auto-dismiss 8s (R4).
        const id = crypto.randomUUID();
        setToasts((prev) => [...prev, { id, message }]);
        const timer = window.setTimeout(() => {
          setToasts((prev) => prev.filter((toast) => toast.id !== id));
          timersRef.current = timersRef.current.filter((t) => t !== timer);
        }, TOAST_DISMISS_MS);
        timersRef.current.push(timer);
        return;
      }
      if (frame.type !== "event") {
        return;
      }
      const payload = frame.payload;
      if (typeof payload !== "object" || payload === null) {
        return;
      }
      const record = payload as Record<string, unknown>;
      if (frame.kind === "room_closed") {
        // R1: payload-less signal (room_session.py:638 appends {}). The live
        // carrier is the room_status CLOSED frame (folded by roomStore); the
        // event confirms CLOSED on replay of a closed room (api:469, 695-696).
        useRoomStore.setState({ phase: "CLOSED" });
        return;
      }
      if (frame.kind === "room_created") {
        const roomId = record.room_id;
        const title = record.title;
        const ownerToken = record.owner_token;
        if (
          typeof roomId === "string" &&
          typeof title === "string" &&
          typeof ownerToken === "string"
        ) {
          // Persist IMMEDIATELY (web:243-244): invite_code + owner_token are
          // issued exactly once (api:135). Then switch to the table.
          saveOwnerToken(roomId, ownerToken);
          const next: StoredSession = { room_id: roomId, title, is_dm: true };
          saveSession(next);
          setSession(next);
          setView("table");
        }
        return;
      }
      if (frame.kind === "room_joined") {
        const roomId = record.room_id;
        const playerToken = record.player_token;
        if (typeof roomId === "string" && typeof playerToken === "string") {
          // Persist IMMEDIATELY (web:243-244). Ruling: joiners save title ""
          // (title unknown at join; honest) and is_dm false.
          savePlayerToken(roomId, playerToken);
          const next: StoredSession = { room_id: roomId, title: "", is_dm: false };
          saveSession(next);
          // The join succeeded: the typed name IS this player's roster
          // identity (direct setState, same precedent as room_closed above).
          useRoomStore.setState({ localIdentity: joinNameRef.current });
          setSession(next);
          setView("table");
        }
      }
    };
    const unsubscribe = transport.onFrame(handleFrame);
    if (session === null) {
      // App-owned stream: fresh conn id (api:83-84), opened before any send.
      const connId = newConnId();
      openedConnIdRef.current = connId;
      transport.open(connId);
      // The stream is an external system; publishing its conn id to the
      // table view is external-state sync (the rule's own subscribe case).
      // eslint-disable-next-line react-hooks/set-state-in-effect
      setActiveConnId(connId);
    }
    // Session present: the stream is owned by reconnect() (fresh conn per
    // attempt); nothing to open here.
    return unsubscribe;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Unmount: clear pending toast timers and close the stream.
  useEffect(() => {
    return () => {
      for (const timer of timersRef.current) {
        window.clearTimeout(timer);
      }
      timersRef.current = [];
      transportRef.current?.close();
    };
  }, []);

  const handleSubmitCreate = useCallback(
    (f: { name: string; title: string; world_background: string }): void => {
      const connId = ensureOpenStream();
      const transport = transportRef.current;
      if (transport === null || connId === null) {
        return;
      }
      // room_id must be null on bootstrap (api:115); world_background is
      // omitted when empty (JSON.stringify drops undefined keys).
      void transport
        .send(connId, {
          type: "room.create",
          name: f.name,
          title: f.title,
          world_background: f.world_background === "" ? undefined : f.world_background,
          room_id: null,
        })
        .catch(() => {
          // HTTP-level failure: results/errors arrive as frames (web:210-214);
          // no v1 ruling for POST-level surfacing beyond the transport error.
        });
    },
    [ensureOpenStream],
  );

  const handleSubmitJoin = useCallback(
    (f: { name: string; invite_code: string }): void => {
      const connId = ensureOpenStream();
      const transport = transportRef.current;
      // Remember the typed name BEFORE sending: room_joined applies it to
      // roomStore.localIdentity on success (the frame carries no name).
      joinNameRef.current = f.name;
      if (transport === null || connId === null) {
        return;
      }
      // R6: the invite code resolves the room; room_id stays null.
      void transport
        .send(connId, {
          type: "room.join",
          name: f.name,
          invite_code: f.invite_code,
          room_id: null,
        })
        .catch(() => {
          // HTTP-level failure: see handleSubmitCreate.
        });
    },
    [ensureOpenStream],
  );

  const handleRejoin = useCallback((): void => {
    const transport = transportRef.current;
    if (transport === null || session === null) {
      return;
    }
    void reconnect({
      transport,
      roomId: session.room_id,
      lastSeq: null,
      onAttempt: (n: number) => setBannerAttempt(n),
      onManual: () => {
        // Automatic attempts exhausted (or auth-failed frames): the stored
        // token is dead. Clear it so a reload does not re-offer a doomed
        // rejoin (review D1: stale-session permanent loop), and hand the user
        // working forms (the stream opens lazily on submit).
        if (session !== null) {
          clearTokens(session.room_id);
          clearSession();
          setSession(null);
        }
        setRejoinFailed(true);
        setBannerAttempt(null);
        setStatusLine(IDENTITY_LOST_MESSAGE);
      },
    }).then((result) => {
      if (result !== null) {
        // reconnect() owns the stream; adopt its fresh conn id for the
        // table-view send paths (stream stays open, web:167-170).
        openedConnIdRef.current = result.connId;
        setActiveConnId(result.connId);
        setView("table");
        setBannerAttempt(null);
      }
    });
  }, [session]);

  // "join again instead" link: the rejoinFailed=true path (forms return).
  const handleRejoinFallback = useCallback((): void => {
    setRejoinFailed(true);
  }, []);

  const handleDismissToast = useCallback((id: string): void => {
    setToasts((prev) => prev.filter((toast) => toast.id !== id));
  }, []);

  return (
    <MotionConfig reducedMotion="user">
      {view === "join" ? (
        <div className="flex min-h-screen flex-col bg-stage-bg">
          <JoinScreen
            session={session}
            statusLine={statusLine}
            rejoinFailed={rejoinFailed}
            onRejoin={handleRejoin}
            onReconnectManual={handleRejoinFallback}
            onSubmitCreate={handleSubmitCreate}
            onSubmitJoin={handleSubmitJoin}
          />
          <ReconnectBanner attempt={bannerAttempt} onManual={handleRejoin} />
        </div>
      ) : (
        <GameTable transport={transportState} connId={activeConnId} />
      )}
      {/* Review D2 fix: toasts render in BOTH views (table view has no status
          line surface; error frames must never be silently dropped). */}
      <ErrorToast toasts={toasts} onDismiss={handleDismissToast} />
    </MotionConfig>
  );
}
