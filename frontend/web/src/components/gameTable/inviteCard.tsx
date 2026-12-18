// InviteCard: share the room invite out-of-band (web:750-753). invite_code is
// shown in monospace -- "anything a human must transcribe" (web:544-545). The
// deep link is displayed as TEXT only (R6: prefill info, never auto-join).
// Copy uses the clipboard API with an execCommand fallback; the button is
// keyboard-operable and >= 44px (web:568-569, web:572).
import { useState } from "react";
import { useRoomStore } from "../../state/roomStore";

async function copyText(text: string): Promise<boolean> {
  if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      // Fall through to the legacy path below.
    }
  }
  const area = document.createElement("textarea");
  area.value = text;
  area.setAttribute("readonly", "");
  area.style.position = "fixed";
  area.style.opacity = "0";
  document.body.appendChild(area);
  area.select();
  let ok = false;
  try {
    ok = document.execCommand("copy");
  } catch {
    // Clipboard unavailable: report failure, keep ok false.
  }
  document.body.removeChild(area);
  return ok;
}

export function InviteCard() {
  const inviteCode = useRoomStore((s) => s.inviteCode);
  const roomId = useRoomStore((s) => s.roomId);
  const [copied, setCopied] = useState(false);

  if (!inviteCode) {
    return null;
  }

  const deepLink = `?room=${roomId ?? ""}&invite=${inviteCode}`;

  const handleCopy = (): void => {
    void copyText(inviteCode).then((ok) => {
      if (ok) {
        setCopied(true);
        window.setTimeout(() => setCopied(false), 1500);
      }
    });
  };

  return (
    <section className="flex flex-col gap-2 border border-parchment-dim bg-stage-bg p-3">
      <h2 className="font-chrome text-sm text-amber-accent">Invite</h2>
      <p className="font-code text-base text-stage-ink" data-testid="invite-code">
        {inviteCode}
      </p>
      <div className="flex items-center gap-2">
        <button
          type="button"
          onClick={handleCopy}
          className="min-h-11 min-w-11 border border-parchment-dim px-3 font-chrome text-sm text-stage-ink"
        >
          {copied ? "Copied" : "Copy"}
        </button>
        <span className="font-chrome text-xs text-parchment-dim" role="status">
          {copied ? "invite code copied" : ""}
        </span>
      </div>
      <p className="font-code text-xs break-all text-parchment-dim" data-testid="deep-link">
        {deepLink}
      </p>
    </section>
  );
}