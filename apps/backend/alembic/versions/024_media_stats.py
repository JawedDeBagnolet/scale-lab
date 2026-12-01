"""media_stats table for per-post insight snapshots

Revision ID: 024
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = "024"
down_revision = "023"


def upgrade():
    op.create_table(
        "media_stats",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("compte_id", UUID(as_uuid=True), sa.ForeignKey("comptes.id", ondelete="CASCADE"), nullable=False),
        sa.Column("media_pk", sa.String(30), nullable=False),
        sa.Column("date", sa.Date, nullable=False),
        # Scraper data (refreshed every 15 min)
        sa.Column("views", sa.Integer, server_default="0"),
        sa.Column("likes", sa.Integer, server_default="0"),
        sa.Column("comments", sa.Integer, server_default="0"),
        sa.Column("saves", sa.Integer, server_default="0"),
        sa.Column("reshares", sa.Integer, server_default="0"),
        # Own-account insights data (refreshed 1x/day)
        sa.Column("reach", sa.Integer, server_default="0"),
        sa.Column("impressions", sa.Integer, server_default="0"),
        sa.Column("profile_visits", sa.Integer, server_default="0"),
        sa.Column("follows", sa.Integer, server_default="0"),
        sa.Column("shares", sa.Integer, server_default="0"),
        # Meta
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()")),
        sa.UniqueConstraint("compte_id", "media_pk", "date", name="uq_media_stats_compte_media_date"),
    )
    op.create_index("ix_media_stats_compte_date", "media_stats", ["compte_id", "date"])
    op.create_index("ix_media_stats_media_pk", "media_stats", ["media_pk"])


def downgrade():
    op.drop_table("media_stats")
