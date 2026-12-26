import { Fragment, useRef, useState } from "react";

import type { Citation } from "../../../api/types";
import { Markdown } from "../../../components/Markdown";
import { distinctPassages, numberSources } from "../sources";
import { CitationPopover } from "./CitationPopover";

/**
 * An answer, with each sentence's source markers after it. Without sentences (an answer stored
 * before they were recorded) the text is one block and its sources follow it.
 */
export function Answer({ sentences, content, citations }: { sentences: string[]; content: string; citations: Citation[] }) {
  const numbers = numberSources(citations);
  const [open, setOpen] = useState<Citation | null>(null);
  const opener = useRef<HTMLButtonElement | null>(null);

  const markers = (cited: Citation[]) => {
    return distinctPassages(cited).map((c) => {
        const n = numbers.get(c.chunk_id) ?? 0;
        const expanded = open?.chunk_id === c.chunk_id;
        return (
          <sup key={c.chunk_id}>
            <button
              type="button"
              className="marker"
              aria-expanded={expanded}
              aria-label={`Source ${String(n)}: ${c.title}`}
              onClick={(event) => {
                opener.current = event.currentTarget;
                setOpen(expanded ? null : c);
              }}
            >
              {n}
            </button>
          </sup>
        );
      });
  };

  const close = () => {
    setOpen(null);
    opener.current?.focus();
  };

  return (
    <>
      <p>
        {sentences.length > 0 ? (
          sentences.map((text, i) => (
            <Fragment key={i}>
              {i > 0 ? " " : null}
              <Markdown text={text} />
              {markers(citations.filter((c) => c.sentence === i))}
            </Fragment>
          ))
        ) : (
          <>
            <Markdown text={content} />
            {markers(citations)}
          </>
        )}
      </p>
      {open ? <CitationPopover key={open.chunk_id} citation={open} number={numbers.get(open.chunk_id) ?? 0} onClose={close} /> : null}
    </>
  );
}
