"""HR race guards: the database refuses what two requests at the same moment could otherwise both save

Revision ID: s157_hr_race_guards
Revises: s156_mfg_bom_structure_link
Create Date: 2026-12-29
"""
from alembic import op

revision = 's157_hr_race_guards'
down_revision = 's156_mfg_bom_structure_link'
branch_labels = None
depends_on = None

INDEXES = (
    # one attendance row per employee and day
    ("uq_attendance_employee_date", "attendance", "(employee_id, date)", ""),
    # one live payroll batch per month, one live payroll record per employee and month
    ("uq_payroll_batches_period", "payroll_batches", "(payroll_year, payroll_month)", "WHERE status <> 'cancelled'"),
    ("uq_employee_payroll_period", "employee_payroll", "(employee_id, payroll_year, payroll_month)",
     "WHERE COALESCE(status, 'draft') <> 'cancelled'"),
    # an asset is with one person at a time
    ("uq_employees_assets_active", "employees_assets", "(asset_id)", "WHERE NOT revoke_assignment"),
    # a payroll record recovers one instalment of a loan
    ("uq_hr_loan_recoveries_payroll", "hr_loan_recoveries", "(loan_id, payroll_id)", "WHERE payroll_id IS NOT NULL"),
    ("uq_hr_emergency_contacts_primary", "hr_emergency_contacts", "(employee_pk)", "WHERE is_primary"),
)


def upgrade() -> None:
    # Two primary contacts: the first one stays primary. The other tables hold money or time records, so a
    # duplicate there stops the migration and has to be looked at by a person.
    op.execute("""UPDATE hr_emergency_contacts c SET is_primary = false
                  WHERE is_primary AND EXISTS (SELECT 1 FROM hr_emergency_contacts o
                                               WHERE o.employee_pk = c.employee_pk AND o.is_primary AND o.id < c.id)""")
    for name, table, columns, where in INDEXES:
        op.execute(f"CREATE UNIQUE INDEX {name} ON {table} {columns} {where}")


def downgrade() -> None:
    for name, *_ in reversed(INDEXES):
        op.execute(f"DROP INDEX {name}")
