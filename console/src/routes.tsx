import { Navigate, Route, Routes } from "react-router";

import { RequirePermission } from "./auth/RequirePermission";
import { ChatPage } from "./features/chat";
import { DocumentsPage } from "./features/documents";
import { TracesPage } from "./features/traces";
import { Shell } from "./Shell";

function NotAllowed() {
  return <p role="alert">You do not have access to this page in this tenant.</p>;
}

function NotFound() {
  return (
    <>
      <h1>Page not found</h1>
      <p>There is no page at this address.</p>
    </>
  );
}

export function AppRoutes() {
  return (
    <Routes>
      <Route element={<Shell />}>
        <Route index element={<Navigate to="/chat" replace />} />
        <Route
          path="chat/:threadId?"
          element={
            <RequirePermission permission="chat:use" fallback={<NotAllowed />}>
              <ChatPage />
            </RequirePermission>
          }
        />
        <Route
          path="documents"
          element={
            <RequirePermission permission="documents:read" fallback={<NotAllowed />}>
              <DocumentsPage />
            </RequirePermission>
          }
        />
        <Route
          path="traces/:traceId?"
          element={
            <RequirePermission permission="traces:read" fallback={<NotAllowed />}>
              <TracesPage />
            </RequirePermission>
          }
        />
        <Route path="*" element={<NotFound />} />
      </Route>
    </Routes>
  );
}
