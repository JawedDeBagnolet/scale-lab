"""add landing_page_id to tracked_links

Revision ID: 030
Revises: 029
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = "030"
down_revision = "029"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("tracked_links", sa.Column("landing_page_id", UUID(as_uuid=True), nullable=True))


def downgrade():
    op.drop_column("tracked_links", "landing_page_id")
