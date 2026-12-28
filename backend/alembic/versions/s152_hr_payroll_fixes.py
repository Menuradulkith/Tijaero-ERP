"""HR payroll fixes: attendance cut-off per payroll batch, absence / overtime settings

Revision ID: s152_hr_payroll_fixes
Revises: s151_customer_title_swift
Create Date: 2026-12-05
"""
import sqlalchemy as sa
from alembic import op

revision = 's152_hr_payroll_fixes'
down_revision = 's151_customer_title_swift'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The attendance days a batch paid (overtime, late cuts, absence). Days after attendance_to stay
    # open and are picked up by the next month's run. NULL on old batches = the whole month.
    op.add_column("payroll_batches", sa.Column("attendance_from", sa.Date(), nullable=True))
    op.add_column("payroll_batches", sa.Column("attendance_to", sa.Date(), nullable=True))
    # Working days with no attendance and no leave are cut as no-pay (off by default: only for
    # companies that record attendance for everyone)
    op.add_column("hr_payroll_settings", sa.Column("deduct_absence", sa.Boolean(), nullable=False, server_default=sa.false()))
    # Overtime shorter than this on a working day is not paid (0 = every minute counts)
    op.add_column("hr_payroll_settings", sa.Column("ot_min_minutes", sa.Integer(), nullable=False, server_default="0"))
    op.execute("UPDATE hr_leave_types SET description = '84 working days for a live birth' "
               "WHERE code = 'maternity' AND description = '84 working days for the first two live births'")


def downgrade() -> None:
    op.drop_column("hr_payroll_settings", "ot_min_minutes")
    op.drop_column("hr_payroll_settings", "deduct_absence")
    op.drop_column("payroll_batches", "attendance_to")
    op.drop_column("payroll_batches", "attendance_from")
