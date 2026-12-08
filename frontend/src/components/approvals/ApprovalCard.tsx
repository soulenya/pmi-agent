/**
 * Shared approval UI — used by the Waiting-for-you list (bell, page, Today),
 * inline cards in Inbox threads, and inline cards in Chat.
 * One implementation so approve/edit/reject behaves identically everywhere.
 */
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import {
  listPendingApprovals,
  listHubPendingApprovals,
  getPendingApprovalCount,
  getHubPendingApprovalCount,
  resolveApproval,
  editApproval,
  type ApprovalSource,
} from "@/api/chat";
import type { ApprovalIntent, AuditSelection } from "@/types/chat";
import {
  ShieldCheck,
  ShieldX,
  Clock,
  CheckCircle2,
  XCircle,
  AlertCircle,
  Pencil,
} from "lucide-react";
import { cn } from "@/lib/utils";
import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { HubBadge } from "@/components/HubBadge";
import { ScopeBadge } from "@/components/skills/ScopeBadge";
import { BRAND } from "@/lib/brand";

const G = BRAND.assistantName;
import { TruthAuditList, auditFiles, auditSelections, initialChoices } from "@/components/approvals/TruthAuditList";
import { useHubRemote } from "@/hooks/useAllWork";
import { pushApprovalOutcomeToast } from "@/stores/toastStore";

export const RISK_STYLES: Record<string, string> = {
  low: "bg-green-100 text-green-800 dark:bg-green-900/30 dark:text-green-300",
  medium: "bg-yellow-100 text-yellow-800 dark:bg-yellow-900/30 dark:text-yellow-300",
  high: "bg-orange-100 text-orange-800 dark:bg-orange-900/30 dark:text-orange-300",
  critical: "bg-red-100 text-red-800 dark:bg-red-900/30 dark:text-red-300",
};

export function pick(payload: Record<string, unknown>, keys: string[]): string | null {
  for (const k of keys) {
    const v = payload[k];
    if (typeof v === "string" && v.trim()) return v;
  }
  return null;
}

// Hub approvals are filed under ["approvals", …] so every surface that already
// refreshes approvals after a decision refreshes these with them.
const HUB_PENDING_KEY = ["approvals", "hub", "pending"] as const;
const HUB_COUNT_KEY = ["approvals", "hub", "count"] as const;

/** Poll the pending-approval count for badges (header drawer trigger, etc.). */
export function usePendingApprovalCount(): number {
  const hub = useHubRemote();
  const { data: count = 0 } = useQuery({
    queryKey: ["approvals", "count"],
    queryFn: getPendingApprovalCount,
    refetchInterval: 30_000,
  });
  // A hub that is down, or too old to answer here, adds nothing.
  const { data: onHub = 0 } = useQuery({
    queryKey: HUB_COUNT_KEY,
    queryFn: () => getHubPendingApprovalCount().catch(() => 0),
    enabled: hub,
    refetchInterval: 30_000,
    retry: false,
  });
  return count + (hub ? onHub : 0);
}

/**
 * Everything waiting on this person's decision: the approvals kept on this
 * computer and, from a desktop linked to a hub, the ones raised for their
 * account there (a skill to review, a suggested change to company truth).
 * Hub rows carry `source: "hub"` so the decision goes back to the hub. The hub
 * half is best-effort: unreachable, or a hub that refuses the path, means it
 * is simply absent. On the hub itself the first list already is the hub's.
 */
export function useAllPendingApprovals(refetchInterval = 30_000) {
  const hub = useHubRemote();
  const local = useQuery({
    queryKey: ["approvals", "pending"],
    queryFn: () => listPendingApprovals(),
    refetchInterval,
  });
  const remote = useQuery({
    queryKey: HUB_PENDING_KEY,
    queryFn: () => listHubPendingApprovals().catch(() => [] as ApprovalIntent[]),
    enabled: hub,
    refetchInterval,
    retry: false,
  });
  const approvals = useMemo<ApprovalIntent[]>(() => {
    const here = local.data ?? [];
    const there = hub ? remote.data ?? [] : [];
    if (!there.length) return here;
    const seen = new Set(here.map((a) => a.id));
    return [...here, ...there.filter((a) => !seen.has(a.id))].sort((a, b) =>
      b.created_at.localeCompare(a.created_at),
    );
  }, [local.data, remote.data, hub]);
  return { approvals, isLoading: local.isLoading };
}

/** Query pending approvals, optionally scoped to a conversation or Gmail thread. */
export function usePendingApprovals(params?: {
  conversation_id?: string;
  thread_id?: string;
  enabled?: boolean;
  refetchInterval?: number;
}) {
  const { enabled = true, refetchInterval = 30_000, ...filters } = params ?? {};
  return useQuery({
    queryKey: ["approvals", "pending", filters.conversation_id ?? null, filters.thread_id ?? null],
    queryFn: () => listPendingApprovals(filters),
    enabled,
    refetchInterval,
  });
}

/** Shared resolve mutation — invalidates every surface that shows approvals
 *  and raises a global "sent" confirmation toast (the resolved card usually
 *  unmounts immediately, so the outcome must outlive it). `source` says where
 *  the approval is kept; a hub one is decided on the hub. */
export function useResolveApproval() {
  const queryClient = useQueryClient();
  const mutation = useMutation({
    mutationFn: ({ id, approved, reason, correctedText, checklist, source, selections }: {
      id: string;
      approved: boolean;
      reason?: string;
      correctedText?: string;
      checklist?: Record<string, boolean>;
      source?: ApprovalSource;
      selections?: AuditSelection[];
    }) =>
      resolveApproval(
        id,
        { approved, rejection_reason: reason, corrected_text: correctedText, checklist, selections },
        source ?? "local",
      ),
    onSuccess: (result, { approved, source }) => {
      pushApprovalOutcomeToast(result, approved);
      queryClient.invalidateQueries({ queryKey: ["approvals"] });
      queryClient.invalidateQueries({ queryKey: ["email-drafts"] });
      queryClient.invalidateQueries({ queryKey: ["notifications"] });
      if (source === "hub") {
        queryClient.invalidateQueries({ queryKey: ["hub", "notifications"] });
      }
      if (result.intent_type === "refresh_document") {
        queryClient.invalidateQueries({ queryKey: ["documents"] });
      }
      if (result.intent_type === TRUTH_REVIEW) {
        queryClient.invalidateQueries({ queryKey: ["drive-edit-grants"] });
      }
      if (result.intent_type === SKILL_CHANGE) {
        queryClient.invalidateQueries({ queryKey: ["skills"] });
      }
    },
    onError: (error) => {
      // Someone else decided it first, or it is gone: stop showing it as waiting.
      const status = (error as { response?: { status?: number } })?.response?.status;
      if (status === 404 || status === 409) {
        queryClient.invalidateQueries({ queryKey: ["approvals"] });
      }
    },
  });
  return (
    id: string,
    approved: boolean,
    reason?: string,
    correctedText?: string,
    checklist?: Record<string, boolean>,
    source?: ApprovalSource,
    selections?: AuditSelection[],
  ) => mutation.mutateAsync({ id, approved, reason, correctedText, checklist, source, selections });
}

/** The owner's review of an edit Gerry made to a company-truth file. */
export const TRUTH_REVIEW = "truth_edit_review";
/** A new skill, or a change to one, that has to be approved before Gerry uses it. */
export const SKILL_CHANGE = "skill_change";
/** A change to a company-truth file that Gerry suggests because something contradicts it. */
export const TRUTH_PROPOSAL = "truth_proposal";
/** Everything an audit of company truth recommends, to be ticked, corrected and approved. */
export const TRUTH_AUDIT = "truth_audit";

/**
 * Decided on the card only, where what is being decided can be read (and, for
 * a regulatory skill, its checklist signed; for an audit, its changes ticked):
 * no one-tap buttons elsewhere.
 */
export function decidedOnCardOnly(intentType: string): boolean {
  return (
    intentType === TRUTH_REVIEW ||
    intentType === SKILL_CHANGE ||
    intentType === TRUTH_PROPOSAL ||
    intentType === TRUTH_AUDIT
  );
}

/** What kind of decision this is, for the small heading above the title. */
export function approvalTypeLabel(intentType: string): string {
  if (intentType === "refresh_document") return "Knowledge Base source changed";
  if (intentType === TRUTH_REVIEW) return "Company truth edited";
  if (intentType === SKILL_CHANGE) return "Skill for review";
  if (intentType === TRUTH_PROPOSAL) return "Company truth: suggested change";
  if (intentType === TRUTH_AUDIT) return "Company truth audit";
  return intentType.replace(/_/g, " ");
}

/** What the two buttons do, in the words of the thing being decided. */
export function approvalActionLabels(intentType: string): { approve: string; approving: string; reject: string } {
  if (intentType === "refresh_document") {
    return { approve: "Update from Drive", approving: "Updating…", reject: "Keep my copy" };
  }
  if (intentType === TRUTH_REVIEW) {
    return { approve: "Keep the change", approving: "Keeping…", reject: "Undo the change" };
  }
  if (intentType === SKILL_CHANGE) {
    return { approve: "Approve skill", approving: "Approving…", reject: "Reject" };
  }
  if (intentType === TRUTH_PROPOSAL) {
    return { approve: "Change company truth", approving: "Changing…", reject: "Leave it as it is" };
  }
  if (intentType === TRUTH_AUDIT) {
    return { approve: "Make the ticked changes", approving: "Changing…", reject: "Make no changes" };
  }
  return { approve: "Approve", approving: "Approving…", reject: "Reject" };
}

function rejectPlaceholder(intentType: string): string {
  if (intentType === TRUTH_REVIEW) {
    return "What is wrong with this change? Your reason is kept with the decision.";
  }
  if (intentType === SKILL_CHANGE) {
    return `Why should ${G} not use this? Your reason is shown if this skill is proposed again.`;
  }
  if (intentType === TRUTH_PROPOSAL) return "Why is company truth right as it is?";
  if (intentType === TRUTH_AUDIT) return "Why none of these? (optional) None of them will be suggested again.";
  return "Reason for rejection (optional)";
}

function strings(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((v): v is string => typeof v === "string" && v.trim() !== "") : [];
}

/** The review checklist a regulatory skill comes with; empty for any other approval. */
export function reviewChecklist(payload: Record<string, unknown>): { key: string; label: string }[] {
  const raw = payload.checklist;
  if (!Array.isArray(raw)) return [];
  return raw.flatMap((item) => {
    const { key, label } = (item ?? {}) as { key?: unknown; label?: unknown };
    return typeof key === "string" && key ? [{ key, label: typeof label === "string" && label ? label : key }] : [];
  });
}

/** The server's one-line reason for refusing a decision, if it gave one. */
function refusalText(error: unknown): string {
  const response = (error as { response?: { data?: { detail?: unknown } } })?.response;
  const detail = response?.data?.detail;
  if (typeof detail === "string" && detail) return detail;
  return response ? "That decision could not be saved. Try again." : "Could not reach the server. Try again.";
}

/** Lines that are in one version and not the other, in their own order. */
function changedLines(before: string, after: string): { removed: string[]; added: string[] } {
  const b = before.split(/\r?\n/);
  const a = after.split(/\r?\n/);
  const inBefore = new Set(b);
  const inAfter = new Set(a);
  return {
    removed: b.filter((line) => line.trim() && !inAfter.has(line)),
    added: a.filter((line) => line.trim() && !inBefore.has(line)),
  };
}

/** Friendly preview for an approval payload. Renders email intents as a
 *  readable To/Subject/Body card (preserving line breaks), a Drive change as
 *  what changed and where; falls back to formatted JSON for everything else. */
export function PayloadPreview({ intentType, payload }: {
  intentType: string;
  payload: Record<string, unknown>;
}) {
  if (intentType === "refresh_document") {
    const sourceName = pick(payload, ["source_name"]);
    const url = pick(payload, ["source_url"]);
    const by = pick(payload, ["modified_by"]);
    const when = pick(payload, ["source_modified"]);
    const status = pick(payload, ["sync_status"]);
    const docId = pick(payload, ["document_id"]);
    const whenText = when ? new Date(when).toLocaleString() : null;
    return (
      <div className="mb-3 rounded-lg border bg-muted/40 text-sm">
        <div className="flex gap-2 border-b px-3 py-2">
          <span className="w-16 shrink-0 font-medium text-muted-foreground">Source</span>
          <span className="min-w-0 break-all">
            {url ? (
              <a href={url} target="_blank" rel="noopener noreferrer" className="text-primary underline">
                {sourceName ?? "Open in Drive"} ↗
              </a>
            ) : (
              sourceName ?? "—"
            )}
          </span>
        </div>
        {(by || whenText) && status !== "deleted" && (
          <div className="flex gap-2 border-b px-3 py-2">
            <span className="w-16 shrink-0 font-medium text-muted-foreground">Changed</span>
            <span>
              {whenText}
              {by ? ` by ${by}` : ""}
            </span>
          </div>
        )}
        <div className="px-3 py-2.5 text-xs leading-relaxed text-muted-foreground">
          {status === "deleted"
            ? "The file is gone from Drive, so there is nothing to re-import. Keep my copy leaves the Knowledge Base as it is."
            : "Update from Drive replaces the Knowledge Base copy with the current file. Keep my copy leaves it as it is and stops this reminder."}
          {docId && (
            <>
              {" "}
              <Link to="/documents" className="text-primary underline">
                Open the Knowledge Base
              </Link>
            </>
          )}
        </div>
      </div>
    );
  }
  if (intentType === TRUTH_REVIEW) {
    const name = pick(payload, ["file_name"]);
    const url = pick(payload, ["file_url"]);
    const before = pick(payload, ["before"]) ?? "";
    const after = pick(payload, ["after"]) ?? "";
    const { removed, added } = changedLines(before, after);
    return (
      <div className="mb-3 rounded-lg border bg-muted/40 text-sm">
        <div className="flex gap-2 border-b px-3 py-2">
          <span className="w-16 shrink-0 font-medium text-muted-foreground">File</span>
          <span className="min-w-0 break-all">
            {url ? (
              <a href={url} target="_blank" rel="noopener noreferrer" className="text-primary underline">
                {name ?? "Open in Drive"} ↗
              </a>
            ) : (
              name ?? "—"
            )}
          </span>
        </div>
        {removed.length > 0 && (
          <div className="border-b px-3 py-2">
            <p className="mb-1 text-xs font-medium text-muted-foreground">Was</p>
            <div className="max-h-40 overflow-y-auto whitespace-pre-wrap rounded bg-red-50 px-2 py-1.5 text-xs leading-relaxed text-red-900 dark:bg-red-950/30 dark:text-red-200">
              {removed.join("\n")}
            </div>
          </div>
        )}
        {added.length > 0 && (
          <div className="border-b px-3 py-2">
            <p className="mb-1 text-xs font-medium text-muted-foreground">Now</p>
            <div className="max-h-40 overflow-y-auto whitespace-pre-wrap rounded bg-green-50 px-2 py-1.5 text-xs leading-relaxed text-green-900 dark:bg-green-950/30 dark:text-green-200">
              {added.join("\n")}
            </div>
          </div>
        )}
        <details className="border-b px-3 py-2 text-xs">
          <summary className="cursor-pointer text-muted-foreground">The whole file as it reads now</summary>
          <div className="mt-1.5 max-h-64 overflow-y-auto whitespace-pre-wrap leading-relaxed">{after}</div>
        </details>
        <div className="px-3 py-2.5 text-xs leading-relaxed text-muted-foreground">
          The change is already in Google Drive, and {G}&rsquo;s permission for this file has
          ended. Keep the change accepts it. Undo the change puts the file back, or takes your
          own wording, and asks you why.
        </div>
      </div>
    );
  }
  if (intentType === SKILL_CHANGE) {
    const title = pick(payload, ["title"]);
    const versionNo = typeof payload.version_no === "number" ? payload.version_no : null;
    const scope = pick(payload, ["scope"]) ?? "";
    const reviewScope = pick(payload, ["review_scope"]) ?? scope;
    const previousScope = pick(payload, ["previous_scope"]);
    const whenToUse = pick(payload, ["description"]);
    const why = pick(payload, ["change_reason"]);
    const basedOn = pick(payload, ["evidence"]);
    const tools = strings(payload.allowed_tools);
    const previousTools = new Set(strings(payload.previous_tools));
    const subjects = strings(payload.brain_refs);
    const body = pick(payload, ["body"]) ?? "";
    const previousBody = pick(payload, ["previous_body"]) ?? "";
    // An empty previous procedure means there is no version in use to compare with.
    const isChange = previousBody !== "";
    const { removed, added } = isChange ? changedLines(previousBody, body) : { removed: [], added: [] };
    const row = "flex gap-2 border-b px-3 py-2";
    const label = "w-24 shrink-0 font-medium text-muted-foreground";
    return (
      <div className="mb-3 rounded-lg border bg-muted/40 text-sm">
        <div className={row}>
          <span className={label}>Skill</span>
          <span className="min-w-0 break-words font-medium">
            {title ?? "Untitled skill"}
            {versionNo !== null && versionNo > 1 && (
              <span className="font-normal text-muted-foreground"> (version {versionNo})</span>
            )}
          </span>
        </div>
        <div className={row}>
          <span className={label}>Scope</span>
          <span className="flex min-w-0 flex-wrap items-center gap-2">
            <ScopeBadge scope={reviewScope} />
            {previousScope && previousScope !== scope && (
              <span className="text-xs text-muted-foreground">
                was {previousScope}, would be {scope}
              </span>
            )}
          </span>
        </div>
        {whenToUse && (
          <div className={row}>
            <span className={label}>When to use</span>
            <span className="min-w-0 whitespace-pre-wrap break-words">{whenToUse}</span>
          </div>
        )}
        {why && (
          <div className={row}>
            <span className={label}>Why</span>
            <span className="min-w-0 whitespace-pre-wrap break-words">{why}</span>
          </div>
        )}
        {basedOn && (
          <div className={row}>
            <span className={label}>Based on</span>
            <span className="min-w-0 whitespace-pre-wrap break-words">{basedOn}</span>
          </div>
        )}
        <div className={row}>
          <span className={label}>Tools</span>
          {tools.length === 0 ? (
            <span className="text-muted-foreground">None</span>
          ) : (
            <span className="flex min-w-0 flex-wrap gap-1.5">
              {tools.map((tool) => {
                const isNew = isChange && !previousTools.has(tool);
                return (
                  <span
                    key={tool}
                    className={cn(
                      "inline-flex items-center gap-1 rounded border px-1.5 py-0.5 font-mono text-xs",
                      isNew
                        ? "border-amber-400 bg-amber-50 text-amber-900 dark:border-amber-600 dark:bg-amber-950/30 dark:text-amber-200"
                        : "bg-background",
                    )}
                  >
                    {tool}
                    {isNew && <span className="font-sans text-[10px] font-semibold uppercase">new</span>}
                  </span>
                );
              })}
            </span>
          )}
        </div>
        {subjects.length > 0 && (
          <div className={row}>
            <span className={label}>Looks up</span>
            <span className="min-w-0 break-words">{subjects.join(", ")}</span>
          </div>
        )}
        {isChange ? (
          <>
            {removed.length > 0 && (
              <div className="border-b px-3 py-2">
                <p className="mb-1 text-xs font-medium text-muted-foreground">Was</p>
                <div className="max-h-40 overflow-y-auto whitespace-pre-wrap rounded bg-red-50 px-2 py-1.5 text-xs leading-relaxed text-red-900 dark:bg-red-950/30 dark:text-red-200">
                  {removed.join("\n")}
                </div>
              </div>
            )}
            {added.length > 0 && (
              <div className="border-b px-3 py-2">
                <p className="mb-1 text-xs font-medium text-muted-foreground">Now</p>
                <div className="max-h-40 overflow-y-auto whitespace-pre-wrap rounded bg-green-50 px-2 py-1.5 text-xs leading-relaxed text-green-900 dark:bg-green-950/30 dark:text-green-200">
                  {added.join("\n")}
                </div>
              </div>
            )}
            {removed.length === 0 && added.length === 0 && (
              <p className="border-b px-3 py-2 text-xs text-muted-foreground">
                The wording of the procedure is the same as the version in use.
              </p>
            )}
            <details className="px-3 py-2 text-xs">
              <summary className="cursor-pointer text-muted-foreground">The whole procedure as it would read</summary>
              <div className="mt-1.5 max-h-64 overflow-y-auto whitespace-pre-wrap leading-relaxed">{body}</div>
            </details>
          </>
        ) : (
          <div className="px-3 py-2">
            <p className="mb-1 text-xs font-medium text-muted-foreground">Procedure</p>
            <div className="max-h-64 overflow-y-auto whitespace-pre-wrap text-xs leading-relaxed">{body}</div>
          </div>
        )}
      </div>
    );
  }
  if (intentType === TRUTH_PROPOSAL) {
    const section = pick(payload, ["section_name"]);
    const url = pick(payload, ["file_url"]);
    const current = pick(payload, ["current_text"]);
    const proposed = pick(payload, ["proposed_text"]) ?? "";
    const why = pick(payload, ["reason"]);
    const raisedFor = pick(payload, ["raised_for"]);
    const evidence = (Array.isArray(payload.evidence) ? payload.evidence : []).flatMap((item) => {
      const e = (item ?? {}) as Record<string, unknown>;
      const entry = { source: pick(e, ["source"]), ref: pick(e, ["ref"]), quote: pick(e, ["quote"]) };
      return entry.source || entry.ref || entry.quote ? [entry] : [];
    });
    return (
      <div className="mb-3 rounded-lg border bg-muted/40 text-sm">
        <div className="flex gap-2 border-b px-3 py-2">
          <span className="w-16 shrink-0 font-medium text-muted-foreground">Section</span>
          <span className="min-w-0 break-words">
            {url ? (
              <a href={url} target="_blank" rel="noopener noreferrer" className="text-primary underline">
                {section ?? "Open in Drive"} ↗
              </a>
            ) : (
              section ?? "Company truth"
            )}
          </span>
        </div>
        <div className="border-b px-3 py-2">
          <p className="mb-1 text-xs font-medium text-muted-foreground">Says now</p>
          <div
            className={cn(
              "max-h-40 overflow-y-auto whitespace-pre-wrap rounded bg-red-50 px-2 py-1.5 text-xs leading-relaxed text-red-900 dark:bg-red-950/30 dark:text-red-200",
              !current && "italic",
            )}
          >
            {current ?? "Nothing: this adds a line"}
          </div>
        </div>
        <div className="border-b px-3 py-2">
          <p className="mb-1 text-xs font-medium text-muted-foreground">Would say</p>
          <div className="max-h-40 overflow-y-auto whitespace-pre-wrap rounded bg-green-50 px-2 py-1.5 text-xs leading-relaxed text-green-900 dark:bg-green-950/30 dark:text-green-200">
            {proposed}
          </div>
        </div>
        {why && (
          <div className="border-b px-3 py-2">
            <p className="mb-1 text-xs font-medium text-muted-foreground">Why</p>
            <p className="whitespace-pre-wrap break-words">{why}</p>
          </div>
        )}
        {evidence.length > 0 && (
          <div className="border-b px-3 py-2">
            <p className="mb-1 text-xs font-medium text-muted-foreground">Evidence</p>
            <ul className="space-y-2">
              {evidence.map((e, i) => (
                <li key={i} className="text-xs">
                  <p className="break-words">
                    {e.source && <span className="font-medium">{e.source}</span>}
                    {e.source && e.ref && " · "}
                    {e.ref &&
                      (/^https?:\/\//i.test(e.ref) ? (
                        <a href={e.ref} target="_blank" rel="noopener noreferrer" className="break-all text-primary underline">
                          {e.ref} ↗
                        </a>
                      ) : (
                        <span className="text-muted-foreground">{e.ref}</span>
                      ))}
                  </p>
                  {e.quote && (
                    <blockquote className="mt-1 whitespace-pre-wrap border-l-2 pl-2 leading-relaxed text-muted-foreground">
                      {e.quote}
                    </blockquote>
                  )}
                </li>
              ))}
            </ul>
          </div>
        )}
        <div className="px-3 py-2.5 text-xs leading-relaxed text-muted-foreground">
          {raisedFor && <>{G} noticed this while helping {raisedFor}. </>}
          Approving writes this change to the file in Google Drive and then asks you to keep or undo
          the result. A suggestion you turn down is remembered and not raised again.
        </div>
      </div>
    );
  }
  if (intentType === "send_email" || intentType === "send_message") {
    const to = pick(payload, ["recipient_email", "recipient", "to", "recipient_name"]);
    const subject = pick(payload, ["subject", "title"]);
    const body = pick(payload, ["body", "draft_body", "message", "content"]);
    if (body || subject || to) {
      return (
        <div className="mb-3 rounded-lg border bg-muted/40 text-sm">
          {to && (
            <div className="flex gap-2 border-b px-3 py-2">
              <span className="w-16 shrink-0 font-medium text-muted-foreground">To</span>
              <span className="break-all">{to}</span>
            </div>
          )}
          {subject && (
            <div className="flex gap-2 border-b px-3 py-2">
              <span className="w-16 shrink-0 font-medium text-muted-foreground">Subject</span>
              <span className="font-medium">{subject}</span>
            </div>
          )}
          {body && (
            <div className="whitespace-pre-wrap px-3 py-2.5 leading-relaxed">{body}</div>
          )}
        </div>
      );
    }
  }
  return (
    <pre className="mb-3 overflow-x-auto rounded-lg bg-muted p-3 text-xs">
      {JSON.stringify(payload, null, 2)}
    </pre>
  );
}

export function ApprovalCard({ intent, onResolve, compact = false }: {
  intent: ApprovalIntent;
  onResolve: (
    approved: boolean,
    reason?: string,
    correctedText?: string,
    checklist?: Record<string, boolean>,
    selections?: AuditSelection[],
  ) => Promise<ApprovalIntent>;
  /** Tighter paddings/body clamp for drawer + inline placements. */
  compact?: boolean;
}) {
  const queryClient = useQueryClient();
  const [rejectReason, setRejectReason] = useState("");
  const [showRejectBox, setShowRejectBox] = useState(false);
  const [executionResult, setExecutionResult] = useState<Record<string, unknown> | null>(null);
  const [resolving, setResolving] = useState(false);
  const [resolveError, setResolveError] = useState<string | null>(null);

  const isEmail = intent.intent_type === "send_email" || intent.intent_type === "send_message";
  const isTruthReview = intent.intent_type === TRUTH_REVIEW;
  const isSkill = intent.intent_type === SKILL_CHANGE;
  // An audit list: which changes are ticked, and the wording in each box.
  const isAudit = intent.intent_type === TRUTH_AUDIT;
  const audit = useMemo(() => (isAudit ? auditFiles(intent.intent_payload) : []), [isAudit, intent.intent_payload]);
  const [auditChoices, setAuditChoices] = useState(() => initialChoices(audit));
  const auditTicked = audit.reduce(
    (n, f) => n + f.items.filter((i) => auditChoices[i.proposal_id]?.selected).length,
    0,
  );
  const auditBlank = audit.some((f) =>
    f.items.some((i) => auditChoices[i.proposal_id]?.selected && !auditChoices[i.proposal_id].text.trim()),
  );
  // A regulatory skill comes with the checklist its reviewer signs.
  const checklist = isSkill ? reviewChecklist(intent.intent_payload) : [];
  const [ticked, setTicked] = useState<Record<string, boolean>>({});
  const checklistComplete = checklist.every((item) => ticked[item.key] === true);
  const signedChecklist = checklist.length
    ? Object.fromEntries(checklist.map((item) => [item.key, ticked[item.key] === true]))
    : undefined;
  const editedText = pick(intent.intent_payload, ["after"]) ?? "";
  const [ownWording, setOwnWording] = useState("");
  const hasOwnWording = isTruthReview && ownWording.trim() !== "" && ownWording !== editedText;
  const labels = approvalActionLabels(intent.intent_type);
  const [editing, setEditing] = useState(false);
  const [editTo, setEditTo] = useState("");
  const [editCc, setEditCc] = useState("");
  const [editSubject, setEditSubject] = useState("");
  const [editBody, setEditBody] = useState("");

  function startEdit() {
    const p = intent.intent_payload;
    setEditTo(pick(p, ["to", "recipient_email", "recipient"]) ?? "");
    setEditCc(pick(p, ["cc"]) ?? "");
    setEditSubject(pick(p, ["subject", "title"]) ?? "");
    setEditBody(pick(p, ["body", "draft_body", "message", "content"]) ?? "");
    setEditing(true);
  }

  const editMutation = useMutation({
    mutationFn: () =>
      editApproval(
        intent.id,
        {
          to: editTo.trim(),
          cc: editCc.trim(),
          subject: editSubject.trim(),
          body: editBody,
        },
        intent.source ?? "local",
      ),
    onSuccess: () => {
      setEditing(false);
      queryClient.invalidateQueries({ queryKey: ["approvals"] });
    },
  });

  const expiresAt = intent.expires_at ? new Date(intent.expires_at) : null;
  const isExpired = expiresAt !== null && expiresAt < new Date();

  const handleResolve = async (approved: boolean, reason?: string, correctedText?: string) => {
    setResolving(true);
    setResolveError(null);
    try {
      const result = await onResolve(
        approved,
        reason,
        correctedText,
        signedChecklist,
        isAudit && approved ? auditSelections(audit, auditChoices) : undefined,
      );
      if (result.execution_result) {
        setExecutionResult(result.execution_result);
      }
      setShowRejectBox(false);
    } catch (error) {
      // The server refused (not this person's to decide, a checklist item
      // missing, already decided). Say why here, and keep what was typed.
      setResolveError(refusalText(error));
    } finally {
      setResolving(false);
    }
  };

  return (
    <div className={cn("rounded-xl border bg-card shadow-sm", compact ? "p-4" : "p-5")}>
      {/* Header */}
      <div className="mb-3 flex items-start justify-between gap-4">
        <div>
          <span className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-muted-foreground">
            {approvalTypeLabel(intent.intent_type)}
            {intent.source === "hub" && <HubBadge source="hub" className="font-normal normal-case tracking-normal" />}
          </span>
          <p className="mt-0.5 font-medium">{intent.intent_title}</p>
          {intent.intent_description && (
            <p className="mt-0.5 text-sm text-muted-foreground">{intent.intent_description}</p>
          )}
        </div>
        <span
          className={cn(
            "shrink-0 rounded-full px-2.5 py-0.5 text-xs font-medium",
            RISK_STYLES[intent.risk_level] ?? RISK_STYLES.medium,
          )}
        >
          {intent.risk_level} risk
        </span>
      </div>

      {/* Payload preview / editor */}
      {editing ? (
        <div className="mb-3 space-y-2 rounded-lg border bg-muted/40 p-3">
          <label className="block text-xs font-medium text-muted-foreground">
            To
            <input
              value={editTo}
              onChange={(e) => setEditTo(e.target.value)}
              className="mt-1 w-full rounded-md border bg-background px-2 py-1.5 text-sm outline-none focus:ring-2 focus:ring-ring"
            />
          </label>
          <label className="block text-xs font-medium text-muted-foreground">
            Cc
            <input
              value={editCc}
              onChange={(e) => setEditCc(e.target.value)}
              placeholder="Comma-separated (optional)"
              className="mt-1 w-full rounded-md border bg-background px-2 py-1.5 text-sm outline-none focus:ring-2 focus:ring-ring"
            />
          </label>
          <label className="block text-xs font-medium text-muted-foreground">
            Subject
            <input
              value={editSubject}
              onChange={(e) => setEditSubject(e.target.value)}
              className="mt-1 w-full rounded-md border bg-background px-2 py-1.5 text-sm outline-none focus:ring-2 focus:ring-ring"
            />
          </label>
          <label className="block text-xs font-medium text-muted-foreground">
            Body
            <textarea
              value={editBody}
              onChange={(e) => setEditBody(e.target.value)}
              rows={compact ? 6 : 8}
              className="mt-1 w-full resize-y rounded-md border bg-background px-2 py-1.5 text-sm leading-relaxed outline-none focus:ring-2 focus:ring-ring"
            />
          </label>
          {editMutation.isError && (
            <p className="text-xs text-destructive">Couldn’t save changes. Please try again.</p>
          )}
          <div className="flex gap-2 pt-1">
            <button
              onClick={() => editMutation.mutate()}
              disabled={editMutation.isPending || !editTo.trim() || !editSubject.trim()}
              className="rounded-md bg-primary px-3 py-1.5 text-sm font-medium text-primary-foreground hover:opacity-90 disabled:opacity-50"
            >
              {editMutation.isPending ? "Saving…" : "Save changes"}
            </button>
            <button
              onClick={() => setEditing(false)}
              className="rounded-md border px-3 py-1.5 text-sm"
            >
              Cancel
            </button>
          </div>
        </div>
      ) : isAudit ? (
        <TruthAuditList
          payload={intent.intent_payload}
          files={audit}
          choices={auditChoices}
          onChange={setAuditChoices}
          disabled={resolving || intent.status !== "pending" || executionResult !== null}
        />
      ) : (
        Object.keys(intent.intent_payload).length > 0 && (
          <PayloadPreview intentType={intent.intent_type} payload={intent.intent_payload} />
        )
      )}

      {/* Expiry */}
      {expiresAt && (
        <div className="mb-4 flex items-center gap-1.5 text-xs text-muted-foreground">
          <Clock className="h-3.5 w-3.5" />
          {isExpired ? (
            <span className="text-destructive">Expired</span>
          ) : (
            <span>Expires {expiresAt.toLocaleString()}</span>
          )}
        </div>
      )}

      {/* Execution result (shown after approval) */}
      {executionResult && (
        <div className={cn(
          "mb-4 rounded-md border px-3 py-2.5 text-xs space-y-1",
          executionResult.status === "executed"
            ? "border-green-300 bg-green-50 dark:bg-green-950/30 dark:border-green-700"
            : executionResult.status === "error"
            ? "border-destructive/30 bg-destructive/10"
            : "border-muted bg-muted/50"
        )}>
          <p className={cn(
            "flex items-center gap-1.5 font-semibold",
            executionResult.status === "executed" ? "text-green-700 dark:text-green-400"
              : executionResult.status === "error" ? "text-destructive"
              : "text-muted-foreground"
          )}>
            {executionResult.status === "executed"
              ? <><CheckCircle2 className="h-3.5 w-3.5" /> Action executed successfully</>
              : executionResult.status === "error"
              ? <><XCircle className="h-3.5 w-3.5" /> {decidedOnCardOnly(intent.intent_type) ? "It could not be completed" : "Execution failed—action was still approved"}</>
              : <><AlertCircle className="h-3.5 w-3.5" /> {String(executionResult.detail ?? "No automated action")}</>}
          </p>
          {executionResult.status === "error" && executionResult.detail != null && (
            <p className="text-destructive/80 text-xs">{String(executionResult.detail)}</p>
          )}
          {executionResult.status === "executed" && executionResult.detail != null && (
            <p className="text-green-600/80">{String(executionResult.detail)}</p>
          )}
          {executionResult.status === "executed" && executionResult.message_id != null && (
            <p className="text-green-600/80">Message ID: {String(executionResult.message_id)}</p>
          )}
          {executionResult.status === "executed" && executionResult.url != null && (
            <a href={String(executionResult.url)} target="_blank" rel="noopener noreferrer"
               className="text-primary underline">
              {String(executionResult.action ?? "").startsWith("odoo:") ? "Open in Odoo ↗" : "Open in Google ↗"}
            </a>
          )}
        </div>
      )}

      {/* Actions */}
      {!isExpired && intent.status === "pending" && (
        <>
          {checklist.length > 0 && (
            <fieldset className="mb-3 space-y-1.5 rounded-lg border px-3 py-2.5">
              <legend className="px-1 text-xs font-medium text-muted-foreground">Review checklist</legend>
              {checklist.map((item) => (
                <label key={item.key} className="flex cursor-pointer items-start gap-2 text-sm">
                  <input
                    type="checkbox"
                    checked={ticked[item.key] === true}
                    disabled={resolving}
                    onChange={(e) => setTicked((t) => ({ ...t, [item.key]: e.target.checked }))}
                    className="mt-0.5 h-4 w-4 shrink-0 accent-primary"
                  />
                  <span>{item.label}</span>
                </label>
              ))}
              <p className="pt-1 text-xs text-muted-foreground">
                A regulatory skill needs every item confirmed by the administrator or a designated
                quality reviewer.
              </p>
            </fieldset>
          )}
          {resolveError && (
            <p
              role="alert"
              className="mb-3 rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-xs text-destructive"
            >
              {resolveError}
            </p>
          )}
          {showRejectBox ? (
            <div className="space-y-2">
              <textarea
                value={rejectReason}
                onChange={(e) => setRejectReason(e.target.value)}
                placeholder={rejectPlaceholder(intent.intent_type)}
                rows={decidedOnCardOnly(intent.intent_type) ? 3 : 2}
                className="w-full resize-none rounded-md border bg-background px-3 py-2 text-sm outline-none focus:ring-2 focus:ring-ring"
              />
              {isTruthReview && (
                <label className="block text-xs font-medium text-muted-foreground">
                  What the file should say. Leave it as it is to put back what was there before
                  the edit; change it to save your own wording instead.
                  <textarea
                    value={ownWording}
                    onChange={(e) => setOwnWording(e.target.value)}
                    rows={compact ? 8 : 12}
                    className="mt-1 w-full resize-y rounded-md border bg-background px-3 py-2 font-mono text-xs leading-relaxed text-foreground outline-none focus:ring-2 focus:ring-ring"
                  />
                </label>
              )}
              <div className="flex gap-2">
                <button
                  disabled={resolving || (isTruthReview && !rejectReason.trim())}
                  onClick={() =>
                    handleResolve(false, rejectReason || undefined, hasOwnWording ? ownWording : undefined)
                  }
                  className="flex items-center gap-1.5 rounded-md bg-destructive px-3 py-1.5 text-sm font-medium text-destructive-foreground disabled:opacity-50"
                >
                  <ShieldX className="h-4 w-4" />
                  {hasOwnWording ? "Save my wording" : `Confirm ${labels.reject.toLowerCase()}`}
                </button>
                <button
                  onClick={() => setShowRejectBox(false)}
                  className="rounded-md border px-3 py-1.5 text-sm"
                >
                  Cancel
                </button>
              </div>
            </div>
          ) : (
            <div className="flex gap-2">
              <button
                disabled={resolving || !checklistComplete || (isAudit && (auditTicked === 0 || auditBlank))}
                title={
                  !checklistComplete
                    ? "Confirm every item of the review checklist first."
                    : isAudit && auditTicked === 0
                      ? "Tick the changes to make first."
                      : isAudit && auditBlank
                        ? "A ticked change has no wording. Fill it in or untick it."
                        : undefined
                }
                onClick={() => handleResolve(true)}
                className="flex items-center gap-1.5 rounded-md bg-primary px-4 py-1.5 text-sm font-medium text-primary-foreground hover:opacity-90 disabled:opacity-50"
              >
                <ShieldCheck className="h-4 w-4" />
                {resolving
                  ? labels.approving
                  : isAudit && auditTicked > 0
                    ? `Make ${auditTicked} ticked change${auditTicked === 1 ? "" : "s"}`
                    : labels.approve}
              </button>
              {isEmail && !editing && (
                <button
                  disabled={resolving}
                  onClick={startEdit}
                  className="flex items-center gap-1.5 rounded-md border px-4 py-1.5 text-sm font-medium hover:bg-muted disabled:opacity-50"
                >
                  <Pencil className="h-4 w-4" />
                  Edit
                </button>
              )}
              <button
                disabled={resolving}
                onClick={() => {
                  if (isTruthReview) setOwnWording(editedText);
                  setShowRejectBox(true);
                }}
                className="flex items-center gap-1.5 rounded-md border px-4 py-1.5 text-sm font-medium text-destructive hover:bg-destructive/10 disabled:opacity-50"
              >
                <ShieldX className="h-4 w-4" />
                {labels.reject}
              </button>
            </div>
          )}
        </>
      )}
    </div>
  );
}
