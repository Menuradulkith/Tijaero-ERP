"""Finance race guards: the database refuses what two requests at the same moment could otherwise both save

Revision ID: s158_finance_race_guards
Revises: s157_hr_race_guards
Create Date: 2026-12-29
"""
from alembic import op

revision = 's158_finance_race_guards'
down_revision = 's157_hr_race_guards'
branch_labels = None
depends_on = None

INDEXES = (
    # one open petty cash fund per branch
    ("uq_petty_cash_open_branch", "petty_cash", "(branch_code)", "WHERE status = 'active'"),
    # one live commission per invoice and agent
    ("uq_agent_commissions_invoice_agent", "customer_agent_commissions", "(invoice_id, customer_agent_id)", "WHERE status <> 'cancelled'"),
)


def upgrade() -> None:
    # Money already returned by the supplier is not available to apply to goods (it was given back on the
    # first application after a return).
    op.execute("""UPDATE supplier_advance_payment
                  SET remaining_amount = GREATEST(original_amount - applied_amount - COALESCE(returned_amount, 0), 0),
                      is_fully_applied = original_amount - applied_amount - COALESCE(returned_amount, 0) <= 0
                  WHERE COALESCE(returned_amount, 0) > 0
                    AND remaining_amount <> GREATEST(original_amount - applied_amount - COALESCE(returned_amount, 0), 0)""")
    # Existing duplicates are money records: they stop the migration and have to be looked at by a person.
    for name, table, columns, where in INDEXES:
        op.execute(f"CREATE UNIQUE INDEX {name} ON {table} {columns} {where}")


def downgrade() -> None:
    for name, *_ in reversed(INDEXES):
        op.execute(f"DROP INDEX {name}")
