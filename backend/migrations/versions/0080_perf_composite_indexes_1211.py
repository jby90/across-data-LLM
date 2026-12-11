# ruff: noqa: E501
"""Add lightweight composite B-tree indexes for 46-country expanded regulation corpus on low-RAM cloud hosts."""

from alembic import op

revision = "0080"
down_revision = "0079"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_documents_country_relevance "
        "ON documents (country_code, relevance)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_document_versions_doc_state_ver "
        "ON document_versions (document_id, state, version_no DESC, parse_revision DESC)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_kg_edges_country_status "
        "ON kg_edges (country_code, review_status)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_kg_nodes_country_status "
        "ON kg_nodes (country_code, review_status)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_clause_translations_current_status "
        "ON clause_translations (clause_id, quality_check_passed, review_status) "
        "WHERE is_current = true"
    )


def downgrade():
    op.execute("DROP INDEX IF EXISTS ix_clause_translations_current_status")
    op.execute("DROP INDEX IF EXISTS ix_kg_nodes_country_status")
    op.execute("DROP INDEX IF EXISTS ix_kg_edges_country_status")
    op.execute("DROP INDEX IF EXISTS ix_document_versions_doc_state_ver")
    op.execute("DROP INDEX IF EXISTS ix_documents_country_relevance")
