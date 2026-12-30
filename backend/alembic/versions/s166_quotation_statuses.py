"""Quotation statuses: created -> sent -> confirmed / rejected, and expired

* draft becomes created, a sent quotation the customer accepted becomes confirmed.
* cancelled and revised are no longer used: those quotations become rejected, with the old remark (or what
  happened) as the reason.
Downgrade gives created / confirmed back as draft / sent; rejected stays rejected.

Revision ID: s166_quotation_statuses
Revises: s165_submit_for_approval
Create Date: 2026-12-30
"""
from alembic import op

revision = 's166_quotation_statuses'
down_revision = 's165_submit_for_approval'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("UPDATE sales_quotes SET status = 'created' WHERE status = 'draft'")
    op.execute("UPDATE sales_quotes SET status = 'confirmed' WHERE status = 'sent' AND confirmed_date IS NOT NULL")
    op.execute("""
        UPDATE sales_quotes SET
            rejection_reason = COALESCE(NULLIF(btrim(rejection_reason), ''), NULLIF(btrim(remarks), ''),
                                        CASE status WHEN 'revised' THEN 'Replaced by a revision' ELSE 'Cancelled' END),
            rejection_date = COALESCE(rejection_date, updated_at),
            status = 'rejected'
        WHERE status IN ('cancelled', 'revised')
    """)


def downgrade() -> None:
    op.execute("UPDATE sales_quotes SET status = 'draft' WHERE status = 'created'")
    op.execute("UPDATE sales_quotes SET status = 'sent' WHERE status = 'confirmed'")
