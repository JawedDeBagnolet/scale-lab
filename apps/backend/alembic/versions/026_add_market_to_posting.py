"""Add market column to collections, story_collections, campagnes.

Revision ID: 026
Revises: 025
"""

from alembic import op
import sqlalchemy as sa

revision = "026"
down_revision = "025"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("collections", sa.Column("market", sa.String(10), nullable=True))
    op.add_column("story_collections", sa.Column("market", sa.String(10), nullable=True))
    op.add_column("campagnes", sa.Column("market", sa.String(10), nullable=True))


def downgrade() -> None:
    op.drop_column("campagnes", "market")
    op.drop_column("story_collections", "market")
    op.drop_column("collections", "market")
