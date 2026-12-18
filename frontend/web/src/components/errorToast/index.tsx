// ErrorToast: stack of transient sender-only error toasts (web:589,
// web:671-672). Messages render VERBATIM -- the UI never rephrases wire errors
// (web:610-612). The wrapper is a role="alert" region (web:564-565).
// Auto-dismiss timing belongs to the CONSUMER (unit 4c); this component only
// renders and dismisses. Slide-in (x:8 -> 0) is disabled under reduced motion
// by the app-level MotionConfig + the CSS blanket rule.
import { motion } from "motion/react";

export interface ErrorToastItem {
  id: string;
  message: string;
}

export interface ErrorToastProps {
  toasts: ErrorToastItem[];
  onDismiss: (id: string) => void;
}

export function ErrorToast({ toasts, onDismiss }: ErrorToastProps) {
  if (toasts.length === 0) {
    return null;
  }
  return (
    <div
      role="alert"
      aria-label="errors"
      className="fixed bottom-4 right-4 z-50 flex flex-col gap-2"
    >
      {toasts.map((toast) => (
        <motion.div
          key={toast.id}
          initial={{ x: 8 }}
          animate={{ x: 0 }}
          transition={{ duration: 0.2 }}
          className="flex items-center gap-2 border border-signal-red bg-stage-bg px-3 py-2"
        >
          <span className="font-chrome text-sm text-signal-red">{toast.message}</span>
          <button
            type="button"
            aria-label={`dismiss: ${toast.message}`}
            onClick={() => onDismiss(toast.id)}
            className="min-h-11 min-w-11 border border-parchment-dim px-2 font-chrome text-xs text-parchment-dim"
          >
            dismiss
          </button>
        </motion.div>
      ))}
    </div>
  );
}