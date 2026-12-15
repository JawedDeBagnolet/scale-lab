"""add plateforme and content_type to medias table

Revision ID: 025
Revises: 024
"""

from alembic import op
import sqlalchemy as sa

revision = "025"
down_revision = "024"


def upgrade():
    op.add_column("medias", sa.Column("plateforme", sa.String(10), server_default="ig"))
    op.add_column("medias", sa.Column("content_type", sa.String(20), nullable=True))


def downgrade():
    op.drop_column("medias", "content_type")
    op.drop_column("medias", "plateforme")
