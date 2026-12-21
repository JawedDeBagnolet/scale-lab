"""create click_events table for analytics

Revision ID: 032
Revises: 031
"""

from alembic import op
import sqlalchemy as sa

revision = "032"
down_revision = "031"


def upgrade():
    op.create_table(
        "click_events",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("link_id", sa.String(100), nullable=False, index=True),
        sa.Column("clicked_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("country", sa.String(2), nullable=True),
        sa.Column("city", sa.String(100), nullable=True),
        sa.Column("device", sa.String(20), nullable=True),
        sa.Column("browser", sa.String(30), nullable=True),
        sa.Column("referrer", sa.String(200), nullable=True),
        sa.Column("is_unique", sa.Boolean, server_default="false", nullable=False),
        sa.Column("is_bot", sa.Boolean, server_default="false", nullable=False),
        sa.Column("button_idx", sa.SmallInteger, nullable=True),
    )
    # Composite index for fast date-range queries per link
    op.create_index("idx_clicks_link_date", "click_events", ["link_id", "clicked_at"])


def downgrade():
    op.drop_index("idx_clicks_link_date")
    op.drop_table("click_events")
