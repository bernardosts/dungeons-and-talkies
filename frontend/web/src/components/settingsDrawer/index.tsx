// SettingsDrawer (web:651 header zone, web:715-718, web:753-757): the DM's
// settings surface. Holds the GateLedger -- the ephemeral, per-session
// decline memory kept client-side because declined/reaped gates leave no
// durable event (api L5) -- explicitly marked "local only -- not replayed
// after reload", plus the token-honesty block (sec 5.2): what the browser
// holds, and the honest no-recovery fact (a lost DM token has no v1
// recovery; re-join mints a fresh player). No fake recovery flows.
// DM-only by composition: GameTable renders the header entry point only
// when roomStore.isDm is true; players get no settings surface at all.
// Plain drawer in the house style (roster toggle pattern): fixed panel,
// keyboard-reachable, Esc closes (visual close only -- nothing is sent).
import { useEffect } from "react";
import { useRunStore } from "../../state/runStore";

export interface SettingsDrawerProps {
  open: boolean;
  onClose: () => void;
}

export function SettingsDrawer({ open, onClose }: SettingsDrawerProps) {
  const gateLedger = useRunStore((s) => s.gateLedger);

  // Esc closes the drawer (keydown on document while open).
  useEffect(() => {
    if (!open) {
      return;
    }
    const onKeyDown = (event: KeyboardEvent): void => {
      if (event.key === "Escape") {
        onClose();
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  if (!open) {
    return null;
  }

  return (
    <aside
      id="settings-drawer"
      role="dialog"
      aria-label="settings"
      className="fixed right-4 top-14 z-40 flex w-72 flex-col gap-3 border border-parchment-dim bg-stage-bg p-3"
      data-testid="settings-drawer"
    >
      <div className="flex items-center justify-between">
        <h2 className="font-chrome text-sm text-parchment-dim">settings</h2>
        <button
          type="button"
          onClick={onClose}
          className="min-h-11 min-w-11 border border-parchment-dim px-3 font-chrome text-sm text-stage-ink"
          data-testid="settings-close"
        >
          close
        </button>
      </div>
      {/* GateLedger (web:715-718, web:775): tool + decision per gate, with
          the honesty label verbatim -- this memory is local only. */}
      <section aria-label="gate ledger" className="flex flex-col gap-1">
        <h3 className="font-chrome text-sm text-stage-ink">gate ledger</h3>
        <p
          className="font-chrome text-xs text-parchment-dim"
          data-testid="ledger-local-note"
        >
          local only -- not replayed after reload
        </p>
        {gateLedger.length === 0 ? (
          <p className="font-chrome text-xs text-parchment-dim" data-testid="ledger-empty">
            no gates this session
          </p>
        ) : (
          <ul className="flex flex-col gap-1">
            {gateLedger.map((entry, index) => (
              <li
                key={`${entry.approvalId}-${index}`}
                className="font-code text-xs text-stage-ink"
                data-testid="ledger-entry"
              >
                {`${entry.tool} -- ${entry.decision}`}
              </li>
            ))}
          </ul>
        )}
      </section>
      {/* Token honesty (web:753-757, sec 5.2): plain statement, no recovery
          theater. */}
      <section aria-label="token honesty" className="flex flex-col gap-1">
        <h3 className="font-chrome text-sm text-stage-ink">token</h3>
        <p className="font-chrome text-xs text-stage-ink" data-testid="token-identity">
          this browser holds your room identity
        </p>
        <p className="font-chrome text-xs text-parchment-dim" data-testid="token-recovery">
          re-join mints a fresh player; a lost DM token has no v1 recovery
        </p>
      </section>
    </aside>
  );
}