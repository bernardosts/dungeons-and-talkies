// JoinScreen: cold-load create/join surface + returning-visitor rejoin offer
// (web:581, 592-620). Utilitarian chrome (web:516-517): near-black panels,
// thin borders, no decoration; tokens only. Join refusals render VERBATIM in
// the status line -- the UI never rephrases wire errors (web:610-612). A
// stored session is offered "Rejoin <room title>" INSTEAD of the forms
// (web:618-620); once rejoin has failed (rejoinFailed), the forms return with
// the honest no-recovery status line (web:246-248, 755-757).
// R6: a "?room=<id>&invite=<code>" deep link pre-fills the invite field ONLY;
// the join frame still goes through room.join with room_id null.
import { useState } from "react";
import type { FormEvent } from "react";

export interface JoinScreenProps {
  session: { room_id: string; title: string; is_dm: boolean } | null;
  statusLine: string | null;
  onRejoin: () => void;
  onReconnectManual: () => void;
  onSubmitCreate: (f: { name: string; title: string; world_background: string }) => void;
  onSubmitJoin: (f: { name: string; invite_code: string }) => void;
  rejoinFailed: boolean;
}

// R6: parse ?invite= from the current URL (pre-fill only).
function inviteFromSearch(): string {
  try {
    const params = new URLSearchParams(window.location.search);
    return params.get("invite") ?? "";
  } catch {
    // URLSearchParams unavailable: pre-fill stays empty; manual entry works.
    return "";
  }
}

const CARD_CLASS = "flex w-full max-w-md flex-col gap-3 border border-parchment-dim p-4";
const INPUT_CLASS =
  "min-h-11 w-full border border-parchment-dim bg-stage-bg px-2 font-chrome text-sm text-stage-ink";
const BUTTON_CLASS =
  "min-h-11 min-w-11 border border-parchment-dim px-3 font-chrome text-sm text-stage-ink";

export function JoinScreen({
  session,
  statusLine,
  onRejoin,
  onReconnectManual,
  onSubmitCreate,
  onSubmitJoin,
  rejoinFailed,
}: JoinScreenProps) {
  const [createName, setCreateName] = useState("");
  const [createTitle, setCreateTitle] = useState("");
  const [worldBackground, setWorldBackground] = useState("");
  const [joinName, setJoinName] = useState("");
  // R6: invite pre-filled from ?invite= when present (state init reads once).
  const [inviteCode, setInviteCode] = useState(inviteFromSearch);

  const showRejoinCard = session !== null && !rejoinFailed;

  const handleCreate = (e: FormEvent<HTMLFormElement>): void => {
    e.preventDefault();
    onSubmitCreate({ name: createName, title: createTitle, world_background: worldBackground });
  };

  const handleJoin = (e: FormEvent<HTMLFormElement>): void => {
    e.preventDefault();
    onSubmitJoin({ name: joinName, invite_code: inviteCode });
  };

  return (
    <div className="flex min-h-screen flex-col items-center gap-4 bg-stage-bg px-4 py-8">
      <h1 className="font-chrome text-2xl text-stage-ink">Dungeons &amp; Talkies</h1>
      {session === null ? (
        <p className="font-narration text-narration text-center text-parchment-dim">
          The stage is dark. Join a room to raise the curtain.
        </p>
      ) : null}
      {statusLine !== null ? (
        <p
          role="status"
          aria-live="polite"
          className={`font-chrome text-sm ${rejoinFailed ? "text-signal-red" : "text-parchment-dim"}`}
        >
          {statusLine}
        </p>
      ) : null}
      {showRejoinCard ? (
        // Returning visitor: rejoin offer INSTEAD of the forms (web:618-620).
        <div className={CARD_CLASS} data-testid="rejoin-card">
          <p className="font-chrome text-sm text-parchment-dim">stored session found</p>
          <button
            type="button"
            onClick={onRejoin}
            className="min-h-11 min-w-11 border border-amber-accent px-3 font-chrome text-sm text-amber-accent"
          >
            {`Rejoin ${session.title}`}
          </button>
          <button
            type="button"
            onClick={onReconnectManual}
            className="min-h-11 self-start border-none bg-transparent p-0 font-chrome text-xs text-parchment-dim underline"
          >
            join again instead
          </button>
        </div>
      ) : (
        <>
          <form className={CARD_CLASS} onSubmit={handleCreate} data-testid="create-card">
            <h2 className="font-chrome text-sm text-amber-accent">Create a room</h2>
            <label className="flex flex-col gap-1 font-chrome text-xs text-parchment-dim">
              display name
              <input
                className={INPUT_CLASS}
                value={createName}
                onChange={(e) => setCreateName(e.target.value)}
                autoComplete="nickname"
              />
            </label>
            <label className="flex flex-col gap-1 font-chrome text-xs text-parchment-dim">
              room title
              <input
                className={INPUT_CLASS}
                value={createTitle}
                onChange={(e) => setCreateTitle(e.target.value)}
              />
            </label>
            <p className="font-chrome text-xs text-parchment-dim">
              rpg system <span className="font-code text-stage-ink">[dnd]</span>
            </p>
            <label className="flex flex-col gap-1 font-chrome text-xs text-parchment-dim">
              world background (optional)
              <textarea
                className={`${INPUT_CLASS} min-h-22`}
                rows={3}
                value={worldBackground}
                onChange={(e) => setWorldBackground(e.target.value)}
              />
            </label>
            <button type="submit" className={BUTTON_CLASS}>
              create room
            </button>
          </form>
          <form className={CARD_CLASS} onSubmit={handleJoin} data-testid="join-card">
            <h2 className="font-chrome text-sm text-amber-accent">Join a room</h2>
            <label className="flex flex-col gap-1 font-chrome text-xs text-parchment-dim">
              display name
              <input
                className={INPUT_CLASS}
                value={joinName}
                onChange={(e) => setJoinName(e.target.value)}
                autoComplete="nickname"
              />
            </label>
            <label className="flex flex-col gap-1 font-chrome text-xs text-parchment-dim">
              invite code
              <input
                className="min-h-11 w-full border border-parchment-dim bg-stage-bg px-2 font-code text-sm text-stage-ink"
                value={inviteCode}
                onChange={(e) => setInviteCode(e.target.value)}
              />
            </label>
            <button type="submit" className={BUTTON_CLASS}>
              join room
            </button>
          </form>
        </>
      )}
    </div>
  );
}
