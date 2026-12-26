import { useSearchParams } from "react-router";

import { RequirePermission } from "../../auth/RequirePermission";
import { ErrorState, Loading } from "../../components/states";
import { CollectionList, NewCollectionForm } from "./components/CollectionList";
import { DocumentTable } from "./components/DocumentTable";
import { UploadDropzone } from "./components/UploadDropzone";
import { useCollections } from "./hooks";

export function DocumentsPage() {
  const collections = useCollections();
  const [params, setParams] = useSearchParams();
  const select = (id: string) => {
    setParams({ collection: id });
  };

  let body;
  if (collections.isPending) body = <Loading label="Loading collections…" />;
  else if (collections.isError)
    body = (
      <ErrorState
        message="The collections could not be loaded."
        onRetry={() => void collections.refetch()}
      />
    );
  else {
    const list = collections.data.pages.flatMap((page) => page.items);
    const current = list.find((c) => c.id === params.get("collection")) ?? list[0];
    body = (
      <div className="documents">
        <nav aria-label="Collections">
          <h2>Collections</h2>
          {list.length === 0 ? (
            <p>No collections yet. Create one to add documents.</p>
          ) : (
            <CollectionList collections={list} selected={current?.id} />
          )}
          {collections.hasNextPage ? (
            <button
              type="button"
              disabled={collections.isFetchingNextPage}
              onClick={() => void collections.fetchNextPage()}
            >
              More collections
            </button>
          ) : null}
          <NewCollectionForm
            onCreated={(c) => {
              select(c.id);
            }}
          />
        </nav>
        {current ? (
          <section aria-labelledby="collection-name">
            <h2 id="collection-name">{current.name}</h2>
            <RequirePermission permission="documents:write">
              <UploadDropzone key={current.id} collectionId={current.id} />
            </RequirePermission>
            <DocumentTable collectionId={current.id} />
          </section>
        ) : null}
      </div>
    );
  }

  return (
    <>
      <h1>Documents</h1>
      {body}
    </>
  );
}
