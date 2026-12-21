"""change landing_page_id from UUID to String

Revision ID: 031
Revises: 030
"""
from alembic import op
import sqlalchemy as sa

revision = "031"
down_revision = "030"
branch_labels = None
depends_on = None


def upgrade():
    op.alter_column(
        "tracked_links",
        "landing_page_id",
        type_=sa.String(100),
        existing_type=sa.dialects.postgresql.UUID(),
        existing_nullable=True,
        postgresql_using="landing_page_id::text",
    )


def downgrade():
    op.alter_column(
        "tracked_links",
        "landing_page_id",
        type_=sa.dialects.postgresql.UUID(),
        existing_type=sa.String(100),
        existing_nullable=True,
        postgresql_using="landing_page_id::uuid",
    )
