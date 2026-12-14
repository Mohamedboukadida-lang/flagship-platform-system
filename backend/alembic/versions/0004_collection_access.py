"""Collection access rule as one SQL function (ADR 0006).

Revision ID: 0004
Revises: 0003

The API and, from M2, the retrieval query both decide who may read or write a collection.
One definition in the database keeps them from drifting apart. The function is not
SECURITY DEFINER: it runs as the caller, so row-level security still limits the grants it
can see to the session's tenant.
"""

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

SIGNATURE = "collection_access(text, uuid, uuid, boolean, boolean)"

UPGRADE = [
    """
    CREATE FUNCTION collection_access(
      p_visibility text, p_collection uuid, p_user uuid, p_manage boolean, p_write boolean
    ) RETURNS boolean
    LANGUAGE sql STABLE SET search_path = pg_catalog, public AS $$
      SELECT p_visibility = 'tenant'
          OR p_manage
          OR EXISTS (
               SELECT 1 FROM collection_grants g
                WHERE g.collection_id = p_collection AND g.user_id = p_user
                  AND (g.can_write OR NOT p_write)
             )
    $$
    """,
    f"ALTER FUNCTION {SIGNATURE} OWNER TO lotse_owner",
    f"REVOKE ALL ON FUNCTION {SIGNATURE} FROM PUBLIC",
    f"GRANT EXECUTE ON FUNCTION {SIGNATURE} TO lotse_app",
]

DOWNGRADE = [f"DROP FUNCTION {SIGNATURE}"]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
