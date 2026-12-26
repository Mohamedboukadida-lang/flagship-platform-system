import { NavLink } from "react-router";

import { ErrorState, Loading } from "../../../components/states";
import { formatDateTime } from "../../../lib/format";
import { useThreads } from "../hooks";

export function ThreadList() {
  const threads = useThreads();
  let body;
  if (threads.isPending) body = <Loading label="Loading chats…" />;
  else if (threads.isError)
    body = <ErrorState message="The chats could not be loaded." onRetry={() => void threads.refetch()} />;
  else {
    const items = threads.data.pages.flatMap((page) => page.items);
    body =
      items.length === 0 ? (
        <p>No chats yet.</p>
      ) : (
        <ul className="threads">
          {items.map((t) => (
            <li key={t.id}>
              <NavLink to={`/chat/${t.id}`}>{t.title || "Untitled chat"}</NavLink>
              <span className="when">{formatDateTime(t.updated_at)}</span>
            </li>
          ))}
        </ul>
      );
  }
  return (
    <nav aria-label="Chats">
      <h2>Chats</h2>
      <NavLink to="/chat" end className="new-chat">
        New chat
      </NavLink>
      {body}
      {threads.hasNextPage ? (
        <button type="button" disabled={threads.isFetchingNextPage} onClick={() => void threads.fetchNextPage()}>
          More chats
        </button>
      ) : null}
    </nav>
  );
}
