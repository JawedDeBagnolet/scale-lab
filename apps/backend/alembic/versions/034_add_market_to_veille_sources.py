"""add market to veille_sources

Revision ID: 034
Revises: 033
"""
from alembic import op
import sqlalchemy as sa

revision = "034"
down_revision = "033"


def upgrade():
    op.add_column("veille_sources", sa.Column("market", sa.String(10), nullable=True))


def downgrade():
    op.drop_column("veille_sources", "market")
