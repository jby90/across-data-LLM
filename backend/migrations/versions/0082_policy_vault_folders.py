# ruff: noqa: E501
"""Add policy_vault_folders JSONB column to organizations for enterprise document directory management."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0082"
down_revision = "0081"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(
        """
        ALTER TABLE organizations
        ADD COLUMN IF NOT EXISTS policy_vault_folders JSONB NOT NULL DEFAULT '[]'::jsonb
        """
    )


def downgrade():
    op.drop_column("organizations", "policy_vault_folders")
    _ = (sa, postgresql)
