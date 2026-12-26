// The one component that renders model output (spec section 15). It builds React elements
// from a small inline subset, so nothing the model writes is ever parsed as HTML (ADR 0016).
import type { ReactNode } from "react";

// `code`, **bold**, *italic* or _italic_. Not nested; anything else is text. As in
// CommonMark, `_` inside a word (snake_case) is not emphasis.
const INLINE =
  /`([^`\n]+)`|\*\*([^*\n]+)\*\*|\*([^*\s][^*\n]*)\*|(?<![\p{L}\p{N}])_([^_\s][^_\n]*)_(?![\p{L}\p{N}])/gu;

export function Markdown({ text }: { text: string }) {
  const parts: ReactNode[] = [];
  let last = 0;
  for (const match of text.matchAll(INLINE)) {
    if (match.index > last) parts.push(text.slice(last, match.index));
    const [, code, bold, star, underscore] = match;
    const key = match.index;
    if (code !== undefined) parts.push(<code key={key}>{code}</code>);
    else if (bold !== undefined) parts.push(<strong key={key}>{bold}</strong>);
    else parts.push(<em key={key}>{star ?? underscore}</em>);
    last = match.index + match[0].length;
  }
  if (last < text.length) parts.push(text.slice(last));
  return <>{parts}</>;
}
