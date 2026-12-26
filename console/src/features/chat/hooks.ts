import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState } from "react";

import { ApiError, call } from "../../api/client";
import { useApi } from "../../api/context";
import { queryKeys } from "../../api/queryKeys";
import type { Citation, Message } from "../../api/types";
import { sentence } from "../../lib/format";
import { useTenancy } from "../../tenancy/context";
import { ConnectionLost, runTurn } from "./turn";

/** A thread's history is read page by page up to this many messages. */
const MAX_PAGES = 20;

export function useThreads() {
  const api = useApi();
  const { tenant } = useTenancy();
  return useInfiniteQuery({
    queryKey: queryKeys.threads(tenant.slug),
    initialPageParam: undefined as string | undefined,
    queryFn: ({ pageParam }) =>
      call(api.GET("/v1/chat/threads", { params: { query: { cursor: pageParam } } })),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
}

export function useMessages(threadId: string | undefined) {
  const api = useApi();
  const { tenant } = useTenancy();
  return useQuery({
    queryKey: queryKeys.messages(tenant.slug, threadId ?? ""),
    enabled: threadId !== undefined,
    // Refreshed when a turn says so, never behind its back: a refresh mid-turn would show the
    // question twice, once from history and once from the turn.
    refetchOnWindowFocus: false,
    staleTime: Infinity,
    queryFn: async () => {
      const items: Message[] = [];
      let cursor: string | undefined;
      for (let page = 0; page < MAX_PAGES; page++) {
        const result = await call(
          api.GET("/v1/chat/threads/{thread_id}/messages", {
            params: { path: { thread_id: threadId ?? "" }, query: { limit: 100, cursor } },
          }),
        );
        items.push(...result.items);
        if (!result.next_cursor) break;
        cursor = result.next_cursor;
      }
      return items;
    },
  });
}

export function usePassage(citation: Citation, open: boolean) {
  const api = useApi();
  const { tenant } = useTenancy();
  return useQuery({
    queryKey: queryKeys.passage(tenant.slug, citation.chunk_id),
    enabled: open,
    queryFn: () =>
      call(
        api.GET("/v1/documents/{document_id}/chunks/{chunk_id}", {
          params: { path: { document_id: citation.document_id, chunk_id: citation.chunk_id } },
        }),
      ),
  });
}

export function useFeedback(messageId: string) {
  const api = useApi();
  return useMutation({
    mutationFn: (rating: "up" | "down") =>
      call(
        api.POST("/v1/messages/{message_id}/feedback", {
          params: { path: { message_id: messageId } },
          body: { rating },
        }),
      ),
  });
}

export function useCreateThread() {
  const api = useApi();
  return (title: string, idempotencyKey: string) =>
    call(
      api.POST("/v1/chat/threads", {
        params: { header: { "Idempotency-Key": idempotencyKey } },
        body: { title },
      }),
    );
}

/** The answer being made, shown until history has it. */
export interface Draft {
  threadId: string;
  question: string;
  /** The API stores the question before its first event; from then on history shows it. */
  questionStored: boolean;
  stage: string;
  sentences: string[];
  citations: Citation[];
  state: "streaming" | "failed";
  error?: string;
}

function failure(error: unknown): string {
  if (error instanceof ConnectionLost)
    return "The connection was lost. The answer may still appear here; send again if it does not.";
  if (error instanceof ApiError) {
    if (error.status === 404) return "This chat no longer exists.";
    if (error.problem) return sentence(error.problem.detail);
  }
  return "The answer could not be loaded.";
}

/** Sends a message and follows its answer. One turn at a time; `send` replaces a running one. */
export function useTurn() {
  const api = useApi();
  const { tenant } = useTenancy();
  const queryClient = useQueryClient();
  const [draft, setDraft] = useState<Draft | null>(null);
  const running = useRef<AbortController | null>(null);
  const following = useRef<string | null>(null); // the thread of the running turn

  /** Stops following the running turn unless it belongs to `threadId`. Call it when the open
   * chat changes, not on every render: a new chat's turn starts a moment before its route. */
  const keepOnly = useCallback((threadId: string | undefined) => {
    if (following.current === null || following.current === threadId) return;
    running.current?.abort();
    running.current = null;
    following.current = null;
    setDraft(null);
  }, []);

  useEffect(() => () => running.current?.abort(), []); // the turn goes on on the server

  const send = useCallback(
    async (threadId: string, question: string) => {
      running.current?.abort();
      const controller = new AbortController();
      running.current = controller;
      following.current = threadId;
      const current = () => running.current === controller;
      const update = (change: (d: Draft) => Draft) => {
        if (current()) setDraft((d) => (d ? change(d) : d));
      };
      const refresh = () =>
        Promise.all([
          queryClient.invalidateQueries({ queryKey: queryKeys.messages(tenant.slug, threadId) }),
          queryClient.invalidateQueries({ queryKey: queryKeys.threads(tenant.slug) }),
        ]);
      setDraft({
        threadId,
        question,
        questionStored: false,
        stage: "retrieving",
        sentences: [],
        citations: [],
        state: "streaming",
      });
      // Set from the event callback, so an object: a plain `let` reads as never changing.
      const stream = { started: false };
      try {
        const result = await runTurn({
          api,
          threadId,
          content: question,
          // Made now, kept for every resume of this send; "Send again" makes a new one.
          idempotencyKey: crypto.randomUUID(),
          signal: controller.signal,
          onEvent: (event) => {
            if (!stream.started) {
              stream.started = true;
              void refresh().then(() => {
                update((d) => ({ ...d, questionStored: true }));
              });
            }
            if (event.type === "status") update((d) => ({ ...d, stage: event.stage }));
            else if (event.type === "token")
              update((d) => ({ ...d, sentences: [...d.sentences, event.text.replace(/^ /, "")] }));
            else if (event.type === "citations") update((d) => ({ ...d, citations: event.items }));
          },
        });
        if (result.type === "done") {
          await refresh();
          if (current()) {
            running.current = null;
            following.current = null;
            setDraft(null);
          }
        } else if (result.type === "error") {
          update((d) => ({ ...d, state: "failed", error: sentence(result.problem.detail) }));
        }
      } catch (error) {
        if (controller.signal.aborted) return;
        update((d) => ({ ...d, state: "failed", error: failure(error) }));
        if (stream.started) await refresh();
      }
    },
    [api, queryClient, tenant.slug],
  );

  return { draft, send, keepOnly };
}
