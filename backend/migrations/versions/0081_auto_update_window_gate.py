# ruff: noqa: E501
"""Add global auto_update_windows gate table (default silent/off; super admin may enable for 72h)."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0081"
down_revision = "0080"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "auto_update_windows",
        sa.Column("key", sa.String(length=32), primary_key=True),
        sa.Column("enabled_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("duration_hours", sa.Integer(), nullable=False, server_default=sa.text("72")),
        sa.Column(
            "updated_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("updated_by_name", sa.String(length=120), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.execute(
        """DO $$ BEGIN
            IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'cyshuhe_app') THEN
                GRANT SELECT, INSERT, UPDATE, DELETE ON auto_update_windows TO cyshuhe_app;
            END IF;
        END $$;"""
    )


def downgrade():
    op.drop_table("auto_update_windows")
