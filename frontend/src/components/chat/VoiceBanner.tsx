import { Loader2, Mic, Volume2, X } from "lucide-react";

import type { VoicePhase } from "@/hooks/useVoiceMode";
import { cn } from "@/lib/utils";

/** The strip shown above the input while a conversation is in voice mode. */
export function VoiceBanner({
  phase,
  error,
  onInterrupt,
  onExit,
  compact = false,
  pushToTalk = false,
  onHoldStart,
  onHoldEnd,
}: {
  phase: VoicePhase | null;
  error: string | null;
  onInterrupt: () => void;
  onExit: () => void;
  compact?: boolean;
  /** Hold to talk instead of pausing to send. */
  pushToTalk?: boolean;
  onHoldStart?: () => void;
  onHoldEnd?: () => void;
}) {
  if (!phase) return null;
  // For a mouse or a finger; the keyboard uses Space.
  const holdButton = pushToTalk && (phase === "ready" || phase === "listening" || phase === "speaking") && (
    <button
      type="button"
      onPointerDown={(e) => {
        e.preventDefault();
        onHoldStart?.();
      }}
      onPointerUp={onHoldEnd}
      onPointerLeave={onHoldEnd}
      onPointerCancel={onHoldEnd}
      className={cn(
        "select-none rounded-md border px-2 py-1 text-xs",
        phase === "listening" ? "border-red-500 bg-red-500/10 text-red-600" : "hover:bg-accent",
      )}
    >
      Hold to talk
    </button>
  );
  return (
    <div
      className={cn(
        "flex items-center gap-3 rounded-lg border border-primary/40 bg-primary/5 px-3",
        compact ? "py-1.5 text-xs" : "py-2 text-sm",
      )}
    >
      {phase === "ready" && (
        <>
          <Mic className="h-4 w-4 shrink-0 text-muted-foreground" />
          <span className="flex-1">Hold Space to talk; let go to send.</span>
          {holdButton}
        </>
      )}
      {phase === "listening" && (
        <>
          <Mic className="h-4 w-4 shrink-0 animate-pulse text-red-500" />
          <span className="flex-1">
            {pushToTalk ? "Listening — let go to send." : "Listening — just talk; pause and I'll answer."}
          </span>
          {holdButton}
        </>
      )}
      {phase === "transcribing" && (
        <>
          <Loader2 className="h-4 w-4 shrink-0 animate-spin text-muted-foreground" />
          <span className="flex-1">Got it…</span>
        </>
      )}
      {phase === "thinking" && (
        <>
          <Loader2 className="h-4 w-4 shrink-0 animate-spin text-muted-foreground" />
          <span className="flex-1">Thinking…</span>
        </>
      )}
      {phase === "speaking" && (
        <>
          <Volume2 className="h-4 w-4 shrink-0 text-primary" />
          <span className="flex-1">{pushToTalk ? "Speaking… hold Space to cut in." : "Speaking…"}</span>
          {holdButton}
          <button onClick={onInterrupt} className="rounded-md border px-2 py-1 text-xs hover:bg-accent">
            Interrupt
          </button>
        </>
      )}
      {error && <span className="text-xs text-destructive">{error}</span>}
      <button
        onClick={onExit}
        className="rounded-md p-1 text-muted-foreground hover:bg-accent hover:text-foreground"
        title="Exit voice conversation (Esc)"
      >
        <X className="h-4 w-4" />
      </button>
    </div>
  );
}
