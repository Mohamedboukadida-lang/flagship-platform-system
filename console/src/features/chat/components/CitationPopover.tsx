import { useEffect, useId, useRef } from "react";

import { ApiError } from "../../../api/client";
import type { Citation } from "../../../api/types";
import { ErrorState, Loading } from "../../../components/states";
import { usePassage } from "../hooks";

/** The cited passage, loaded when opened: it shows the text as it is now. */
export function CitationPopover({
  citation,
  number,
  onClose,
}: {
  citation: Citation;
  number: number;
  onClose: () => void;
}) {
  const passage = usePassage(citation, true);
  const heading = useId();
  const panel = useRef<HTMLElement>(null);

  useEffect(() => {
    panel.current?.focus();
  }, []);

  let body;
  if (passage.isPending) body = <Loading label="Loading the passage…" />;
  else if (passage.isError)
    body =
      passage.error instanceof ApiError && passage.error.status === 404 ? (
        <p>This source is no longer available: it was changed, removed or made private.</p>
      ) : (
        <ErrorState message="The passage could not be loaded." onRetry={() => void passage.refetch()} />
      );
  else
    body = (
      <>
        {passage.data.heading_path ? <p className="heading-path">{passage.data.heading_path}</p> : null}
        <blockquote>{passage.data.content}</blockquote>
        {passage.data.current ? null : (
          <p className="note">The document has a newer version; this is the passage the answer used.</p>
        )}
      </>
    );

  return (
    <section
      ref={panel}
      role="dialog"
      aria-labelledby={heading}
      tabIndex={-1}
      className="citation"
      onKeyDown={(event) => {
        if (event.key === "Escape") onClose();
      }}
    >
      <h3 id={heading}>
        Source {number}: {citation.title}
      </h3>
      {body}
      <button type="button" onClick={onClose}>
        Close
      </button>
    </section>
  );
}
