/**
 * The list an audit of company truth produces, file by file. Each recommended
 * change has a box to tick and its wording in a text box, so the administrator
 * chooses which to make and corrects any that are not quite right.
 */
import { BRAND } from "@/lib/brand";
import { cn } from "@/lib/utils";
import type { AuditSelection } from "@/types/chat";

const G = BRAND.assistantName;

export interface AuditItem {
  proposal_id: string;
  current_text: string;
  proposed_text: string;
  reason: string;
  evidence: { source: string; ref: string; quote: string }[];
}

export interface AuditFile {
  file_id: string;
  title: string;
  name: string;
  url: string;
  items: AuditItem[];
}

/** What the administrator has done with one line: ticked or not, and its wording. */
export interface AuditChoice {
  selected: boolean;
  text: string;
}

function text(value: unknown): string {
  return typeof value === "string" ? value : "";
}

/** The files and changes in an audit approval's payload, ignoring anything malformed. */
export function auditFiles(payload: Record<string, unknown>): AuditFile[] {
  const files = Array.isArray(payload.files) ? payload.files : [];
  return files.flatMap((raw) => {
    const f = (raw ?? {}) as Record<string, unknown>;
    const items = (Array.isArray(f.items) ? f.items : []).flatMap((rawItem) => {
      const i = (rawItem ?? {}) as Record<string, unknown>;
      const id = text(i.proposal_id);
      if (!id) return [];
      const evidence = (Array.isArray(i.evidence) ? i.evidence : []).map((rawEvidence) => {
        const e = (rawEvidence ?? {}) as Record<string, unknown>;
        return { source: text(e.source), ref: text(e.ref), quote: text(e.quote) };
      });
      return [
        {
          proposal_id: id,
          current_text: text(i.current_text),
          proposed_text: text(i.proposed_text),
          reason: text(i.reason),
          evidence,
        },
      ];
    });
    return items.length
      ? [{ file_id: text(f.file_id), title: text(f.title) || text(f.name) || "Company truth", name: text(f.name), url: text(f.url), items }]
      : [];
  });
}

/** Nothing ticked to begin with: a change is made only because it was chosen. */
export function initialChoices(files: AuditFile[]): Record<string, AuditChoice> {
  return Object.fromEntries(
    files.flatMap((f) => f.items.map((i) => [i.proposal_id, { selected: false, text: i.proposed_text }])),
  );
}

export function auditSelections(files: AuditFile[], choices: Record<string, AuditChoice>): AuditSelection[] {
  return files.flatMap((f) =>
    f.items.map((i) => {
      const choice = choices[i.proposal_id];
      return choice?.selected
        ? { proposal_id: i.proposal_id, selected: true, text: choice.text }
        : { proposal_id: i.proposal_id, selected: false };
    }),
  );
}

export function TruthAuditList({ payload, files, choices, onChange, disabled = false }: {
  payload: Record<string, unknown>;
  files: AuditFile[];
  choices: Record<string, AuditChoice>;
  onChange: (next: Record<string, AuditChoice>) => void;
  disabled?: boolean;
}) {
  const summary = text(payload.summary);
  const checked = (Array.isArray(payload.checked) ? payload.checked : []).filter(
    (c): c is string => typeof c === "string" && c.trim() !== "",
  );
  const notRaised = typeof payload.not_raised === "number" ? payload.not_raised : 0;
  const all = files.flatMap((f) => f.items);
  const ticked = all.filter((i) => choices[i.proposal_id]?.selected).length;

  const set = (id: string, patch: Partial<AuditChoice>) =>
    onChange({ ...choices, [id]: { ...(choices[id] ?? { selected: false, text: "" }), ...patch } });
  const setAll = (selected: boolean) =>
    onChange(Object.fromEntries(all.map((i) => [i.proposal_id, { ...(choices[i.proposal_id] ?? { text: i.proposed_text }), selected }])));

  return (
    <div className="mb-3 space-y-3 text-sm">
      {(summary || checked.length > 0) && (
        <div className="rounded-lg border bg-muted/40 px-3 py-2 text-xs leading-relaxed text-muted-foreground">
          {summary && <p className="text-foreground">{summary}</p>}
          {checked.length > 0 && <p>Checked against: {checked.join(", ")}. The web was not used.</p>}
          {notRaised > 0 && (
            <p>
              {notRaised} other finding{notRaised === 1 ? " was" : "s were"} left off this list (no usable
              evidence, already waiting, or turned down before). {G}&rsquo;s answer in the chat says which.
            </p>
          )}
        </div>
      )}

      <div className="flex items-center justify-between gap-2 text-xs text-muted-foreground">
        <span>
          {ticked} of {all.length} ticked
        </span>
        <span className="flex gap-3">
          <button type="button" disabled={disabled} onClick={() => setAll(true)} className="text-primary underline disabled:opacity-50">
            Tick all
          </button>
          <button type="button" disabled={disabled} onClick={() => setAll(false)} className="text-primary underline disabled:opacity-50">
            Untick all
          </button>
        </span>
      </div>

      {files.map((file) => (
        <fieldset key={file.file_id || file.title} className="rounded-lg border">
          <legend className="ml-2 px-1 text-xs font-semibold">
            {file.url ? (
              <a href={file.url} target="_blank" rel="noopener noreferrer" className="text-primary underline">
                {file.title} ↗
              </a>
            ) : (
              file.title
            )}
            {file.name && file.name !== file.title && (
              <span className="ml-1.5 font-normal text-muted-foreground">{file.name}</span>
            )}
          </legend>
          <ul className="divide-y">
            {file.items.map((item) => {
              const choice = choices[item.proposal_id] ?? { selected: false, text: item.proposed_text };
              const edited = choice.text !== item.proposed_text;
              return (
                <li key={item.proposal_id} className="flex gap-2.5 px-3 py-2.5">
                  <input
                    type="checkbox"
                    aria-label={`Make this change to ${file.title}`}
                    checked={choice.selected}
                    disabled={disabled}
                    onChange={(e) => set(item.proposal_id, { selected: e.target.checked })}
                    className="mt-1 h-4 w-4 shrink-0 accent-primary"
                  />
                  <div className="min-w-0 flex-1 space-y-1.5">
                    <div>
                      <p className="mb-0.5 text-xs font-medium text-muted-foreground">Says now</p>
                      <div
                        className={cn(
                          "whitespace-pre-wrap rounded bg-red-50 px-2 py-1.5 text-xs leading-relaxed text-red-900 dark:bg-red-950/30 dark:text-red-200",
                          !item.current_text && "italic",
                        )}
                      >
                        {item.current_text || "Nothing: this adds a line"}
                      </div>
                    </div>
                    <label className="block">
                      <span className="mb-0.5 flex items-center justify-between text-xs font-medium text-muted-foreground">
                        <span>Change it to{edited && " (your wording)"}</span>
                        {edited && (
                          <button
                            type="button"
                            disabled={disabled}
                            onClick={() => set(item.proposal_id, { text: item.proposed_text })}
                            className="font-normal text-primary underline"
                          >
                            Put {G}&rsquo;s wording back
                          </button>
                        )}
                      </span>
                      <textarea
                        value={choice.text}
                        disabled={disabled}
                        onChange={(e) => set(item.proposal_id, { text: e.target.value })}
                        rows={Math.min(8, Math.max(2, choice.text.split("\n").length))}
                        className="w-full resize-y rounded-md border bg-background px-2 py-1.5 text-xs leading-relaxed outline-none focus:ring-2 focus:ring-ring disabled:opacity-70"
                      />
                    </label>
                    {item.reason && <p className="text-xs">{item.reason}</p>}
                    {item.evidence.length > 0 && (
                      <ul className="space-y-1">
                        {item.evidence.map((e, n) => (
                          <li key={n} className="text-xs text-muted-foreground">
                            {e.source && <span className="font-medium text-foreground">{e.source}</span>}
                            {e.source && e.ref && " · "}
                            {e.ref &&
                              (/^https?:\/\//i.test(e.ref) ? (
                                <a href={e.ref} target="_blank" rel="noopener noreferrer" className="break-all text-primary underline">
                                  {e.ref} ↗
                                </a>
                              ) : (
                                <span className="break-words">{e.ref}</span>
                              ))}
                            {e.quote && (
                              <blockquote className="mt-0.5 whitespace-pre-wrap border-l-2 pl-2 leading-relaxed">
                                {e.quote}
                              </blockquote>
                            )}
                          </li>
                        ))}
                      </ul>
                    )}
                  </div>
                </li>
              );
            })}
          </ul>
        </fieldset>
      ))}

      <p className="text-xs leading-relaxed text-muted-foreground">
        Approving writes only the ticked changes, with the wording in their boxes, to the files in
        Google Drive. Each changed file then comes back for you to keep or undo. Changes you leave
        unticked are turned down and not suggested again.
      </p>
    </div>
  );
}
