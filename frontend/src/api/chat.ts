import { apiClient } from "./client";
import type {
  Conversation,
  ConversationCreate,
  Message,
  ApprovalIntent,
  Notification,
  ResolveApprovalRequest,
} from "@/types/chat";

// ── Conversations ─────────────────────────────────────────────────────────────

export async function listConversations(source: "local" | "hub" = "local"): Promise<Conversation[]> {
  const resp = await apiClient.get<Conversation[]>(
    source === "hub" ? "/hub/api/conversations" : "/conversations",
    // The default page of 50 hid hub-only conversations behind the ones the
    // desktop had just carried up.
    { params: { limit: 200 } },
  );
  return resp.data;
}

export async function createConversation(body: ConversationCreate = {}): Promise<Conversation> {
  const resp = await apiClient.post<Conversation>("/conversations", body);
  return resp.data;
}

export async function getConversation(id: string): Promise<Conversation> {
  const resp = await apiClient.get<Conversation>(`/conversations/${id}`);
  return resp.data;
}

export async function updateConversation(
  id: string,
  body: import("@/types/chat").ConversationUpdate,
): Promise<Conversation> {
  const resp = await apiClient.patch<Conversation>(`/conversations/${id}`, body);
  return resp.data;
}

export interface MessagePage {
  messages: Message[];
  /** True when older messages exist before `messages[0]`. */
  hasMore: boolean;
}

/** A page of messages, newest last. Omit `beforeId` for the latest page. */
export async function listMessagePage(
  conversationId: string,
  opts?: { beforeId?: string; limit?: number }
): Promise<MessagePage> {
  const resp = await apiClient.get<Message[]>(
    `/conversations/${conversationId}/messages`,
    { params: { limit: opts?.limit ?? 100, before_id: opts?.beforeId } }
  );
  return {
    messages: resp.data,
    hasMore: resp.headers["x-has-more"] === "true",
  };
}

export async function listMessages(conversationId: string): Promise<Message[]> {
  return (await listMessagePage(conversationId)).messages;
}

/** Ask the running turn to stop. `stopping` is false when nothing was running. */
export async function stopTurn(
  conversationId: string,
): Promise<{ stopping: boolean }> {
  const resp = await apiClient.post<{ stopping: boolean }>(
    `/conversations/${conversationId}/stop`
  );
  return resp.data;
}

/** Whether Gerry is working on this conversation right now, as the server sees it. */
export async function getTurnStatus(conversationId: string): Promise<{ running: boolean }> {
  const resp = await apiClient.get<{ running: boolean }>(`/conversations/${conversationId}/turn`);
  return resp.data;
}

// ── Approvals ─────────────────────────────────────────────────────────────────

export async function listPendingApprovals(params?: {
  conversation_id?: string;
  thread_id?: string;
}): Promise<ApprovalIntent[]> {
  const resp = await apiClient.get<ApprovalIntent[]>("/approvals/pending", { params });
  return resp.data;
}

export async function getPendingApprovalCount(): Promise<number> {
  const resp = await apiClient.get<{ count: number }>("/approvals/count");
  return resp.data.count;
}

/** Where an approval is kept: this computer, or the person's account on the hub. */
export type ApprovalSource = "local" | "hub";

function approvalsRoot(source: ApprovalSource): string {
  return source === "hub" ? "/hub/api/approvals" : "/approvals";
}

// Skills and company-truth suggestions are raised on the hub, for the person's
// account there. A desktop reads them through the proxy and lists them beside
// its own. Only ask when the hub is somewhere else: on the hub itself these
// paths are the local ones and every row would come back twice.
export async function listHubPendingApprovals(): Promise<ApprovalIntent[]> {
  const resp = await apiClient.get<ApprovalIntent[]>(`${approvalsRoot("hub")}/pending`);
  return resp.data.map((a) => ({ ...a, source: "hub" as const }));
}

export async function getHubPendingApprovalCount(): Promise<number> {
  const resp = await apiClient.get<{ count: number }>(`${approvalsRoot("hub")}/count`);
  return resp.data.count;
}

export async function resolveApproval(
  id: string,
  body: ResolveApprovalRequest,
  source: ApprovalSource = "local",
): Promise<ApprovalIntent> {
  const resp = await apiClient.post<ApprovalIntent>(`${approvalsRoot(source)}/${id}/resolve`, body);
  return source === "hub" ? { ...resp.data, source: "hub" } : resp.data;
}

export interface EditApprovalRequest {
  to?: string;
  cc?: string;
  subject?: string;
  body?: string;
}

export async function editApproval(
  id: string,
  body: EditApprovalRequest,
  source: ApprovalSource = "local",
): Promise<ApprovalIntent> {
  const resp = await apiClient.patch<ApprovalIntent>(`${approvalsRoot(source)}/${id}`, body);
  return resp.data;
}

/** This computer's expired approvals only; the hub keeps its own. */
export async function clearExpiredApprovals(): Promise<{ deleted: number }> {
  const resp = await apiClient.delete<{ deleted: number }>("/approvals/expired");
  return resp.data;
}

// ── Notifications ─────────────────────────────────────────────────────────────

export async function listNotifications(): Promise<Notification[]> {
  const resp = await apiClient.get<Notification[]>("/notifications");
  return resp.data;
}

export async function markNotificationRead(id: string): Promise<void> {
  await apiClient.post(`/notifications/${id}/read`);
}

export async function markAllNotificationsRead(): Promise<void> {
  await apiClient.post("/notifications/read-all");
}

// The hub keeps its own notifications for things that only happen there (an
// @mention in team chat). They are read through the proxy and merged in.
export async function listHubNotifications(): Promise<Notification[]> {
  const resp = await apiClient.get<Notification[]>("/hub/api/notifications");
  return resp.data.map((n) => ({ ...n, source: "hub" as const }));
}

export async function markHubNotificationRead(id: string): Promise<void> {
  await apiClient.post(`/hub/api/notifications/${id}/read`);
}

export async function markAllHubNotificationsRead(): Promise<void> {
  await apiClient.post("/hub/api/notifications/read-all");
}
