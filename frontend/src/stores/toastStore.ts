/**
 * Tiny global toast store — used for cross-page confirmations such as
 * "email sent" after approving a Gerry draft from any approval surface.
 */
import { create } from "zustand";

export interface Toast {
  id: number;
  kind: "success" | "error" | "info";
  text: string;
  /** Where a click takes you; the toast is inert without one. */
  route?: string;
}

interface ToastState {
  toasts: Toast[];
  push: (kind: Toast["kind"], text: string, durationMs?: number, route?: string) => void;
  dismiss: (id: number) => void;
}

let nextId = 1;

export const useToastStore = create<ToastState>()((set) => ({
  toasts: [],
  push: (kind, text, durationMs = 6000, route) => {
    const id = nextId++;
    set((s) => {
      // The same news twice while the first copy is still up is a duplicate,
      // not a second event: one notification can reach us more than once.
      if (s.toasts.some((t) => t.kind === kind && t.text === text && t.route === route)) {
        return s;
      }
      return { toasts: [...s.toasts, { id, kind, text, route }] };
    });
    window.setTimeout(
      () => set((s) => ({ toasts: s.toasts.filter((t) => t.id !== id) })),
      durationMs,
    );
  },
  dismiss: (id) => set((s) => ({ toasts: s.toasts.filter((t) => t.id !== id) })),
}));

/** Push the right confirmation toast for a resolved approval. */
export function pushApprovalOutcomeToast(
  result: {
    intent_type: string;
    intent_title: string;
    execution_result?: Record<string, unknown> | null;
  },
  approved: boolean,
): void {
  const push = useToastStore.getState().push;
  const title = result.intent_title.replace(/^Send (email|reply):\s*/i, "");
  const exec = result.execution_result;
  if (result.intent_type === "refresh_document") {
    const doc = title.replace(/^Update\s+/i, "").replace(/\s+from Google Drive$/i, "");
    if (!approved) push("info", `Kept your copy of ${doc}.`);
    else if (exec?.status === "executed") push("success", `${doc} updated from Google Drive.`);
    else if (exec?.status === "error") push("error", `Couldn't update ${doc}: ${String(exec.detail ?? "unknown error")}`, 9000);
    else push("success", `Approved — ${doc}`);
    return;
  }
  if (result.intent_type === "truth_edit_review") {
    const file = title.replace(/^Review the change to company truth:\s*/i, "");
    const detail = String(exec?.detail ?? "");
    if (exec?.status === "error") push("error", detail || `Couldn't finish the review of ${file}.`, 12000);
    else if (approved) push("success", detail || `Kept the change to ${file}.`);
    else push("info", detail || `Undid the change to ${file}.`);
    return;
  }
  if (result.intent_type === "skill_change") {
    const skill = title.replace(/^Review (new skill|change to a skill \(version \d+\)):\s*/i, "");
    const detail = String(exec?.detail ?? "");
    if (exec?.status === "error") push("error", detail || `The decision on ${skill} could not be completed.`, 12000);
    else if (approved) push("success", detail || `${skill} is approved and in use.`);
    else push("info", detail || `${skill} was rejected and will not be used.`);
    return;
  }
  if (result.intent_type === "truth_proposal" || result.intent_type === "truth_audit") {
    const detail = String(exec?.detail ?? "");
    if (exec?.status === "error") push("error", detail || "Company truth could not be changed.", 12000);
    else if (approved) push("success", detail || "Company truth changed.");
    else push("info", detail || "Company truth left as it is.");
    return;
  }
  if (!approved) {
    push("info", `Rejected — ${title}`);
  } else if (exec?.status === "executed") {
    push(
      "success",
      result.intent_type === "send_email"
        ? `Email sent — ${title}`
        : `Approved and completed — ${title}`,
    );
  } else if (exec?.status === "error") {
    push("error", `Approved, but it couldn't be completed: ${String(exec.detail ?? "unknown error")}`);
  } else {
    push("success", `Approved — ${title}`);
  }
}
