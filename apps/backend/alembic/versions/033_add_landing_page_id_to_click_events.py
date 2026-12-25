"""Add landing_page_id to click_events

Revision ID: 033
Revises: 032
"""
from alembic import op
import sqlalchemy as sa

revision = "033"
down_revision = "032"

def upgrade():
    op.add_column("click_events", sa.Column("landing_page_id", sa.String(100), nullable=True))
    op.create_index("idx_clicks_lp", "click_events", ["landing_page_id", "clicked_at"])

def downgrade():
    op.drop_index("idx_clicks_lp", table_name="click_events")
    op.drop_column("click_events", "landing_page_id")
