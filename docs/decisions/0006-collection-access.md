# 0006: Who may read and write a collection

Status: accepted, 2026-12-14 (M1 slice 5).

## Decision

| Collection | Read (`documents:read`) | Upload (`documents:write`) |
| --- | --- | --- |
| `tenant` | Every member | Every member |
| `restricted` | Users with a grant | Users with a grant where `can_write` |
| Any, with `collections:manage` | Yes | Yes |

- `collections:manage` is a new permission, held by admins only. Endpoints check it, never the role.
- Whoever creates a restricted collection gets a write grant, so the creator is never locked out of their own collection.
- A collection or document the caller cannot see answers 404, exactly like another tenant's. Seeing a collection without write access answers 403.
- The rule is one SQL function, `collection_access(visibility, collection, user, manage, write)` (migration `0004`). The API uses it now; the retrieval query in M2 must use the same function, so a restricted collection can never leak through search.

## Why

The spec says "`documents:write` in granted collections" and "checked in retrieval SQL" but does not say who sees a restricted collection or who grants access. The table above is the smallest rule that keeps restricted content to the people named on it, while ordinary collections stay open to the whole tenant.

## Alternatives

- Enforce grants with row-level security: grants depend on the user, and policies here are per tenant (ADR 0002). Mixing the two would make every chunk query pay for a grant lookup and make the isolation gate harder to reason about.
- Restricted collections invisible even to admins: an admin could then neither manage nor delete them, and tenant deletion and audit (M8) need a role that sees everything.
- Check access in Python after loading rows: easy to forget in one query, and useless for retrieval, which must filter inside SQL.

## Consequences

The function is not `SECURITY DEFINER`: it runs as the caller, so row-level security still limits the grants it sees to the session's tenant (tested). There is no endpoint yet to add or remove grants; that arrives with member management.
