"""Quotations: payment terms and shipment method

Revision ID: s164_quotation_terms
Revises: s163_customer_contact_ship
Create Date: 2026-12-29
"""
import sqlalchemy as sa
from alembic import op

revision = 's164_quotation_terms'
down_revision = 's163_customer_contact_ship'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('sales_quotes', sa.Column('payment_term_days', sa.Integer()))
    op.add_column('sales_quotes', sa.Column('shipment_method', sa.String(10)))


def downgrade() -> None:
    op.drop_column('sales_quotes', 'shipment_method')
    op.drop_column('sales_quotes', 'payment_term_days')
