// ReconnectBanner: transport drop / retrying surface (web:590, web:681-684).
// In-progress, non-error -> muted-violet accent (unit-4 ruling). Manual
// "Reconnect now" appears once all automatic attempts have failed (web:200-204).
export interface ReconnectBannerProps {
  attempt: number | null;
  maxAttempts?: number;
  onManual?: () => void;
}

const DEFAULT_MAX_ATTEMPTS = 3; // web:200-204: 3 attempts, then manual.

export function ReconnectBanner({ attempt, maxAttempts = DEFAULT_MAX_ATTEMPTS, onManual }: ReconnectBannerProps) {
  if (attempt === null) {
    return null;
  }
  const exhausted = attempt >= maxAttempts;
  return (
    <div
      role="status"
      aria-live="polite"
      className="fixed top-0 left-0 right-0 z-50 border-b-2 border-muted-violet bg-stage-bg px-4 py-2"
    >
      <div className="flex items-center gap-3">
        {exhausted ? (
          <span className="font-chrome text-sm text-muted-violet">
            automatic reconnect failed
          </span>
        ) : (
          <span className="font-chrome text-sm text-muted-violet">
            {`reconnecting... attempt ${attempt}/${maxAttempts}`}
          </span>
        )}
        {exhausted && onManual ? (
          <button
            type="button"
            onClick={onManual}
            className="min-h-11 min-w-11 border border-muted-violet px-3 font-chrome text-sm text-muted-violet"
          >
            Reconnect now
          </button>
        ) : null}
      </div>
    </div>
  );
}