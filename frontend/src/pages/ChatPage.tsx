import { useEffect, useRef, useState, useCallback } from "react";
import { useParams, useNavigate } from "react-router-dom";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { PlusCircle, Loader2, Pencil, Archive, Check, X, Wrench, AudioLines, RotateCcw, Square, Mic, ListTodo, Mail } from "lucide-react";
import { MessageBubble, type ArtifactLink } from "@/components/chat/MessageBubble";
import {
  ApprovalCard,
  usePendingApprovals,
  useResolveApproval,
} from "@/components/approvals/ApprovalCard";
import { ChatInput } from "@/components/chat/ChatInput";
import { AttachmentBar, CHAT_ATTACHMENT_EXTS } from "@/components/chat/AttachmentBar";
import ConfirmDeleteModal from "@/components/ConfirmDeleteModal";
import ConfirmDriveEditModal, { type DriveEditRequest } from "@/components/ConfirmDriveEditModal";
import { DropOverlay } from "@/components/DropOverlay";
import { useFileDrop } from "@/hooks/useFileDrop";
import { uploadAttachment } from "@/api/attachments";
import {
  createConversation,
  getTurnStatus,
  listConversations,
  listMessagePage,
  stopTurn,
  updateConversation,
  type MessagePage,
} from "@/api/chat";
import { syncHubConversation } from "@/api/hub";
import { listWorkrooms } from "@/api/workrooms";
import type { Source } from "@/api/tasks";
import { getSettings } from "@/api/settings";
import { deleteDocument } from "@/api/documents";
import { grantDriveEdit } from "@/api/google";
import { useVoiceMode } from "@/hooks/useVoiceMode";
import { VoiceBanner } from "@/components/chat/VoiceBanner";
import { useHubRemote } from "@/hooks/useAllWork";
import { TURN_SETTLE_MS, useTurnStatus } from "@/hooks/useTurnStatus";
import { useIsPhone } from "@/hooks/useViewport";
import { useAuthStore } from "@/stores/authStore";
import { useChatSidebarStore } from "@/stores/chatSidebarStore";
import type { Message, WSToolStatusFrame } from "@/types/chat";
import { cn } from "@/lib/utils";

// WebSocket URL â€” connects to the backend WS endpoint
const WS_BASE = import.meta.env.VITE_WS_BASE ?? "ws://127.0.0.1:8000";

// â”€â”€ Tool activity item â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

interface ToolActivity {
  tool_name: string;
  status: "running" | "done";
  label: string;
}

// â”€â”€ ConversationItem â€” sidebar item with inline rename â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

function ConversationItem({
  id,
  title,
  isActive,
  onClick,
  onRename,
  onArchive,
}: {
  id: string;
  title: string | null;
  isActive: boolean;
  onClick: () => void;
  onRename: (id: string, newTitle: string) => void;
  onArchive: (id: string) => void;
}) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(title ?? "");
  const inputRef = useRef<HTMLInputElement>(null);

  const startEdit = (e: React.MouseEvent) => {
    e.stopPropagation();
    setDraft(title ?? "");
    setEditing(true);
    setTimeout(() => inputRef.current?.focus(), 0);
  };

  const commit = () => {
    const trimmed = draft.trim();
    if (trimmed && trimmed !== title) {
      onRename(id, trimmed);
    }
    setEditing(false);
  };

  const cancel = (e?: React.MouseEvent) => {
    e?.stopPropagation();
    setEditing(false);
  };

  if (editing) {
    return (
      <div className="flex items-center gap-1 rounded-md bg-accent px-2 py-1">
        <input
          ref={inputRef}
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") commit();
            if (e.key === "Escape") cancel();
          }}
          onBlur={commit}
          className="flex-1 bg-transparent text-sm outline-none text-accent-foreground min-w-0"
        />
        <button onClick={commit} className="shrink-0 text-green-500 hover:text-green-400">
          <Check className="h-3.5 w-3.5" />
        </button>
        <button onClick={cancel} className="shrink-0 text-muted-foreground hover:text-foreground">
          <X className="h-3.5 w-3.5" />
        </button>
      </div>
    );
  }

  return (
    <div
      className={cn(
        "group flex items-center rounded-md text-sm transition-colors",
        isActive
          ? "bg-accent text-accent-foreground"
          : "text-muted-foreground hover:bg-accent hover:text-accent-foreground",
      )}
    >
      <button
        onClick={onClick}
        className="flex-1 truncate px-3 py-2 text-left"
      >
        {title ?? "Untitled conversation"}
      </button>
      {/* Action buttons visible on hover */}
      <div className="flex shrink-0 items-center gap-0.5 pr-1 opacity-0 group-hover:opacity-100 transition-opacity">
        <button
          onClick={startEdit}
          title="Rename"
          className="rounded p-1 hover:bg-background/30"
        >
          <Pencil className="h-3 w-3" />
        </button>
        <button
          onClick={(e) => { e.stopPropagation(); onArchive(id); }}
          title="Archive"
          className="rounded p-1 hover:bg-background/30"
        >
          <Archive className="h-3 w-3" />
        </button>
      </div>
    </div>
  );
}

// â”€â”€ Tool activity strip â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

// ── Conversation groups ───────────────────────────────────────────────────────

const GROUPS: { key: string; label: string; kinds: string[]; openByDefault: boolean }[] = [
  { key: "work", label: "Projects & rooms", kinds: ["project", "room"], openByDefault: true },
  { key: "general", label: "Conversations", kinds: ["general"], openByDefault: true },
  { key: "ask", label: "Asked about something", kinds: ["ask"], openByDefault: false },
  { key: "voice", label: "Voice sessions", kinds: ["voice"], openByDefault: false },
  { key: "routine", label: "Routines", kinds: ["routine"], openByDefault: false },
];

function ConversationGroup({
  label,
  count,
  openByDefault,
  children,
}: {
  label: string;
  count: number;
  openByDefault: boolean;
  children: React.ReactNode;
}) {
  const [open, setOpen] = useState(openByDefault);
  if (count === 0) return null;
  return (
    <div className="space-y-1">
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        className="flex w-full items-center justify-between px-1 pt-2 text-[11px] font-semibold uppercase tracking-wide text-muted-foreground hover:text-foreground"
      >
        <span>{label}</span>
        <span className="font-normal">{open ? "" : count}</span>
      </button>
      {open && children}
    </div>
  );
}

// A phone starter: what is prepended to the first thing the user dictates.
const STARTER_KEY = "lg.gerry.starter";
const STARTER_PREFIX: Record<string, string | null> = {
  talk: null,
  task: "I am dictating a task. Create it with create_task (title from what I say; due date and priority if I mention them), then confirm in one short sentence:",
  email: "I am dictating an email. Draft it with create_email_draft (work out recipient and subject from what I say; ask if the recipient is unclear), then confirm in one short sentence:",
};

export function ChatPage({ source = "local" }: { source?: Source } = {}) {
  const { conversationId } = useParams<{ conversationId?: string }>();
  const onHub = source === "hub";
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const phone = useIsPhone();
  // A starter chosen on the phone's landing view. Survives the navigation into
  // the new conversation, then shapes the first thing the user says.
  const starterPrefixRef = useRef<string | null>(null);
  const bottomRef = useRef<HTMLDivElement>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const wsRef = useRef<WebSocket | null>(null);
  // Set while prepending older messages, so the scroll-to-bottom effect and the
  // scroll-position restore don't fight each other.
  const restoreScrollRef = useRef<number | null>(null);

  const [streamingContent, setStreamingContent] = useState<string | null>(null);
  const [wsConnected, setWsConnected] = useState(false);
  const [wsRetry, setWsRetry] = useState(0);
  // A shared project's chat is kept on the hub but answered here, so a local
  // copy has to be in place before anything is read or sent.
  const [synced, setSynced] = useState(!onHub);
  const [syncError, setSyncError] = useState<string | null>(null);
  const [toolActivities, setToolActivities] = useState<ToolActivity[]>([]);
  const [turnArtifacts, setTurnArtifacts] = useState<ArtifactLink[]>([]);
  const [pendingMessage, setPendingMessage] = useState<string | null>(null);
  // On a phone there is no side panel, so a question handed to it (Ask Gerry,
  // the omnibar) is answered here instead.
  const panelPending = useChatSidebarStore((s) => s.pendingMessage);
  const panelActive = useChatSidebarStore((s) => s.activeConversationId);
  const setPanelPending = useChatSidebarStore((s) => s.setPendingMessage);
  useEffect(() => {
    if (!phone || !panelPending || !conversationId || panelActive !== conversationId) return;
    setPendingMessage(panelPending);
    setPanelPending(null);
  }, [phone, panelPending, panelActive, conversationId, setPanelPending]);
  const [pendingDelete, setPendingDelete] = useState<{ document_id: string; title: string } | null>(null);
  const [deletingDoc, setDeletingDoc] = useState(false);
  const [pendingDriveEdit, setPendingDriveEdit] = useState<DriveEditRequest | null>(null);
  const [grantingDriveEdit, setGrantingDriveEdit] = useState(false);
  const [driveEditError, setDriveEditError] = useState<string | null>(null);
  // Drag-and-drop files anywhere on the thread → conversation reference files.
  const [dropNotice, setDropNotice] = useState<string | null>(null);
  const { isDragOver, dropProps } = useFileDrop(
    async (files) => {
      if (!conversationId) return;
      setDropNotice(null);
      const failures: string[] = [];
      for (const f of files) {
        try {
          await uploadAttachment(conversationId, f);
        } catch {
          failures.push(f.name);
        }
      }
      queryClient.invalidateQueries({ queryKey: ["attachments", conversationId] });
      if (failures.length > 0) {
        setDropNotice(`Couldn't attach: ${failures.join(", ")}`);
      }
    },
    {
      accept: CHAT_ATTACHMENT_EXTS,
      disabled: !conversationId || onHub,
      onRejected: (rejected) =>
        setDropNotice(
          `Skipped (PDF, Word, Excel, PowerPoint, TXT, MD, CSV, or images only): ${rejected.map((f) => f.name).join(", ")}`,
        ),
    },
  );
  // Busy = a turn is in flight (send → done/error). Drives the always-visible
  // working indicator with elapsed time, so a long research run never looks hung.
  const [busySince, setBusySince] = useState<number | null>(null);
  const [elapsedSec, setElapsedSec] = useState(0);

  // ── Voice ──────────────────────────────────────────────────────────────────────────
  const { data: appSettings } = useQuery({
    queryKey: ["settings"],
    queryFn: getSettings,
    staleTime: 60_000,
  });
  const voiceEnabled = appSettings?.google_key_set ?? false;
  const streamBufferRef = useRef("");
  const handleSendRef = useRef<(content: string) => void>(() => {});
  const voice = useVoiceMode({
    onTranscript: (text) => {
      const prefix = starterPrefixRef.current;
      starterPrefixRef.current = null;
      handleSendRef.current(prefix ? `${prefix}\n\n${text}` : text);
    },
    speakReplies: (appSettings?.voice_speak_replies ?? false) && voiceEnabled,
    pushToTalk: appSettings?.voice_push_to_talk ?? false,
  });
  const { voiceMode, voiceModeRef, toggle: toggleVoiceMode, exit: exitVoiceMode, interrupt: interruptSpeech } = voice;

  // Voice starters: chosen before a conversation exists (the phone's landing
  // view, or Voice chat on an empty chat page), they land in a fresh
  // conversation already listening. The choice rides in sessionStorage across
  // the navigation.
  const startWithVoice = useCallback(
    (kind: "talk" | "task" | "email") => {
      try {
        sessionStorage.setItem(STARTER_KEY, kind);
      } catch {
        /* ignore */
      }
      createConvMutation.mutate();
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [],
  );
  useEffect(() => {
    if (!conversationId || !wsConnected) return;
    let kind: string | null = null;
    try {
      kind = sessionStorage.getItem(STARTER_KEY);
      if (kind) sessionStorage.removeItem(STARTER_KEY);
    } catch {
      return;
    }
    if (!kind) return;
    starterPrefixRef.current = STARTER_PREFIX[kind] ?? null;
    if (voiceEnabled && !voiceModeRef.current) toggleVoiceMode();
  }, [conversationId, wsConnected, voiceEnabled, toggleVoiceMode, voiceModeRef]);

  // â”€â”€ Conversation list â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
  const { data: conversations = [] } = useQuery({
    queryKey: ["conversations"],
    queryFn: () => listConversations(),
  });

  // Shared projects keep their chat on the hub; list those too, so a hub
  // conversation is not a dead end you can only leave through the project.
  // On the hub itself they are already in the list above.
  const hubConnected = useHubRemote();
  const { data: hubConversations = [] } = useQuery({
    queryKey: ["hub", "conversations"],
    queryFn: () => listConversations("hub"),
    enabled: hubConnected,
    staleTime: 30_000,
    retry: false,
  });
  // Once opened here a hub conversation has a local copy under the same id and
  // sits in the list above; only the ones not yet here are listed separately.
  const hubOnly = hubConversations.filter((h) => !conversations.some((c) => c.id === h.id));

  // Active workrooms — shown as a pinned section above the conversation list.
  const { data: workrooms = [] } = useQuery({
    queryKey: ["workrooms", false],
    queryFn: () => listWorkrooms(false),
  });

  // â”€â”€ Messages for active conversation â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
  const { data: messagePage, isLoading: messagesLoading } = useQuery({
    queryKey: ["messages", source, conversationId],
    queryFn: () => listMessagePage(conversationId!),
    enabled: !!conversationId && synced,
    // While a turn is running with a dead socket, the answer still completes in
    // the background — poll so it appears without a manual refresh.
    refetchInterval: busySince && !wsConnected ? 5_000 : false,
  });
  const messages = messagePage?.messages ?? [];
  const hasOlder = messagePage?.hasMore ?? false;

  // The message a reply is awaited for, if any, and whether the server is
  // working on it. "No reply yet" is otherwise the same on screen whether
  // Gerry is still going or the turn was lost.
  const lastMessage = messages.length > 0 ? messages[messages.length - 1] : null;
  const awaiting = lastMessage?.role === "user" && !streamingContent ? lastMessage : null;
  const awaitingId = awaiting?.id ?? null;
  const turn = useTurnStatus(conversationId, awaitingId);
  const serverWorking = awaiting !== null && turn.running === true;
  const working = busySince !== null || serverWorking;
  const awaitedAt = awaiting ? Date.parse(awaiting.created_at) : NaN;
  const workingSince =
    busySince ?? (serverWorking ? (Number.isFinite(awaitedAt) ? awaitedAt : turn.checkedAt) : null);

  const appendMessage = useCallback(
    (msg: Message) => {
      queryClient.setQueryData<MessagePage>(["messages", source, conversationId], (prev) => ({
        messages: [...(prev?.messages ?? []), msg],
        hasMore: prev?.hasMore ?? false,
      }));
    },
    [conversationId, queryClient, source],
  );

  // Fetch the page before the oldest message on screen and prepend it.
  const [loadingOlder, setLoadingOlder] = useState(false);
  const loadOlder = useCallback(async () => {
    if (!conversationId || loadingOlder || messages.length === 0) return;
    setLoadingOlder(true);
    try {
      const older = await listMessagePage(conversationId, {
        beforeId: messages[0].id,
      });
      if (older.messages.length === 0) return;
      const el = scrollRef.current;
      // Anchor on distance from the bottom: prepending changes scrollHeight, so
      // holding scrollTop would jump the view.
      if (el) restoreScrollRef.current = el.scrollHeight - el.scrollTop;
      queryClient.setQueryData<MessagePage>(["messages", source, conversationId], (prev) => ({
        messages: [...older.messages, ...(prev?.messages ?? [])],
        hasMore: older.hasMore,
      }));
    } finally {
      setLoadingOlder(false);
    }
  }, [conversationId, loadingOlder, messages, queryClient, source]);

  // Tick the elapsed clock while a turn is in flight.
  useEffect(() => {
    if (!workingSince) {
      setElapsedSec(0);
      return;
    }
    const tick = () => setElapsedSec(Math.max(0, Math.floor((Date.now() - workingSince) / 1000)));
    tick();
    const t = window.setInterval(tick, 1_000);
    return () => window.clearInterval(t);
  }, [workingSince]);

  // The page says a turn is in flight and the server says nothing is running:
  // either the answer was saved and its last frame never arrived, or the turn
  // was lost. Read the conversation again; whichever it is then shows.
  useEffect(() => {
    if (!busySince || !awaitingId || turn.running !== false) return;
    // A message just sent may not have reached the server yet.
    if (Date.now() - busySince < TURN_SETTLE_MS) return;
    let cancelled = false;
    void queryClient
      .refetchQueries({ queryKey: ["messages", source, conversationId] })
      .finally(() => {
        if (cancelled) return;
        setBusySince((prev) => (prev === busySince ? null : prev));
        setToolActivities([]);
      });
    return () => {
      cancelled = true;
    };
  }, [busySince, awaitingId, turn.running, turn.checkedAt, queryClient, source, conversationId]);

  // If the answer was persisted while we were disconnected, clear the busy
  // state as soon as it shows up in the reloaded history.
  useEffect(() => {
    if (!busySince) return;
    const finished = messages.some(
      (m) => m.role === "assistant" && new Date(m.created_at).getTime() >= busySince,
    );
    if (finished) {
      setBusySince(null);
      setToolActivities([]);
    }
  }, [messages, busySince]);

  // Remember the last open conversation so the left rail's chat button can
  // jump straight back to it from anywhere in the app.
  useEffect(() => {
    if (conversationId) {
      try {
        localStorage.setItem("chat.lastConversationId", conversationId);
      } catch {
        /* ignore */
      }
    }
  }, [conversationId]);

  // Approvals Gerry raised in THIS conversation — approve/reject inline.
  const { data: chatApprovals = [] } = usePendingApprovals({
    conversation_id: conversationId,
    enabled: !!conversationId,
    refetchInterval: 20_000,
  });
  const resolveChatApproval = useResolveApproval();

  // â”€â”€ Create conversation â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
  const createConvMutation = useMutation({
    mutationFn: () => createConversation(),
    onSuccess: (conv) => {
      queryClient.invalidateQueries({ queryKey: ["conversations"] });
      navigate(`/chat/${conv.id}`);
    },
  });

  // â”€â”€ Rename conversation â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
  const renameMutation = useMutation({
    mutationFn: ({ id, title }: { id: string; title: string }) =>
      updateConversation(id, { title }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["conversations"] });
    },
  });

  // â”€â”€ Archive conversation â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
  const archiveMutation = useMutation({
    mutationFn: (id: string) => updateConversation(id, { is_archived: true }),
    onSuccess: (_data, id) => {
      queryClient.invalidateQueries({ queryKey: ["conversations"] });
      // Navigate away if the archived conversation was active
      if (id === conversationId) navigate("/chat");
    },
  });

  // ── WebSocket connection for this conversation ──────────────────────────────
  useEffect(() => {
    if (!conversationId) return;
    if (!synced) return;

    let disposed = false;
    const token = useAuthStore.getState().accessToken;
    // Always the local socket, hub project or not: Gerry answers from this
    // machine, which is the only one holding the knowledge base and the Google
    // account. The hub keeps the record, and is reconciled around each turn.
    const wsUrl = token
      ? `${WS_BASE}/ws/chat/${conversationId}?token=${encodeURIComponent(token)}`
      : `${WS_BASE}/ws/chat/${conversationId}`;
    const ws = new WebSocket(wsUrl);
    wsRef.current = ws;

    ws.onopen = () => {
      setWsConnected(true);
      // Reconnected — pull anything that finished while we were away.
      queryClient.invalidateQueries({ queryKey: ["messages", source, conversationId] });
      queryClient.invalidateQueries({ queryKey: ["conversations"] });
    };
    ws.onclose = () => {
      setWsConnected(false);
      // Auto-reconnect while the page is open (the run keeps going server-side).
      if (!disposed) window.setTimeout(() => setWsRetry((n) => n + 1), 3_000);
    };
    ws.onerror = () => setWsConnected(false);

    ws.onmessage = (event) => {
      try {
        const msg = JSON.parse(event.data as string) as {
          type: "token" | "done" | "error" | "tool_status" | "confirm_delete" | "confirm_drive_edit" | "artifact_link" | "resumed";
          content?: string;
          tool_name?: string;
          status?: string;
          label?: string;
          document_id?: string;
          title?: string;
        };

        if (msg.type === "resumed") {
          // Gerry was still working on this conversation while we were away:
          // the frames so far follow, then the live ones.
          setBusySince((prev) => prev ?? Date.now());
          setStreamingContent(null);
          streamBufferRef.current = "";
          setToolActivities([]);
          setTurnArtifacts([]);
        } else if (msg.type === "token" && msg.content) {
          setStreamingContent((prev) => (prev ?? "") + msg.content);
          streamBufferRef.current += msg.content;
          // Clear tool activity once the LLM starts responding
          setToolActivities([]);
          voice.onToken(msg.content);
        } else if (msg.type === "tool_status") {
          const frame = msg as unknown as WSToolStatusFrame;
          if (frame.status === "running") voice.onToolStart(frame.tool_name, frame.label);
          setToolActivities((prev) => {
            // Update existing entry for this tool_name or append
            const idx = [...prev].reverse().findIndex((a: ToolActivity) => a.tool_name === frame.tool_name);
            const trueIdx = idx >= 0 ? prev.length - 1 - idx : -1;
            if (trueIdx >= 0 && prev[trueIdx].status === "running") {
              const next = [...prev];
              next[trueIdx] = { tool_name: frame.tool_name, status: frame.status, label: frame.label };
              return next;
            }
            return [...prev, { tool_name: frame.tool_name, status: frame.status, label: frame.label }];
          });
        } else if (msg.type === "artifact_link") {
          // "Take me to it" chip for something Gerry just created.
          const art = (msg as unknown as { artifact?: ArtifactLink }).artifact;
          if (art?.label) {
            setTurnArtifacts((prev) =>
              prev.some((p) => p.label === art.label && p.route === art.route && p.url === art.url)
                ? prev
                : [...prev, art],
            );
          }
        } else if (msg.type === "confirm_delete") {
          // An agent requested KB document deletion — show the final popup.
          // Nothing is deleted until the user confirms here.
          if (msg.document_id) {
            setPendingDelete({
              document_id: msg.document_id,
              title: msg.title ?? "this document",
            });
          }
        } else if (msg.type === "confirm_drive_edit") {
          // Gerry asked to edit one Drive file — no grant exists until Allow.
          const req = msg as unknown as DriveEditRequest;
          if (req.file_id) setPendingDriveEdit(req);
        } else if (msg.type === "done") {
          // Flush streamed message into real message list
          queryClient.invalidateQueries({ queryKey: ["messages", source, conversationId] });
          // The answer has to reach the hub before the rest of the project can
          // read it, and this is where anything they wrote meanwhile arrives.
          if (onHub && conversationId) {
            void syncHubConversation(conversationId)
              .then(() =>
                queryClient.invalidateQueries({
                  queryKey: ["messages", source, conversationId],
                }),
              )
              .catch(() => undefined);
          }
          // Refresh conversations to pick up auto-title if set
          queryClient.invalidateQueries({ queryKey: ["conversations"] });
          // Gerry may have raised an approval during this turn — surface it inline
          queryClient.invalidateQueries({ queryKey: ["approvals"] });
          setStreamingContent(null);
          setToolActivities([]);
          setTurnArtifacts([]); // the persisted message carries the chips now
          setBusySince(null);
          const finalText = streamBufferRef.current;
          streamBufferRef.current = "";
          voice.onDone(finalText);
        } else if (msg.type === "error") {
          const detail = (msg as unknown as { detail?: string }).detail ?? "An error occurred.";
          setStreamingContent(null);
          setToolActivities([]);
          setTurnArtifacts([]);
          setBusySince(null);
          streamBufferRef.current = "";
          voice.onError();
          // Inject a synthetic error message into the message list so it's visible in the chat bubble
          appendMessage({
            id: crypto.randomUUID(),
            conversation_id: conversationId ?? "",
            role: "assistant",
            content: `⚠️ ${detail}`,
            agent_type: null,
            model_name: null,
            cited_chunk_ids: [],
            tool_calls: null,
            tool_results: null,
            created_at: new Date().toISOString(),
          });
        }
      } catch {
        // ignore malformed frames
      }
    };

    return () => {
      disposed = true;
      ws.close();
      setStreamingContent(null);
      setWsConnected(false);
      setToolActivities([]);
    };
  }, [conversationId, queryClient, wsRetry, onHub, source, synced]);

  // ── Keep a shared project's chat in step with the hub ────────────────────────
  useEffect(() => {
    if (!onHub || !conversationId) return;
    let cancelled = false;
    setSynced(false);
    setSyncError(null);
    syncHubConversation(conversationId)
      .then(() => {
        if (cancelled) return;
        setSynced(true);
        queryClient.invalidateQueries({ queryKey: ["messages", source, conversationId] });
      })
      .catch(() => {
        if (!cancelled) setSyncError("Couldn't reach the hub, so this conversation may be out of date.");
      });
    return () => {
      cancelled = true;
    };
  }, [conversationId, onHub, queryClient, source]);

  // ── A conversation that began here goes up too, so a phone can continue it ──
  // Not gated: the local copy is readable regardless; the hub's additions, if
  // any, arrive with the refetch.
  useEffect(() => {
    if (onHub || !conversationId || !hubConnected) return;
    let cancelled = false;
    syncHubConversation(conversationId)
      .then(() => {
        if (cancelled) return;
        queryClient.invalidateQueries({ queryKey: ["messages", source, conversationId] });
        queryClient.invalidateQueries({ queryKey: ["conversations"] });
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [conversationId, onHub, hubConnected, queryClient, source]);

  // â”€â”€ Auto-scroll to bottom â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
  // Fire pendingMessage once conversation + WebSocket are both ready
  useEffect(() => {
    if (!pendingMessage || !conversationId) return;
    if (wsRef.current?.readyState !== WebSocket.OPEN) return;
    const msg = pendingMessage;
    setPendingMessage(null);
    wsRef.current.send(JSON.stringify({ type: 'human', content: msg, voice: voiceModeRef.current, phone }));
    // The first message of a new conversation comes this way. Without this the
    // page showed "No reply arrived" the moment it was sent, with Gerry working.
    setBusySince(Date.now());
    appendMessage({
      id: crypto.randomUUID(),
      conversation_id: conversationId,
      role: 'user',
      content: msg,
      agent_type: null,
      model_name: null,
      cited_chunk_ids: [],
      tool_calls: null,
      tool_results: null,
      created_at: new Date().toISOString(),
    });
  }, [pendingMessage, conversationId, wsConnected, appendMessage]);

  useEffect(() => {
    const anchor = restoreScrollRef.current;
    if (anchor !== null) {
      // Older messages were just prepended — hold the reader's place instead of
      // scrolling to the newest message.
      restoreScrollRef.current = null;
      const el = scrollRef.current;
      if (el) el.scrollTop = el.scrollHeight - anchor;
      return;
    }
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, streamingContent, toolActivities]);

  // â”€â”€ Send message â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
  const handleSend = useCallback(
    (content: string) => {
      if (!conversationId) {
        // No conversation yet — stash the text then create the conversation
        setPendingMessage(content);
        createConvMutation.mutate();
        return;
      }
      if (wsRef.current?.readyState === WebSocket.OPEN) {
        wsRef.current.send(
          JSON.stringify({ type: "human", content, voice: voiceModeRef.current, phone }),
        );
        setBusySince(Date.now());

        // Optimistically add user message to the list
        const optimistic: Message = {
          id: crypto.randomUUID(),
          conversation_id: conversationId,
          role: "user",
          content,
          agent_type: null,
          model_name: null,
          cited_chunk_ids: [],
          tool_calls: null,
          tool_results: null,
          created_at: new Date().toISOString(),
        };
        appendMessage(optimistic);
      }
    },
    [conversationId, createConvMutation, appendMessage, phone],
  );
  handleSendRef.current = handleSend;

  // ── Resend — recover a hung turn ─────────────────────────────────────
  // Re-sends the most recent user message: clears any stuck busy state, forces
  // a WebSocket reconnect when the socket is dead, and fires the text again.
  // Never while a turn is running: the server would take the copy up when that
  // turn ends and do the work twice.
  const resendLast = useCallback(async () => {
    const lastUser = [...messages].reverse().find((m) => m.role === "user");
    if (!lastUser?.content) return;
    if (conversationId) {
      try {
        if ((await getTurnStatus(conversationId)).running) {
          setBusySince((prev) => prev ?? Date.now());
          return;
        }
      } catch {
        /* the server cannot be asked: send, as before */
      }
    }
    setBusySince(null);
    setToolActivities([]);
    setStreamingContent(null);
    if (wsRef.current?.readyState === WebSocket.OPEN) {
      handleSend(lastUser.content);
    } else {
      // Dead socket — queue the text (fires on reconnect) and force a retry now.
      setPendingMessage(lastUser.content);
      setWsRetry((n) => n + 1);
    }
  }, [messages, handleSend, setPendingMessage, conversationId]);

  // ── Stop ────────────────────────────────────────────────────────────────
  // The server finishes cleanly and saves whatever Gerry produced, so the busy
  // state is cleared by the arriving `done` frame rather than optimistically.
  const [stopping, setStopping] = useState(false);
  const handleStop = useCallback(async () => {
    if (!conversationId) return;
    setStopping(true);
    try {
      const { stopping: accepted } = await stopTurn(conversationId);
      if (!accepted) {
        // Nothing was running server-side — the UI was stuck, so clear it.
        setBusySince(null);
        setToolActivities([]);
        setStreamingContent(null);
        queryClient.invalidateQueries({ queryKey: ["messages", source, conversationId] });
      }
    } catch {
      /* leave the busy state alone; the turn may still land */
    } finally {
      setStopping(false);
    }
  }, [conversationId, queryClient, source]);

  useEffect(() => {
    if (!busySince) setStopping(false);
  }, [busySince]);

  return (
    <div className="flex h-full gap-4">
      {/* â”€â”€ Conversation sidebar â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€ */}
      {/* The rail lists this machine's conversations and, below them, the ones
          kept on the hub for shared projects. On a phone it is the whole page
          until a conversation is opened, then the thread takes over. */}
      <aside
        className={cn(
          "flex-col gap-2",
          phone ? (conversationId ? "hidden" : "flex w-full") : "flex w-56 border-r pr-4",
        )}
      >
        {phone && voiceEnabled && (
          <div className="flex flex-col items-center gap-3 rounded-2xl border bg-card px-4 py-5 text-center">
            <button
              type="button"
              onClick={() => startWithVoice("talk")}
              disabled={createConvMutation.isPending}
              aria-label="Talk to Gerry"
              className="flex h-20 w-20 items-center justify-center rounded-full bg-primary text-primary-foreground shadow-lg active:scale-95 disabled:opacity-60"
            >
              {createConvMutation.isPending ? <Loader2 className="h-8 w-8 animate-spin" /> : <Mic className="h-9 w-9" />}
            </button>
            <p className="text-sm font-medium">Talk to Gerry</p>
            <div className="flex flex-wrap justify-center gap-2">
              <button
                type="button"
                onClick={() => startWithVoice("task")}
                disabled={createConvMutation.isPending}
                className="flex items-center gap-1.5 rounded-full border px-3 py-1.5 text-xs active:bg-accent disabled:opacity-60"
              >
                <ListTodo className="h-3.5 w-3.5" /> Dictate a task
              </button>
              <button
                type="button"
                onClick={() => startWithVoice("email")}
                disabled={createConvMutation.isPending}
                className="flex items-center gap-1.5 rounded-full border px-3 py-1.5 text-xs active:bg-accent disabled:opacity-60"
              >
                <Mail className="h-3.5 w-3.5" /> Dictate an email
              </button>
            </div>
          </div>
        )}
        <button
          onClick={() => createConvMutation.mutate()}
          disabled={createConvMutation.isPending}
          className="flex items-center gap-2 rounded-md bg-primary px-3 py-2 text-sm font-medium text-primary-foreground hover:opacity-90 disabled:opacity-60"
        >
          <PlusCircle className="h-4 w-4" />
          New conversation
        </button>

        {workrooms.length > 0 && (
          <div className="space-y-1">
            <div className="flex items-center justify-between px-1 pt-1">
              <span className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
                Rooms
              </span>
              <button
                onClick={() => navigate("/projects?view=rooms")}
                className="text-[11px] text-muted-foreground hover:text-foreground"
              >
                Manage
              </button>
            </div>
            {workrooms.map((w) => (
              <button
                key={w.id}
                onClick={() => w.conversation_id && navigate(`/chat/${w.conversation_id}`)}
                disabled={!w.conversation_id}
                className={cn(
                  "w-full truncate rounded-md px-3 py-1.5 text-left text-sm transition-colors",
                  w.conversation_id === conversationId ? "bg-accent" : "hover:bg-accent/50",
                )}
                title={w.goal || w.title}
              >
                {w.title}
              </button>
            ))}
            <div className="border-b pt-1" />
          </div>
        )}

        <div className="flex-1 space-y-1 overflow-y-auto">
          {/* Every conversation on this computer, including the copies of hub ones. */}
          {GROUPS.map((g) => {
            const items = conversations.filter((c) => g.kinds.includes(c.kind ?? "general"));
            return (
              <ConversationGroup
                key={g.key}
                label={g.label}
                count={items.length}
                openByDefault={g.openByDefault}
              >
                {items.map((c) => (
                  <ConversationItem
                    key={c.id}
                    id={c.id}
                    title={c.title}
                    isActive={!onHub && c.id === conversationId}
                    onClick={() => navigate(`/chat/${c.id}`)}
                    onRename={(id, newTitle) => renameMutation.mutate({ id, title: newTitle })}
                    onArchive={(id) => archiveMutation.mutate(id)}
                  />
                ))}
              </ConversationGroup>
            );
          })}

          {hubOnly.length > 0 && (
            <div className="space-y-1 pt-2">
              <div className="border-t pt-2 px-1">
                <span className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
                  On the hub
                </span>
              </div>
              {hubOnly.map((c) => (
                <button
                  key={c.id}
                  onClick={() => navigate(`/hub/chat/${c.id}`)}
                  className={cn(
                    "w-full truncate rounded-md px-3 py-1.5 text-left text-sm transition-colors",
                    onHub && c.id === conversationId ? "bg-accent" : "hover:bg-accent/50",
                  )}
                  title={c.title ?? undefined}
                >
                  {c.title || "Untitled"}
                </button>
              ))}
            </div>
          )}
        </div>
      </aside>

      {/* â”€â”€ Message thread â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€ */}
      <div
        className={cn("relative flex-1 flex-col overflow-hidden", phone && !conversationId ? "hidden" : "flex")}
        {...dropProps}
      >
        <DropOverlay show={isDragOver} label="Drop files to attach to this conversation" />
        {/* Status badge, and the way into voice. Voice is offered before any
            conversation is open too: it starts one and begins listening. */}
        {(conversationId || voiceEnabled) && (
          <div className="mb-2 flex items-center gap-1.5 text-xs text-muted-foreground">
            {conversationId && (
              <>
                <span
                  className={cn(
                    "h-1.5 w-1.5 rounded-full",
                    wsConnected ? "bg-green-500" : "bg-yellow-500",
                  )}
                />
                {wsConnected ? "Connected" : "Connecting…"}
              </>
            )}
            {voiceEnabled && (
              <button
                onClick={conversationId ? toggleVoiceMode : () => startWithVoice("talk")}
                disabled={!conversationId && createConvMutation.isPending}
                className={cn(
                  "ml-auto flex items-center gap-1.5 rounded-md border transition-colors disabled:opacity-60",
                  phone ? "px-3 py-1.5 text-sm" : "px-2.5 py-1 text-xs",
                  voiceMode
                    ? "border-primary bg-primary/10 text-primary"
                    : "hover:bg-accent",
                )}
                title={
                  voiceMode
                    ? "Exit voice conversation (Esc)"
                    : conversationId
                      ? "Start a voice conversation"
                      : "Start a new conversation and talk to Gerry"
                }
              >
                {phone ? <Mic className="h-4 w-4" /> : <AudioLines className="h-3.5 w-3.5" />}
                {voiceMode ? (phone ? "Stop" : "End voice chat") : (phone ? "Talk" : "Voice chat")}
              </button>
            )}
          </div>
        )}

        {/* Messages */}
        <div ref={scrollRef} className="flex-1 space-y-4 overflow-y-auto pb-2">
          {!conversationId && (
            <div className="flex h-full flex-col items-center justify-center gap-3 text-center text-muted-foreground">
              <p className="text-lg font-medium">How can I help you today?</p>
              <p className="text-sm">
                Start a new conversation or select one from the sidebar.
              </p>
            </div>
          )}

          {messagesLoading && (
            <div className="flex justify-center py-8">
              <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
            </div>
          )}

          {hasOlder && !messagesLoading && (
            <div className="flex justify-center py-2">
              <button
                onClick={loadOlder}
                disabled={loadingOlder}
                className="flex items-center gap-2 rounded-full border px-3 py-1.5 text-xs font-medium text-muted-foreground hover:bg-accent hover:text-foreground disabled:opacity-60"
              >
                {loadingOlder && <Loader2 className="h-3 w-3 animate-spin" />}
                {loadingOlder ? "Loading…" : "Load earlier messages"}
              </button>
            </div>
          )}

          {messages.map((m) => (
            <MessageBubble key={m.id} message={m} />
          ))}

          {/* Approvals raised in this conversation — act on them without leaving chat */}
          {chatApprovals.length > 0 && !streamingContent && (
            <div className="ml-11 max-w-[75%] space-y-3">
              <p className="text-xs font-semibold uppercase tracking-wider text-amber-500">
                Waiting for your approval
              </p>
              {chatApprovals.map((intent) => (
                <ApprovalCard
                  key={intent.id}
                  intent={intent}
                  compact
                  onResolve={(approved, reason, corrected, checklist, selections) =>
                    resolveChatApproval(intent.id, approved, reason, corrected, checklist, undefined, selections)
                  }
                />
              ))}
            </div>
          )}

          {/* Live working indicator — always visible from send until done, with
              elapsed time, so a long run never looks hung or stopped. */}
          {working && !streamingContent && (
            <div className="flex flex-row gap-3">
              <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-secondary text-secondary-foreground">
                <Loader2 className="h-4 w-4 animate-spin" />
              </div>
              <div className="flex max-w-[75%] flex-col gap-1 rounded-xl bg-secondary/70 px-3 py-2 text-xs text-muted-foreground">
                <div className="flex items-center gap-2">
                  <Wrench
                    className={cn(
                      "h-3.5 w-3.5 shrink-0",
                      toolActivities.some((a) => a.status === "running") &&
                        "animate-pulse text-primary",
                    )}
                  />
                  <span className="truncate">
                    {toolActivities.length > 0
                      ? toolActivities[toolActivities.length - 1].label
                      : "Thinking…"}
                  </span>
                  <span className="ml-auto shrink-0 tabular-nums text-muted-foreground/70">
                    {Math.floor(elapsedSec / 60) > 0
                      ? `${Math.floor(elapsedSec / 60)}m ${elapsedSec % 60}s`
                      : `${elapsedSec}s`}
                  </span>
                </div>
                {elapsedSec >= 60 && wsConnected && (
                  <p className="text-muted-foreground/70">
                    Still working — deep research and multi-step tasks can take a few
                    minutes.
                  </p>
                )}
                {!wsConnected && (
                  <p className="text-amber-500">
                    Connection lost — reconnecting. Gerry keeps working in the
                    background; the answer will appear here when it's ready.
                  </p>
                )}
                <div className="mt-1 flex flex-wrap items-center gap-2">
                  <button
                    onClick={handleStop}
                    disabled={stopping}
                    className="flex w-fit items-center gap-1.5 rounded-md border px-2 py-1 text-xs hover:bg-accent disabled:opacity-60"
                    title="Stop here. Anything Gerry has already done is kept."
                  >
                    <Square className="h-3 w-3" />
                    {stopping ? "Stopping…" : "Stop"}
                  </button>
                  {/* Only when the server cannot say a turn is running: resending
                      during one queues the same message behind it. */}
                  {(elapsedSec >= 90 || !wsConnected) && turn.running !== true && (
                    <button
                      onClick={resendLast}
                      className="flex w-fit items-center gap-1.5 rounded-md border px-2 py-1 text-xs hover:bg-accent"
                      title="Give up on this attempt and send your last message again (a duplicate reply may still arrive)"
                    >
                      <RotateCcw className="h-3 w-3" />
                      Stuck? Resend message
                    </button>
                  )}
                </div>
              </div>
            </div>
          )}

          {/* No reply arrived — the turn died without an answer (crash, missed
              frame, restart). Offer a one-click resend of the last message.
              Only once the server has said nothing is running (or cannot be
              asked): a turn still in flight shows the working card instead. */}
          {!working &&
            !messagesLoading &&
            awaiting !== null &&
            (turn.running === false || turn.unreachable) && (
              <div className="ml-11">
                <button
                  onClick={resendLast}
                  className="flex items-center gap-1.5 rounded-md border px-2.5 py-1.5 text-xs text-muted-foreground hover:bg-accent hover:text-foreground"
                  title="Send this message again"
                >
                  <RotateCcw className="h-3 w-3" />
                  No reply arrived — resend
                </button>
              </div>
            )}

          {/* Streaming token buffer */}
          {streamingContent && (
            <MessageBubble
              message={{
                id: "streaming",
                conversation_id: conversationId ?? "",
                role: "assistant",
                content: streamingContent,
                agent_type: null,
                model_name: null,
                cited_chunk_ids: [],
                tool_calls: null,
                tool_results: turnArtifacts,
                created_at: new Date().toISOString(),
              }}
            />
          )}

          {/* Stop while text is streaming — the busy card above is hidden then. */}
          {streamingContent && (
            <div className="ml-11">
              <button
                onClick={handleStop}
                disabled={stopping}
                className="flex items-center gap-1.5 rounded-md border px-2.5 py-1.5 text-xs text-muted-foreground hover:bg-accent hover:text-foreground disabled:opacity-60"
                title="Stop here. What Gerry has written so far is kept."
              >
                <Square className="h-3 w-3" />
                {stopping ? "Stopping…" : "Stop"}
              </button>
            </div>
          )}

          <div ref={bottomRef} />
        </div>

        {/* Voice conversation banner */}
        {voiceMode && (
          <div className="mb-2">
            <VoiceBanner
              phase={voice.phase}
              error={voice.error}
              onInterrupt={interruptSpeech}
              onExit={exitVoiceMode}
              pushToTalk={voice.pushToTalk}
              onHoldStart={voice.holdStart}
              onHoldEnd={voice.holdEnd}
            />
          </div>
        )}

        {/* Reference-file attachments (not part of the Knowledge Base) */}
        {dropNotice && (
          <p className="mb-1 px-1 text-xs text-destructive">{dropNotice}</p>
        )}
        {syncError && (
          <p className="mb-1 px-1 text-xs text-destructive">{syncError}</p>
        )}
        {conversationId && !onHub && <AttachmentBar conversationId={conversationId} />}

        {/* Input */}
        <ChatInput
          onSend={handleSend}
          disabled={!conversationId && createConvMutation.isPending}
          voiceEnabled={voiceEnabled}
          draftKey={conversationId ?? "new"}
          placeholder={
            conversationId
              ? "Message Little Gerry…"
              : "Start typing to create a new conversation…"
          }
        />
      </div>

      {pendingDelete && (
        <ConfirmDeleteModal
          title={pendingDelete.title}
          busy={deletingDoc}
          onConfirm={async () => {
            setDeletingDoc(true);
            try {
              await deleteDocument(pendingDelete.document_id);
              queryClient.invalidateQueries({ queryKey: ["documents"] });
            } finally {
              setDeletingDoc(false);
              setPendingDelete(null);
            }
          }}
          onCancel={() => setPendingDelete(null)}
        />
      )}

      {pendingDriveEdit && (
        <ConfirmDriveEditModal
          request={pendingDriveEdit}
          busy={grantingDriveEdit}
          error={driveEditError}
          onAllow={async () => {
            setGrantingDriveEdit(true);
            setDriveEditError(null);
            try {
              await grantDriveEdit(pendingDriveEdit.file_id);
              queryClient.invalidateQueries({ queryKey: ["drive-edit-grants"] });
              setPendingDriveEdit(null);
            } catch (err) {
              const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
              setDriveEditError(typeof detail === "string" ? detail : "Couldn't grant permission.");
            } finally {
              setGrantingDriveEdit(false);
            }
          }}
          onDeny={() => {
            setDriveEditError(null);
            setPendingDriveEdit(null);
          }}
        />
      )}
    </div>
  );
}
