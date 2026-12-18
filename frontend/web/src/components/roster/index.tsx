// RosterPanel: live membership from roomStore.roster (web:673-679, api:463).
// identity -> character_id-or-null; null renders "unbound" (parchment-dim).
// The roster NEVER shrinks (api:363): there is no removal UI. Only NEW members
// animate in (web:553-554); reduced motion is handled app-wide (MotionConfig +
// the CSS blanket rule), so no extra work here.
import { useEffect, useRef, useState } from "react";
import { motion } from "motion/react";
import { useRoomStore } from "../../state/roomStore";

export function RosterPanel() {
  const roster = useRoomStore((s) => s.roster);
  const dmPlayerId = useRoomStore((s) => s.dmPlayerId);

  // Track previously seen identities so only NEW keys animate (web:553-554).
  // The ref is read/written only inside the effect (react-hooks/refs rule).
  const prevKeysRef = useRef<Set<string>>(new Set());
  const [newKeys, setNewKeys] = useState<Set<string>>(() => new Set());
  useEffect(() => {
    const keys = Object.keys(roster);
    const fresh = new Set(keys.filter((key) => !prevKeysRef.current.has(key)));
    prevKeysRef.current = new Set(keys);
    setNewKeys(fresh);
  }, [roster]);

  return (
    <aside
      role="complementary"
      aria-label="roster"
      className="flex w-56 flex-col gap-1 border border-parchment-dim bg-stage-bg p-3"
    >
      <h2 className="font-chrome text-sm text-parchment-dim">Roster</h2>
      <ul className="flex flex-col gap-1">
        {Object.entries(roster).map(([identity, characterId]) => {
          const isNew = newKeys.has(identity);
          return (
            <motion.li
              key={identity}
              initial={isNew ? { opacity: 0, x: 8 } : false}
              animate={isNew ? { opacity: 1, x: 0 } : undefined}
              transition={{ duration: 0.2 }}
              className="flex items-center gap-2 font-chrome text-sm text-stage-ink"
            >
              <span>{identity}</span>
              {characterId === null ? (
                <span className="font-chrome text-xs text-parchment-dim">unbound</span>
              ) : (
                <span className="font-code text-xs text-parchment-dim">{characterId}</span>
              )}
              {identity === dmPlayerId ? (
                <span className="font-chrome text-xs text-amber-accent">DM</span>
              ) : null}
            </motion.li>
          );
        })}
      </ul>
    </aside>
  );
}