"""One approval rule: documents are saved as drafts and submitted for approval; quotations need no approval

* Quotations: the ones waiting for approval, or approved but not sent yet, become drafts again (they can be
  edited until they are sent). Their open approval requests are closed.
* Customers: active_when_approved, so an inactive customer that was edited does not become active by approval.
* Documents already waiting for approval keep waiting; only new ones start as drafts.

Revision ID: s165_submit_for_approval
Revises: s164_quotation_terms
Create Date: 2026-12-29
"""
import sqlalchemy as sa
from alembic import op

revision = 's165_submit_for_approval'
down_revision = 's164_quotation_terms'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('customers', sa.Column('active_when_approved', sa.Boolean(), nullable=False, server_default=sa.true()))
    op.execute("""
        UPDATE sales_quotes q SET status = 'draft', approval = false
        WHERE q.submitted_date IS NULL
          AND (q.status = 'pending_approval'
               OR (q.status = 'approved' AND q.linked_po_id IS NULL
                   AND NOT EXISTS (SELECT 1 FROM sales_quote_items i WHERE i.quote_id = q.id AND COALESCE(i.item_status, 'pending') <> 'pending')))
    """)
    op.execute("UPDATE sales_quotes SET status = 'sent' WHERE status = 'approved' AND submitted_date IS NOT NULL")
    op.execute("""
        UPDATE approvals SET status = 'cancelled', remark = 'Quotations no longer need an approval'
        WHERE status = 'pending' AND approval_for LIKE 'sales_quote:%'
    """)


def downgrade() -> None:
    # Drafts have no approval request in the old flow: they are saved and submitted again from the page.
    op.execute("UPDATE sales_quotes SET status = 'approved' WHERE status = 'sent'")
    op.drop_column('customers', 'active_when_approved')
