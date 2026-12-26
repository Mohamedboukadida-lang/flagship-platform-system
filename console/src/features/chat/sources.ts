import type { Citation } from "../../api/types";

/** Sources numbered in order of first citation, one number per passage. */
export function numberSources(citations: Citation[]): Map<string, number> {
  const numbers = new Map<string, number>();
  for (const c of [...citations].sort((a, b) => a.sentence - b.sentence)) {
    if (!numbers.has(c.chunk_id)) numbers.set(c.chunk_id, numbers.size + 1);
  }
  return numbers;
}

/** One citation per passage, in the order given. */
export function distinctPassages(citations: Citation[]): Citation[] {
  const seen = new Set<string>();
  return citations.filter((c) => {
    if (seen.has(c.chunk_id)) return false;
    seen.add(c.chunk_id);
    return true;
  });
}
