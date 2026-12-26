import { useInfiniteQuery, useMutation, useQueryClient } from "@tanstack/react-query";

import { call } from "../../api/client";
import { useApi } from "../../api/context";
import { queryKeys } from "../../api/queryKeys";
import type { Collection, DocumentPage } from "../../api/types";
import { useTenancy } from "../../tenancy/context";

export const POLL_MS = 2000;

/** Poll while any document is being ingested; `pending` waits for an upload and may never move. */
export function pollInterval(pages: DocumentPage[] | undefined): number | false {
  const busy = pages?.some((page) => page.items.some((d) => d.status === "processing"));
  return busy ? POLL_MS : false;
}

export function useCollections() {
  const api = useApi();
  const { tenant } = useTenancy();
  return useInfiniteQuery({
    queryKey: queryKeys.collections(tenant.slug),
    initialPageParam: undefined as string | undefined,
    queryFn: ({ pageParam }) =>
      call(api.GET("/v1/collections", { params: { query: { cursor: pageParam } } })),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
}

export function useDocuments(collectionId: string) {
  const api = useApi();
  const { tenant } = useTenancy();
  return useInfiniteQuery({
    queryKey: queryKeys.documents(tenant.slug, collectionId),
    initialPageParam: undefined as string | undefined,
    queryFn: ({ pageParam }) =>
      call(
        api.GET("/v1/collections/{collection_id}/documents", {
          params: { path: { collection_id: collectionId }, query: { cursor: pageParam } },
        }),
      ),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    refetchInterval: (query) => pollInterval(query.state.data?.pages),
  });
}

export function useCreateCollection(onCreated: (collection: Collection) => void) {
  const api = useApi();
  const { tenant } = useTenancy();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: { name: string; visibility: "tenant" | "restricted" }) =>
      call(api.POST("/v1/collections", { body })),
    onSuccess: async (collection) => {
      await queryClient.invalidateQueries({ queryKey: queryKeys.collections(tenant.slug) });
      onCreated(collection);
    },
  });
}

export function useRefreshDocuments(collectionId: string) {
  const { tenant } = useTenancy();
  const queryClient = useQueryClient();
  return () =>
    queryClient.invalidateQueries({ queryKey: queryKeys.documents(tenant.slug, collectionId) });
}
