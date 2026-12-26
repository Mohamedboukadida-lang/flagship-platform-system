import { ApiError } from "../../../api/client";
import { ErrorState, Loading } from "../../../components/states";
import { type Draft, useMessages } from "../hooks";
import { Answer } from "./Answer";
import { FeedbackButtons } from "./FeedbackButtons";

const STAGES: Record<string, string> = {
  retrieving: "Searching your documents…",
  generating: "Writing and checking the answer…",
};

function Question({ text }: { text: string }) {
  return (
    <article className="message user" aria-label="You">
      <p>{text}</p>
    </article>
  );
}

/** The answer being made. Its text comes only once it is checked (ADR 0014), so until then a
 * stage label says what is happening. */
function DraftView({ draft, onRetry }: { draft: Draft; onRetry: () => void }) {
  return (
    <>
      {draft.questionStored ? null : <Question text={draft.question} />}
      <article className="message assistant" aria-label="Answer" aria-busy={draft.state === "streaming"}>
        <div aria-live="polite">
          {draft.sentences.length > 0 ? (
            <Answer sentences={draft.sentences} content="" citations={draft.citations} />
          ) : null}
        </div>
        {draft.state === "streaming" && draft.sentences.length === 0 ? (
          <p role="status" className="stage">
            {STAGES[draft.stage] ?? "Working…"}
          </p>
        ) : null}
        {draft.state === "failed" ? (
          <div role="alert" className="failed">
            <p>{draft.error}</p>
            <button type="button" onClick={onRetry}>
              Send again
            </button>
          </div>
        ) : null}
      </article>
    </>
  );
}

export function MessageList({
  threadId,
  draft,
  onRetry,
}: {
  threadId: string | undefined;
  draft: Draft | null;
  onRetry: () => void;
}) {
  const messages = useMessages(threadId);
  const ownDraft = draft && draft.threadId === threadId ? draft : null;

  let history;
  if (threadId === undefined) history = null;
  else if (messages.isPending) history = <Loading label="Loading the chat…" />;
  else if (messages.isError)
    history =
      messages.error instanceof ApiError && messages.error.status === 404 ? (
        <p>This chat could not be found.</p>
      ) : (
        <ErrorState message="The chat could not be loaded." onRetry={() => void messages.refetch()} />
      );
  else
    history = messages.data.map((m) =>
      m.role === "user" ? (
        <Question key={m.id} text={m.content} />
      ) : (
        <article key={m.id} className="message assistant" aria-label="Answer">
          <Answer sentences={m.sentences ?? []} content={m.content} citations={m.citations ?? []} />
          <FeedbackButtons messageId={m.id} />
        </article>
      ),
    );

  const empty = !ownDraft && (threadId === undefined || (messages.isSuccess && messages.data.length === 0));
  return (
    <section aria-label="Messages" className="messages">
      {history}
      {empty ? <p className="empty">Ask a question about your documents. Answers cite the passages they use.</p> : null}
      {ownDraft ? <DraftView draft={ownDraft} onRetry={onRetry} /> : null}
    </section>
  );
}
