"""Quotation lines keep the product cost they were priced on (empty on older lines)

Revision ID: s167_quotation_line_cost
Revises: s166_quotation_statuses
Create Date: 2026-12-30
"""
import sqlalchemy as sa
from alembic import op

revision = 's167_quotation_line_cost'
down_revision = 's166_quotation_statuses'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('sales_quote_items', sa.Column('unit_cost', sa.Numeric(18, 2), nullable=True))


def downgrade() -> None:
    op.drop_column('sales_quote_items', 'unit_cost')
