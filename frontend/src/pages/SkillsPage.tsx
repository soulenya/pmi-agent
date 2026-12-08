/**
 * Learned skills: the procedures Gerry follows for jobs that come up again.
 * The list on the left, the skill you click opened beside it with the version
 * in use and every version before it. Anyone may read; the administrator
 * edits, rolls back and retires. A version Gerry proposes is approved in
 * "Waiting for you", not here.
 */
import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import axios from "axios";
import { Link } from "react-router-dom";
import { Archive, Check, ChevronDown, ChevronRight, Clock, Minus, Pencil, RotateCcw, Search, X } from "lucide-react";

import { SKILLS_ON_HUB, editSkill, getSkill, getSkillsMeta, listSkills, retireSkill, rollbackSkill } from "@/api/skills";
import type { Skill, SkillChecklistItem, SkillDetail, SkillStatus, SkillVersion, SkillVersionState } from "@/api/skills";
import { ScopeBadge } from "@/components/skills/ScopeBadge";
import { useHubStatus } from "@/hooks/useAllWork";
import { BRAND } from "@/lib/brand";
import { cn } from "@/lib/utils";

const G = BRAND.assistantName;

const STATUS_LABEL: Record<SkillStatus | "", string> = { "": "All", approved: "Approved", draft: "Draft", retired: "Retired" };

const STATE_LABEL: Record<SkillVersionState, string> = {
  pending: "Waiting for review",
  active: "In use",
  superseded: "Replaced",
  rejected: "Rejected",
};

const STATE_STYLE: Record<SkillVersionState, string> = {
  pending: "bg-amber-100 text-amber-800 dark:bg-amber-900/30 dark:text-amber-300",
  active: "bg-green-100 text-green-800 dark:bg-green-900/30 dark:text-green-300",
  superseded: "bg-muted text-muted-foreground",
  rejected: "bg-red-100 text-red-800 dark:bg-red-900/30 dark:text-red-300",
};

function errorText(err: unknown, fallback: string): string {
  if (axios.isAxiosError(err)) {
    const detail = err.response?.data?.detail;
    if (typeof detail === "string") return detail;
    if (!err.response) return "Could not reach the server.";
  }
  return fallback;
}

function day(iso: string | null): string {
  return iso ? new Date(iso).toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" }) : "";
}

/** Says so once a skill is within 30 days of being retired for lack of use. */
function retiresSoon(skill: Pick<Skill, "status" | "retires_on">): string {
  if (skill.status !== "approved" || !skill.retires_on) return "";
  const days = Math.ceil((new Date(skill.retires_on).getTime() - Date.now()) / 86_400_000);
  return days <= 30 ? `Retires ${day(skill.retires_on)} if not used` : "";
}

function times(n: number): string {
  return n === 0 ? "not used yet" : `used ${n} time${n === 1 ? "" : "s"}`;
}

/** "a, b , ,c" as ["a", "b", "c"], each name once. */
function commaList(text: string): string[] {
  return [...new Set(text.split(",").map((s) => s.trim()).filter(Boolean))];
}

/** The version Gerry follows now, if the skill has one in use. */
function versionInUse(skill: SkillDetail): SkillVersion | undefined {
  return skill.versions.find((v) => v.id === skill.active_version_id) ?? skill.versions.find((v) => v.state === "active");
}

function writtenBy(v: SkillVersion): string {
  if (v.author_kind === "agent") return v.author ? `${G}, for ${v.author}` : G;
  return v.author || "Not recorded";
}

function PendingMark() {
  return (
    <span className="inline-flex shrink-0 items-center gap-1 text-xs font-medium text-amber-700 dark:text-amber-400">
      <Clock className="h-3 w-3" /> waiting for review
    </span>
  );
}

export function SkillsPage() {
  const hub = useHubStatus();
  // The store is on the hub: this app is the hub, or a desktop signed in to it.
  // A brand with no hub keeps the store on the install, so there is nothing to connect to.
  const reachable = !SKILLS_ON_HUB || hub.data?.here === true || hub.data?.connected === true;

  const [status, setStatus] = useState<SkillStatus | "">("");
  const [typed, setTyped] = useState("");
  const [q, setQ] = useState("");
  const [openId, setOpenId] = useState<string | null>(null);

  useEffect(() => {
    const t = setTimeout(() => setQ(typed.trim()), 300);
    return () => clearTimeout(t);
  }, [typed]);

  const meta = useQuery({ queryKey: ["skills", "meta"], queryFn: getSkillsMeta, enabled: reachable, staleTime: 60_000 });
  const skills = useQuery({
    queryKey: ["skills", "list", status, q],
    queryFn: () => listSkills({ status: status || undefined, q: q || undefined }),
    enabled: reachable,
  });

  if (SKILLS_ON_HUB && hub.isLoading) return <p className="text-sm text-muted-foreground">Loading…</p>;
  if (!reachable) {
    return (
      <div className="max-w-xl rounded-lg border p-5 text-sm">
        <p className="font-medium">Skills are kept on the hub.</p>
        <p className="mt-1 text-muted-foreground">
          Connect this computer to the hub under Settings → Connections, and the company&apos;s skills appear here.
        </p>
      </div>
    );
  }

  const canManage = meta.data?.can_manage === true;
  // With nothing written down yet there is nothing to open, so the explanation gets the whole width.
  const hasList = !skills.isSuccess || skills.data.length > 0 || q !== "" || status !== "";

  return (
    <div className="flex h-full flex-col gap-3">
      <div className="flex flex-wrap items-center gap-2">
        <h1 className="mr-auto text-xl font-semibold">Skills</h1>
        <div className="relative">
          <Search className="pointer-events-none absolute left-2 top-2.5 h-4 w-4 text-muted-foreground" />
          <input
            value={typed}
            onChange={(e) => setTyped(e.target.value)}
            placeholder="Search skills"
            aria-label="Search skills"
            className="w-56 rounded-md border bg-background py-2 pl-8 pr-3 text-sm"
          />
        </div>
        <select
          value={status}
          onChange={(e) => setStatus(e.target.value as SkillStatus | "")}
          aria-label="Status"
          className="rounded-md border bg-background px-2 py-2 text-sm"
        >
          {(["", "approved", "draft", "retired"] as const).map((s) => (
            <option key={s} value={s}>
              {STATUS_LABEL[s]}
            </option>
          ))}
        </select>
      </div>
      {meta.data && !canManage && (
        <p className="text-sm text-muted-foreground">
          Only the administrator edits, rolls back or retires skills. Changes proposed by {G} are approved in{" "}
          <Link to="/waiting?tab=approvals" className="text-primary underline">
            Waiting for you
          </Link>
          .
        </p>
      )}

      <div className="flex min-h-0 flex-1 gap-4">
        <div
          className={cn(
            "min-w-0 overflow-y-auto rounded-lg border",
            openId ? "hidden lg:block lg:w-[24rem] lg:shrink-0" : hasList ? "flex-1 lg:w-[24rem] lg:flex-none" : "flex-1",
          )}
        >
          {skills.isLoading ? (
            <p className="p-4 text-sm text-muted-foreground">Loading…</p>
          ) : skills.isError ? (
            <p className="p-4 text-sm text-destructive">{errorText(skills.error, "Could not load the skills.")}</p>
          ) : !skills.data?.length ? (
            <p className="p-4 text-sm text-muted-foreground">
              {q
                ? `Nothing matches "${q}".`
                : status
                  ? `No ${STATUS_LABEL[status].toLowerCase()} skills.`
                  : `No skills yet. ${G} writes a skill down after a job of several steps that is likely to come up again. A skill that only reads and drafts is in use at once; anything else waits for approval.`}
            </p>
          ) : (
            <ul className="divide-y">
              {skills.data.map((skill) => (
                <SkillRow key={skill.id} skill={skill} active={skill.id === openId} onOpen={() => setOpenId(skill.id)} />
              ))}
            </ul>
          )}
        </div>
        {openId ? (
          <SkillPanel
            key={openId}
            id={openId}
            canManage={canManage}
            checklist={meta.data?.checklist ?? []}
            onClose={() => setOpenId(null)}
          />
        ) : (
          hasList && (
            <div className="hidden flex-1 items-center justify-center rounded-lg border text-sm text-muted-foreground lg:flex">
              Choose a skill to read it.
            </div>
          )
        )}
      </div>
    </div>
  );
}

function SkillRow({ skill, active, onOpen }: { skill: Skill; active: boolean; onOpen: () => void }) {
  return (
    <li>
      <button onClick={onOpen} className={cn("block w-full px-4 py-3 text-left hover:bg-accent", active && "bg-accent")}>
        <span className="flex items-start gap-2">
          <span className="min-w-0 flex-1 truncate text-sm font-medium">{skill.title}</span>
          <ScopeBadge scope={skill.scope} />
        </span>
        <span className="mt-0.5 line-clamp-2 text-xs text-muted-foreground">{skill.description}</span>
        <span className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-xs text-muted-foreground">
          <span className={skill.status === "retired" ? "" : "font-medium text-foreground"}>{STATUS_LABEL[skill.status]}</span>
          <span>· {times(skill.use_count)}</span>
          {retiresSoon(skill) && <span className="text-amber-700 dark:text-amber-400">· {retiresSoon(skill)}</span>}
          {skill.has_pending_version && <PendingMark />}
        </span>
      </button>
    </li>
  );
}

type Action = { kind: "edit" } | { kind: "retire" } | { kind: "rollback"; versionNo: number } | null;

function SkillPanel({
  id,
  canManage,
  checklist,
  onClose,
}: {
  id: string;
  canManage: boolean;
  checklist: SkillChecklistItem[];
  onClose: () => void;
}) {
  const qc = useQueryClient();
  const key = ["skills", "detail", id];
  const skill = useQuery({ queryKey: key, queryFn: () => getSkill(id) });
  const [action, setAction] = useState<Action>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const start = (next: Action) => {
    setAction(next);
    setError(null);
    setNotice(null);
  };
  const done = (data: SkillDetail, said: string) => {
    qc.setQueryData(key, data);
    void qc.invalidateQueries({ queryKey: ["skills", "list"] });
    // Editing a regulatory skill raises a review; retiring one withdraws any that was waiting.
    void qc.invalidateQueries({ queryKey: ["approvals"] });
    setAction(null);
    setError(null);
    setNotice(said);
  };

  const rollback = useMutation({
    mutationFn: (v: { versionNo: number; reason: string }) => rollbackSkill(id, v.versionNo, v.reason),
    onSuccess: (data, v) => done(data, `Version ${v.versionNo} is in use again.`),
    onError: (e) => setError(errorText(e, "Could not roll the skill back.")),
  });
  const retire = useMutation({
    mutationFn: (reason: string) => retireSkill(id, reason),
    onSuccess: (data) => done(data, `This skill is retired. ${G} no longer uses it.`),
    onError: (e) => setError(errorText(e, "Could not retire the skill.")),
  });

  const data = skill.data;
  const inUse = data ? versionInUse(data) : undefined;
  // What the page reads from: the version in use, or the newest when none is.
  const shown = inUse ?? data?.versions[0];

  return (
    <aside className="flex min-w-0 flex-1 flex-col overflow-hidden rounded-lg border" aria-label="Skill">
      <div className="flex items-center gap-2 border-b px-4 py-3">
        <h2 className="min-w-0 flex-1 truncate text-sm font-semibold">{data?.title ?? "Skill"}</h2>
        {data && canManage && action?.kind !== "edit" && (
          <>
            <button
              onClick={() => start({ kind: "edit" })}
              className="inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1.5 text-xs hover:bg-accent"
            >
              <Pencil className="h-3.5 w-3.5" /> Edit
            </button>
            {data.status !== "retired" && (
              <button
                onClick={() => start({ kind: "retire" })}
                className="inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1.5 text-xs text-destructive hover:bg-destructive/10"
              >
                <Archive className="h-3.5 w-3.5" /> Retire
              </button>
            )}
          </>
        )}
        <button onClick={onClose} className="rounded-md p-1 hover:bg-accent" aria-label="Close">
          <X className="h-4 w-4" />
        </button>
      </div>
      {!data ? (
        <p className="p-4 text-sm text-muted-foreground">
          {skill.isError ? errorText(skill.error, "Could not load this skill.") : "Loading…"}
        </p>
      ) : action?.kind === "edit" ? (
        <EditForm
          id={id}
          from={shown}
          newestNo={data.versions[0]?.version_no ?? 0}
          onCancel={() => start(null)}
          onSaved={done}
        />
      ) : (
        <div className="space-y-4 overflow-y-auto p-4 text-sm">
          {notice && (
            <p className="rounded-md border bg-muted/50 px-3 py-2 text-sm" role="status">
              {notice}
            </p>
          )}
          {action?.kind === "retire" && (
            <ReasonBox
              title={`Retire this skill? ${G} stops using it. Its history stays.`}
              placeholder="Why is it being retired?"
              confirm="Retire skill"
              destructive
              busy={retire.isPending}
              error={error}
              onCancel={() => start(null)}
              onConfirm={(reason) => retire.mutate(reason)}
            />
          )}

          <div className="flex flex-wrap items-center gap-2">
            <ScopeBadge scope={data.scope} />
            <span className="rounded-full border px-2 py-0.5 text-xs">{STATUS_LABEL[data.status]}</span>
            {data.has_pending_version && <PendingMark />}
            <span className="ml-auto text-xs text-muted-foreground">
              {times(data.use_count)}
              {data.last_used_at ? `, last on ${day(data.last_used_at)}` : ""}
            </span>
          </div>

          <dl className="grid grid-cols-[7rem_1fr] gap-x-3 gap-y-2">
            <dt className="text-xs text-muted-foreground">When to use</dt>
            <dd className="whitespace-pre-wrap break-words">{data.description}</dd>
            <dt className="text-xs text-muted-foreground">Came from</dt>
            <dd>
              {data.origin_agent ? `${G} (${data.origin_agent})` : "Not recorded"}
              {data.created_at ? `, created ${day(data.created_at)}` : ""}
              {data.retired_at ? `, retired ${day(data.retired_at)}` : ""}
            </dd>
            {data.status === "retired" && data.retire_note && (
              <>
                <dt className="text-xs text-muted-foreground">Why retired</dt>
                <dd className="whitespace-pre-wrap break-words">
                  {data.retire_note}
                  {canManage ? " Put a version back in use below to bring it back." : ""}
                </dd>
              </>
            )}
            {retiresSoon(data) && (
              <>
                <dt className="text-xs text-muted-foreground">Unused</dt>
                <dd>{retiresSoon(data)}. Skills nobody follows for 90 days are retired; the history stays.</dd>
              </>
            )}
            <dt className="text-xs text-muted-foreground">Tools it may use</dt>
            <dd>
              <Names names={shown?.allowed_tools ?? []} none="None" mono />
            </dd>
            <dt className="text-xs text-muted-foreground">Looks up</dt>
            <dd>
              <Names names={shown?.brain_refs ?? []} none="Nothing in the company brain" />
            </dd>
          </dl>

          <div>
            <p className="mb-1 text-xs font-semibold uppercase tracking-wide text-muted-foreground">
              {inUse
                ? `Procedure in use (version ${inUse.version_no})`
                : shown
                  ? `Procedure, not in use (version ${shown.version_no}, ${STATE_LABEL[shown.state].toLowerCase()})`
                  : "Procedure"}
            </p>
            <div className="whitespace-pre-wrap break-words rounded-md border bg-muted/40 px-3 py-2.5 leading-relaxed">
              {shown?.body || "Nothing written yet."}
            </div>
          </div>

          <div>
            <p className="mb-1 text-xs font-semibold uppercase tracking-wide text-muted-foreground">Version history</p>
            <ul className="space-y-2">
              {data.versions.map((v) => (
                <VersionRow
                  key={v.id}
                  version={v}
                  checklist={checklist}
                  retired={data.status === "retired"}
                  // A retired skill comes back by putting the version it had, or an earlier one, in use.
                  canRollBack={canManage && (v.state === "superseded" || (v.state === "active" && data.status === "retired"))}
                  rollingBack={action?.kind === "rollback" && action.versionNo === v.version_no}
                  busy={rollback.isPending}
                  error={error}
                  onStart={() => start({ kind: "rollback", versionNo: v.version_no })}
                  onCancel={() => start(null)}
                  onConfirm={(reason) => rollback.mutate({ versionNo: v.version_no, reason })}
                />
              ))}
            </ul>
          </div>
        </div>
      )}
    </aside>
  );
}

function Names({ names, none, mono }: { names: string[]; none: string; mono?: boolean }) {
  if (!names.length) return <span className="text-muted-foreground">{none}</span>;
  return (
    <span className="flex flex-wrap gap-1.5">
      {names.map((n) => (
        <span key={n} className={cn("rounded border bg-background px-1.5 py-0.5 text-xs", mono && "font-mono")}>
          {n}
        </span>
      ))}
    </span>
  );
}

/** A reason and a confirm, for the two actions that change what Gerry follows. */
function ReasonBox({
  title,
  placeholder,
  confirm,
  destructive,
  busy,
  error,
  onCancel,
  onConfirm,
}: {
  title: string;
  placeholder: string;
  confirm: string;
  destructive?: boolean;
  busy: boolean;
  error: string | null;
  onCancel: () => void;
  onConfirm: (reason: string) => void;
}) {
  const [reason, setReason] = useState("");
  return (
    <div className="space-y-2 rounded-md border px-3 py-2.5">
      <p className="text-sm">{title}</p>
      <textarea
        rows={2}
        autoFocus
        value={reason}
        onChange={(e) => setReason(e.target.value)}
        placeholder={placeholder}
        aria-label="Reason"
        className="w-full rounded-md border bg-background px-2 py-1.5 text-sm"
      />
      <p className="text-xs text-muted-foreground">The reason is kept in the audit trail.</p>
      {error && <p className="text-xs text-destructive" role="alert">{error}</p>}
      <div className="flex gap-2">
        <button
          onClick={() => onConfirm(reason.trim())}
          disabled={busy || !reason.trim()}
          className={cn(
            "rounded-md px-3 py-1.5 text-sm font-medium disabled:opacity-60",
            destructive
              ? "bg-destructive text-destructive-foreground hover:bg-destructive/90"
              : "bg-primary text-primary-foreground hover:bg-primary/90",
          )}
        >
          {confirm}
        </button>
        <button onClick={onCancel} className="rounded-md border px-3 py-1.5 text-sm hover:bg-accent">
          Cancel
        </button>
      </div>
    </div>
  );
}

function VersionRow({
  version: v,
  checklist,
  retired,
  canRollBack,
  rollingBack,
  busy,
  error,
  onStart,
  onCancel,
  onConfirm,
}: {
  version: SkillVersion;
  checklist: SkillChecklistItem[];
  /** The skill is retired: nothing is in use, and putting a version back brings it back. */
  retired: boolean;
  canRollBack: boolean;
  rollingBack: boolean;
  busy: boolean;
  error: string | null;
  onStart: () => void;
  onCancel: () => void;
  onConfirm: (reason: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const decided = v.decided_by_name
    ? `Decided by ${v.decided_by_name}${v.decided_at ? ` on ${day(v.decided_at)}` : ""}`
    : v.decided_at
      ? v.state === "active" || v.state === "superseded"
        ? `Went into use on ${day(v.decided_at)} without a review`
        : `Decided on ${day(v.decided_at)}`
      : "";
  return (
    <li className="rounded-md border px-3 py-2.5">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium">Version {v.version_no}</span>
        <span className={cn("rounded-full px-2 py-0.5 text-xs font-medium", STATE_STYLE[v.state] ?? "bg-muted text-muted-foreground")}>
          {retired && v.state === "active" ? "Was in use" : (STATE_LABEL[v.state] ?? v.state)}
        </span>
        <ScopeBadge scope={v.scope} />
        <span className="ml-auto text-xs text-muted-foreground">
          {writtenBy(v)}
          {v.created_at ? `, ${day(v.created_at)}` : ""}
        </span>
      </div>
      <dl className="mt-1.5 space-y-1 text-xs">
        {v.change_reason && (
          <div>
            <dt className="inline text-muted-foreground">Why: </dt>
            <dd className="inline whitespace-pre-wrap break-words">{v.change_reason}</dd>
          </div>
        )}
        {v.evidence && (
          <div>
            <dt className="inline text-muted-foreground">Based on: </dt>
            <dd className="inline whitespace-pre-wrap break-words">{v.evidence}</dd>
          </div>
        )}
        {decided && <div className="text-muted-foreground">{decided}</div>}
        {v.decision_note && (
          <div>
            <dt className="inline text-muted-foreground">Decision note: </dt>
            <dd className="inline whitespace-pre-wrap break-words">{v.decision_note}</dd>
          </div>
        )}
      </dl>
      {v.reviews.map((r, i) => (
        <div key={i} className="mt-2 rounded border bg-muted/40 px-2.5 py-2 text-xs">
          <p>
            <span className="font-medium">Signed review: {r.decision}</span>
            <span className="text-muted-foreground">
              {r.reviewer ? `, ${r.reviewer}` : ""}
              {r.signed_at ? `, ${day(r.signed_at)}` : ""}
            </span>
          </p>
          <ReviewChecklist stored={r.checklist ?? {}} labels={checklist} />
          {r.note && <p className="mt-1 whitespace-pre-wrap break-words text-muted-foreground">Note: {r.note}</p>}
        </div>
      ))}
      <div className="mt-2 flex flex-wrap items-center gap-3">
        <button
          onClick={() => setOpen((o) => !o)}
          aria-expanded={open}
          className="inline-flex items-center gap-1 text-xs text-primary hover:underline"
        >
          {open ? <ChevronDown className="h-3.5 w-3.5" /> : <ChevronRight className="h-3.5 w-3.5" />}
          {open ? "Hide the procedure" : "Read the procedure"}
        </button>
        {canRollBack && !rollingBack && (
          <button onClick={onStart} className="inline-flex items-center gap-1 text-xs text-primary hover:underline">
            <RotateCcw className="h-3.5 w-3.5" /> {retired ? "Put this version back in use" : "Roll back to this version"}
          </button>
        )}
      </div>
      {rollingBack && (
        <div className="mt-2">
          <ReasonBox
            title={
              retired
                ? `Put version ${v.version_no} back in use? The skill comes out of retirement.`
                : `Put version ${v.version_no} back in use? The version in use now stays in the history.`
            }
            placeholder={retired ? "Why bring it back?" : "Why go back to this version?"}
            confirm={retired ? "Put back in use" : "Roll back"}
            busy={busy}
            error={error}
            onCancel={onCancel}
            onConfirm={onConfirm}
          />
        </div>
      )}
      {open && (
        <div className="mt-2 space-y-2 text-xs">
          {v.title && (
            <p>
              <span className="text-muted-foreground">Title: </span>
              {v.title}
            </p>
          )}
          {v.description && (
            <p className="whitespace-pre-wrap break-words">
              <span className="text-muted-foreground">When to use: </span>
              {v.description}
            </p>
          )}
          <p className="flex flex-wrap items-center gap-1.5">
            <span className="text-muted-foreground">Tools:</span>
            <Names names={v.allowed_tools} none="None" mono />
          </p>
          {v.brain_refs.length > 0 && (
            <p className="flex flex-wrap items-center gap-1.5">
              <span className="text-muted-foreground">Looks up:</span>
              <Names names={v.brain_refs} none="" />
            </p>
          )}
          <div className="whitespace-pre-wrap break-words rounded-md border bg-muted/40 px-3 py-2.5 text-sm leading-relaxed">
            {v.body}
          </div>
        </div>
      )}
    </li>
  );
}

/** The review checklist as it was signed: each item, and whether it was confirmed. */
function ReviewChecklist({ stored, labels }: { stored: Record<string, boolean>; labels: SkillChecklistItem[] }) {
  // The current wording where there is one; an item signed under a key that is gone keeps its key.
  const known = new Set(labels.map((l) => l.key));
  const items = [
    ...labels.filter((l) => l.key in stored),
    ...Object.keys(stored).filter((k) => !known.has(k)).map((k) => ({ key: k, label: k })),
  ];
  if (!items.length) return null;
  return (
    <ul className="mt-1.5 space-y-0.5">
      {items.map((item) => (
        <li key={item.key} className="flex items-start gap-1.5">
          {stored[item.key] ? (
            <Check className="mt-0.5 h-3.5 w-3.5 shrink-0 text-green-600" aria-label="Confirmed" />
          ) : (
            <Minus className="mt-0.5 h-3.5 w-3.5 shrink-0 text-muted-foreground" aria-label="Not confirmed" />
          )}
          <span className={stored[item.key] ? "" : "text-muted-foreground"}>{item.label}</span>
        </li>
      ))}
    </ul>
  );
}

function EditForm({
  id,
  from,
  newestNo,
  onCancel,
  onSaved,
}: {
  id: string;
  /** The version the form starts from: the one in use, or the newest. */
  from: SkillVersion | undefined;
  newestNo: number;
  onCancel: () => void;
  onSaved: (data: SkillDetail, said: string) => void;
}) {
  const [form, setForm] = useState({
    title: from?.title ?? "",
    description: from?.description ?? "",
    body: from?.body ?? "",
    tools: (from?.allowed_tools ?? []).join(", "),
    brain_refs: (from?.brain_refs ?? []).join(", "),
    reason: "",
  });
  const [error, setError] = useState<string | null>(null);
  const save = useMutation({
    mutationFn: () =>
      editSkill(id, {
        title: form.title.trim(),
        description: form.description.trim(),
        body: form.body,
        tools: commaList(form.tools),
        brain_refs: commaList(form.brain_refs),
        reason: form.reason.trim(),
      }),
    onSuccess: (data) => {
      const newest = data.versions[0];
      if (!newest || newest.version_no === newestNo) {
        onSaved(data, "Nothing was different from a version already here, so no new version was saved.");
      } else if (newest.state === "pending") {
        onSaved(
          data,
          `Version ${newest.version_no} is saved and is waiting for a signed review, because it is regulatory. Until then ${G} keeps following the version in use.`,
        );
      } else {
        onSaved(data, `Version ${newest.version_no} is saved and in use. The version before it stays in the history.`);
      }
    },
    onError: (e) => setError(errorText(e, "Could not save the skill.")),
  });

  const set = (key: keyof typeof form) => (e: { target: { value: string } }) => setForm((f) => ({ ...f, [key]: e.target.value }));
  const input = "mt-1 w-full rounded-md border bg-background px-2 py-1.5 text-sm";
  const label = "block text-xs text-muted-foreground";
  const ready = form.title.trim() && form.description.trim() && form.body.trim() && form.reason.trim();

  return (
    <form
      className="space-y-3 overflow-y-auto p-4 text-sm"
      onSubmit={(e) => {
        e.preventDefault();
        if (ready && !save.isPending) save.mutate();
      }}
    >
      <p className="text-xs text-muted-foreground">
        Saving makes a new version. The one before it is kept and can be put back in use.
      </p>
      <label className={label}>
        Title
        <input className={input} value={form.title} onChange={set("title")} />
      </label>
      <label className={label}>
        When to use
        <textarea rows={2} className={input} value={form.description} onChange={set("description")} />
      </label>
      <label className={label}>
        Procedure
        <textarea rows={14} className={cn(input, "resize-y leading-relaxed")} value={form.body} onChange={set("body")} />
      </label>
      <label className={label}>
        Tools it may use, separated by commas
        <input className={cn(input, "font-mono")} value={form.tools} onChange={set("tools")} />
      </label>
      <label className={label}>
        Company brain subjects it looks up, separated by commas
        <input className={input} value={form.brain_refs} onChange={set("brain_refs")} />
      </label>
      <label className={label}>
        Why are you changing it?
        <textarea rows={2} required className={input} value={form.reason} onChange={set("reason")} />
      </label>
      {error && <p className="text-xs text-destructive" role="alert">{error}</p>}
      <div className="flex gap-2">
        <button
          type="submit"
          disabled={!ready || save.isPending}
          className="rounded-md bg-primary px-3 py-1.5 text-sm font-medium text-primary-foreground hover:bg-primary/90 disabled:opacity-60"
        >
          {save.isPending ? "Saving…" : "Save as a new version"}
        </button>
        <button type="button" onClick={onCancel} className="rounded-md border px-3 py-1.5 text-sm hover:bg-accent">
          Cancel
        </button>
      </div>
    </form>
  );
}
