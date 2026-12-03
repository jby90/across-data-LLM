# ruff: noqa: E501
"""Add enterprise custom model configuration columns, built-in redaction flag, and enterprise_policy_docs vault with tenant RLS."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0079"
down_revision = "0078"
branch_labels = None
depends_on = None

SCOPE = "current_setting('app.scope', true)"
ORG = "NULLIF(current_setting('app.org_id', true),'')::uuid"
ADMIN = f"{SCOPE} IN ('platform','reviewer','system')"
PUBLIC_AUDIT = (
    "'documents','document_versions','clauses','clause_translations',"
    "'kg_nodes','kg_edges','kg_country','glossary_terms','source_sites','agent_workflow_configs'"
)


def upgrade():
    # 1. Enterprise custom LLM endpoint & built-in automotive redaction columns on organizations
    op.add_column(
        "organizations",
        sa.Column("builtin_redaction_enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
    )
    op.add_column(
        "organizations",
        sa.Column("custom_llm_enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.add_column(
        "organizations",
        sa.Column("custom_llm_provider", sa.String(length=32), nullable=False, server_default=sa.text("'deepseek'")),
    )
    op.add_column("organizations", sa.Column("custom_llm_base_url", sa.String(length=500), nullable=True))
    op.add_column("organizations", sa.Column("custom_llm_model", sa.String(length=120), nullable=True))
    op.add_column("organizations", sa.Column("custom_llm_api_key_enc", sa.String(length=1024), nullable=True))
    op.add_column("organizations", sa.Column("custom_llm_key_hint", sa.String(length=32), nullable=True))
    op.add_column("organizations", sa.Column("custom_llm_updated_at", sa.DateTime(timezone=True), nullable=True))

    # Stamp organization_llm_config audit rows with target_id as org_id (matching organization_redaction)
    op.execute(
        f"""CREATE OR REPLACE FUNCTION assign_audit_tenant() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
            IF NEW.target_type IN ('organization_redaction', 'organization_llm_config') THEN NEW.org_id=NEW.target_id;
            ELSIF NEW.target_type IN ({PUBLIC_AUDIT}) THEN NEW.org_id=NULL;
            ELSIF NEW.org_id IS NULL THEN NEW.org_id={ORG}; END IF;
            RETURN NEW;
        END $$;"""
    )

    # 2. Enterprise Compliance Policy Vault (`enterprise_policy_docs`) with strict tenant RLS
    op.create_table(
        "enterprise_policy_docs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "org_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("category", sa.String(length=64), nullable=False, server_default="数据安全管理制度"),
        sa.Column("mime", sa.String(length=120), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("pages", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("readable", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("note", sa.String(length=255), nullable=True),
        sa.Column(
            "created_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("org_id", "sha256", name="uq_enterprise_policy_docs_org_sha"),
    )
    op.create_index("ix_enterprise_policy_docs_org_id", "enterprise_policy_docs", ["org_id"])

    op.execute("ALTER TABLE enterprise_policy_docs ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE enterprise_policy_docs FORCE ROW LEVEL SECURITY")
    via = f"{ADMIN} OR ({SCOPE}='tenant' AND org_id={ORG})"
    op.execute(f"CREATE POLICY tenant_access ON enterprise_policy_docs USING ({via}) WITH CHECK ({via})")
    op.execute(
        """DO $$ BEGIN
            IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'cyshuhe_app') THEN
                GRANT SELECT, INSERT, UPDATE, DELETE ON enterprise_policy_docs TO cyshuhe_app;
            END IF;
        END $$;"""
    )


def downgrade():
    op.drop_index("ix_enterprise_policy_docs_org_id", table_name="enterprise_policy_docs")
    op.drop_table("enterprise_policy_docs")
    for col in (
        "custom_llm_updated_at",
        "custom_llm_key_hint",
        "custom_llm_api_key_enc",
        "custom_llm_model",
        "custom_llm_base_url",
        "custom_llm_provider",
        "custom_llm_enabled",
        "builtin_redaction_enabled",
    ):
        op.drop_column("organizations", col)
