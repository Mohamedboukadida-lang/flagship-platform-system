"""The caller's tenants from the identity provider's subject alone (M3, the console).

Revision ID: 0008
Revises: 0007

After login the console knows the token but not a tenant, and every tenant route needs
X-Tenant. This function lists the memberships of the user with that `oidc_sub`, like
list_user_tenants (0001) does by user id. It only reads: an unknown subject gets no rows and
no user row is created, which resolve_membership still does on the first tenant request.
Reached only by lotse_platform, as the other platform functions (ADR 0002).
"""

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

UPGRADE = [
    """
    CREATE FUNCTION list_subject_tenants(p_sub text)
    RETURNS TABLE (tenant_id uuid, slug text, name text, role text)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT t.id, t.slug, t.name, m.role
      FROM users u
      JOIN memberships m ON m.user_id = u.id
      JOIN tenants t ON t.id = m.tenant_id
      WHERE u.oidc_sub = p_sub AND t.status = 'active'
      ORDER BY t.slug
    $$
    """,
    "ALTER FUNCTION list_subject_tenants(text) OWNER TO lotse_owner",
    # Functions are executable by PUBLIC unless revoked.
    "REVOKE ALL ON FUNCTION list_subject_tenants(text) FROM PUBLIC",
    "GRANT EXECUTE ON FUNCTION list_subject_tenants(text) TO lotse_platform",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP FUNCTION list_subject_tenants(text)")
