"""add dns_status to domains

Revision ID: 029
Revises: 028
"""
from alembic import op
import sqlalchemy as sa

revision = "029"
down_revision = "028"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("domains", sa.Column("dns_status", sa.String(20), nullable=True))
    op.add_column("domains", sa.Column("dns_error", sa.String(500), nullable=True))


def downgrade():
    op.drop_column("domains", "dns_error")
    op.drop_column("domains", "dns_status")
