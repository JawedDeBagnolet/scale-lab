"""Add market column to story_planners.

Revision ID: 027
Revises: 026
"""

from alembic import op
import sqlalchemy as sa

revision = "027"
down_revision = "026"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("story_planners", sa.Column("market", sa.String(10), nullable=True))


def downgrade() -> None:
    op.drop_column("story_planners", "market")
