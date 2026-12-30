"""Customers: a new customer is a draft until all its tabs are filled in

Revision ID: s159_customer_draft_status
Revises: s158_finance_race_guards
Create Date: 2026-12-29
"""
from alembic import op
import sqlalchemy as sa

revision = 's159_customer_draft_status'
down_revision = 's158_finance_race_guards'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Customers that already exist keep the status they have, even when some tabs are empty.
    op.add_column("customers", sa.Column("is_draft", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_check_constraint("ck_customers_draft_not_active", "customers", "NOT (is_draft AND active)")


def downgrade() -> None:
    op.drop_constraint("ck_customers_draft_not_active", "customers", type_="check")
    op.drop_column("customers", "is_draft")
