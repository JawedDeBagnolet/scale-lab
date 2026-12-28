"""Add following_cursor and following_exhausted to veille_sources."""

from alembic import op
import sqlalchemy as sa

revision = "035"
down_revision = "034"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("veille_sources", sa.Column("following_cursor", sa.String(200), nullable=True))
    op.add_column("veille_sources", sa.Column("following_exhausted", sa.Boolean(), server_default="false", nullable=False))


def downgrade():
    op.drop_column("veille_sources", "following_exhausted")
    op.drop_column("veille_sources", "following_cursor")
