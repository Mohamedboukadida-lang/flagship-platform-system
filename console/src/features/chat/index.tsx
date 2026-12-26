import { useEffect, useState } from "react";
import { useNavigate, useParams } from "react-router";

import { Composer } from "./components/Composer";
import { MessageList } from "./components/MessageList";
import { ThreadList } from "./components/ThreadList";
import { useCreateThread, useTurn } from "./hooks";
import { titleFrom } from "./title";

export function ChatPage() {
  const { threadId } = useParams();
  const navigate = useNavigate();
  const createThread = useCreateThread();
  const { draft, send, keepOnly } = useTurn();
  const [startError, setStartError] = useState<string | null>(null);

  // Opening another chat stops following this one's answer; the server finishes it anyway.
  useEffect(() => {
    keepOnly(threadId);
  }, [threadId, keepOnly]);

  const onSend = async (question: string): Promise<boolean> => {
    setStartError(null);
    let id = threadId;
    if (id === undefined) {
      try {
        id = (await createThread(titleFrom(question), crypto.randomUUID())).id;
      } catch {
        setStartError("The chat could not be started. Try again.");
        return false;
      }
      void send(id, question); // before navigating, so the new chat's answer is followed
      void navigate(`/chat/${id}`);
    } else {
      void send(id, question);
    }
    return true;
  };

  return (
    <>
      <h1>Chat</h1>
      <div className="chat">
        <ThreadList />
        <div className="conversation">
          <MessageList
            threadId={threadId}
            draft={draft}
            onRetry={() => {
              if (draft) void send(draft.threadId, draft.question);
            }}
          />
          {startError ? <p role="alert">{startError}</p> : null}
          <Composer disabled={draft?.state === "streaming"} onSend={onSend} />
        </div>
      </div>
    </>
  );
}
