import { useInfiniteQuery, useMutation, useQuery } from "@tanstack/react-query";

import { call } from "../../api/client";
import { useApi } from "../../api/context";
import { queryKeys } from "../../api/queryKeys";
import type { Candidate, FailureCode } from "../../api/types";
import { useTenancy } from "../../tenancy/context";

// In the order of the spec's taxonomy (section 13); the last four get detectors in M5 to M7.
export const FAILURE_CODES: FailureCode[] = [
  "RETRIEVAL_MISS",
  "UNSUPPORTED_CLAIM",
  "SCHEMA_VIOLATION",
  "PROVIDER_ERROR",
  "WRONG_ANSWER",
  "TOOL_ARG_ERROR",
  "GUARDRAIL_BLOCK",
  "BUDGET_EXCEEDED",
  "LOOP",
];

export const PURPOSES = ["rag.rewrite", "rag.answer"];

/** The list's filters, as the address holds them: dates are local days (yyyy-mm-dd). */
export interface Filters {
  failure?: FailureCode;
  purpose?: string;
  from?: string;
  to?: string;
}

export function readFilters(params: URLSearchParams): Filters {
  const failure = params.get("failure");
  const purpose = params.get("purpose");
  const day = (name: string) => {
    const value = params.get(name);
    return value && /^\d{4}-\d{2}-\d{2}$/.test(value) ? value : undefined;
  };
  return {
    failure: FAILURE_CODES.find((code) => code === failure),
    purpose: purpose && PURPOSES.includes(purpose) ? purpose : undefined,
    from: day("from"),
    to: day("to"),
  };
}

/** The start of a local day as an instant; `to` covers its whole day. */
function startOfDay(day: string, plusDays = 0): string {
  const start = new Date(`${day}T00:00`); // a date-time without an offset is local time
  start.setDate(start.getDate() + plusDays);
  return start.toISOString();
}

export function toQuery(filters: Filters) {
  return {
    failure: filters.failure,
    purpose: filters.purpose,
    since: filters.from ? startOfDay(filters.from) : undefined,
    until: filters.to ? startOfDay(filters.to, 1) : undefined,
  };
}

export function useTraces(filters: Filters) {
  const api = useApi();
  const { tenant } = useTenancy();
  const query = toQuery(filters);
  return useInfiniteQuery({
    queryKey: queryKeys.traces(tenant.slug, { ...filters }),
    initialPageParam: undefined as string | undefined,
    queryFn: ({ pageParam }) =>
      call(api.GET("/v1/traces", { params: { query: { ...query, cursor: pageParam } } })),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
}

export function useTrace(traceId: string) {
  const api = useApi();
  const { tenant } = useTenancy();
  return useQuery({
    queryKey: queryKeys.trace(tenant.slug, traceId),
    queryFn: () =>
      call(api.GET("/v1/traces/{trace_id}", { params: { path: { trace_id: traceId } } })),
  });
}

export interface Promoted {
  candidate: Candidate;
  /** False when the trace was promoted before: the API returns that candidate unchanged. */
  created: boolean;
}

/** Promoting is idempotent by trace, so a double click or a retry stores one candidate. */
export function usePromote(traceId: string) {
  const api = useApi();
  return useMutation({
    mutationFn: async (body: { failure?: FailureCode; note: string }): Promise<Promoted> => {
      const pending = api.POST("/v1/traces/{trace_id}/promote", {
        params: { path: { trace_id: traceId } },
        body,
      });
      const candidate = await call(pending);
      return { candidate, created: (await pending).response.status === 201 };
    },
  });
}
