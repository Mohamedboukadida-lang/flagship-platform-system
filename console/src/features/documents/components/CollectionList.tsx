import { type SubmitEvent, useState } from "react";
import { Link } from "react-router";

import { ApiError } from "../../../api/client";
import type { Collection } from "../../../api/types";
import { RequirePermission } from "../../../auth/RequirePermission";
import { sentence } from "../../../lib/format";
import { useCreateCollection } from "../hooks";

export function CollectionList({
  collections,
  selected,
}: {
  collections: Collection[];
  selected: string | undefined;
}) {
  return (
    <ul className="collections">
      {collections.map((c) => (
        <li key={c.id}>
          <Link
            to={{ search: `?collection=${c.id}` }}
            aria-current={c.id === selected ? "true" : undefined}
          >
            {c.name}
          </Link>
          {c.visibility === "restricted" ? <span className="badge">Restricted</span> : null}
        </li>
      ))}
    </ul>
  );
}

export function NewCollectionForm({ onCreated }: { onCreated: (collection: Collection) => void }) {
  const [name, setName] = useState("");
  const [visibility, setVisibility] = useState<"tenant" | "restricted">("tenant");
  const create = useCreateCollection((collection) => {
    setName("");
    onCreated(collection);
  });

  const submit = (event: SubmitEvent) => {
    event.preventDefault();
    if (name.trim()) create.mutate({ name: name.trim(), visibility });
  };

  const error = create.error;
  return (
    <RequirePermission permission="documents:write">
      <form onSubmit={submit} className="new-collection" aria-label="New collection">
        <label>
          Name{" "}
          <input
            value={name}
            maxLength={200}
            required
            onChange={(event) => {
              setName(event.target.value);
            }}
          />
        </label>
        <label>
          Who can see it{" "}
          <select
            value={visibility}
            onChange={(event) => {
              setVisibility(event.target.value === "restricted" ? "restricted" : "tenant");
            }}
          >
            <option value="tenant">Everyone in the tenant</option>
            <option value="restricted">Only people given access</option>
          </select>
        </label>
        <button type="submit" disabled={create.isPending}>
          Create collection
        </button>
        {error ? (
          <p role="alert">
            {error instanceof ApiError && error.problem
              ? sentence(error.problem.detail)
              : "The collection could not be created."}
          </p>
        ) : null}
      </form>
    </RequirePermission>
  );
}
