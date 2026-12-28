import type { FailureCode } from "../../api/types";

// What each code means, for the badge's title and the filter (spec section 13).
export const MEANINGS: Record<FailureCode, string> = {
  RETRIEVAL_MISS: "Retrieval found nothing good enough",
  UNSUPPORTED_CLAIM: "A sentence was dropped for lack of a source",
  SCHEMA_VIOLATION: "The model's output did not fit its schema",
  PROVIDER_ERROR: "The model provider failed",
  WRONG_ANSWER: "A user rated the answer not helpful",
  TOOL_ARG_ERROR: "A tool was called with bad arguments",
  GUARDRAIL_BLOCK: "A guardrail blocked the request",
  BUDGET_EXCEEDED: "The tenant's budget ran out",
  LOOP: "An agent repeated itself",
};
