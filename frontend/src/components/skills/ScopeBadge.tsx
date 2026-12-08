import { cn } from "@/lib/utils";

const SCOPE_STYLES: Record<string, string> = {
  routine: "bg-green-100 text-green-800 dark:bg-green-900/30 dark:text-green-300",
  consequential: "bg-amber-100 text-amber-800 dark:bg-amber-900/30 dark:text-amber-300",
  regulatory: "bg-red-100 text-red-800 dark:bg-red-900/30 dark:text-red-300",
};

const SCOPE_HINT: Record<string, string> = {
  routine: "Reads, searches and drafts only. In use as soon as it is written.",
  consequential: "Can send, move, change or ingest things. Waits for the administrator's approval.",
  regulatory: "FDA, federal or ISO work. Suggests only, and waits for a signed review checklist.",
};

/** How much a skill can do, which decides who has to approve it. */
export function ScopeBadge({ scope, className }: { scope: string; className?: string }) {
  if (!scope) return null;
  return (
    <span
      title={SCOPE_HINT[scope]}
      className={cn(
        "inline-flex shrink-0 items-center rounded-full px-2 py-0.5 text-xs font-medium",
        SCOPE_STYLES[scope] ?? "bg-muted text-muted-foreground",
        className,
      )}
    >
      {scope}
    </span>
  );
}
