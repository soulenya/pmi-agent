/**
 * Is Gerry working on this conversation, or was the turn lost?
 *
 * A message with no reply yet looks the same on screen either way, and
 * Resend is only right in the second case: sent during a running turn it
 * queues the same message behind it and the work is done twice. Only the
 * server knows which it is, so while a reply is awaited the screen asks.
 */
import { useQuery } from "@tanstack/react-query";

import { getTurnStatus } from "@/api/chat";

/** How long a just-sent message may be in transit before "nothing running" is believed. */
export const TURN_SETTLE_MS = 5_000;

export interface TurnStatus {
  /** true: a turn is running. false: nothing is. undefined: not known (not asked yet, or unreachable). */
  running: boolean | undefined;
  /** The server could not be asked. */
  unreachable: boolean;
  /** When the answer above was received; changes with every check. */
  checkedAt: number;
}

/**
 * @param awaiting The id of the user message a reply is awaited for, or null
 *   when none is. Part of the cache key, so one message's answer is never
 *   read as the next one's.
 */
export function useTurnStatus(conversationId: string | null | undefined, awaiting: string | null): TurnStatus {
  const q = useQuery({
    queryKey: ["turn-status", conversationId, awaiting],
    queryFn: () => getTurnStatus(conversationId!),
    enabled: !!conversationId && !!awaiting,
    // Sooner while nothing is running: a turn that has only just been sent
    // should show as working within a moment, not at the next slow check.
    refetchInterval: (query) => (query.state.data?.running ? 4_000 : 2_500),
    staleTime: 0,
    gcTime: 0,
    retry: false,
  });
  return {
    running: q.isError ? undefined : q.data?.running,
    unreachable: q.isError,
    checkedAt: Math.max(q.dataUpdatedAt, q.errorUpdatedAt),
  };
}
