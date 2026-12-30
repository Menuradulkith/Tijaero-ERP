"""One site: every record moves to the branch code MAIN, branches are no longer used

The old code of each row is kept in branch_merge_archive (rows and links that had to go are kept
there whole, as JSON), so nothing is lost and downgrade() puts it all back.

Revision ID: s160_single_site
Revises: s159_customer_draft_status
Create Date: 2026-12-29
"""
from alembic import op
import sqlalchemy as sa

revision = 's160_single_site'
down_revision = 's159_customer_draft_status'
branch_labels = None
depends_on = None

MAIN = "MAIN"
# handled on their own below
SPECIAL = {"branches", "branch_merge_archive", "cost_centers", "document_templates", "mfg_reorder_rules",
           "monthly_branch_sales_summary", "sales_officer_monthly_commissions"}
PERMISSIONS = "resource IN ('branches', 'reporting_branch_summary')"


def _tables(conn) -> list[str]:
    rows = conn.execute(sa.text(
        "SELECT c.table_name FROM information_schema.columns c JOIN information_schema.tables t "
        "ON t.table_schema = c.table_schema AND t.table_name = c.table_name AND t.table_type = 'BASE TABLE' "
        "WHERE c.table_schema = 'public' AND c.column_name = 'branch_code' ORDER BY 1"
    ))
    return [r[0] for r in rows if r[0] not in SPECIAL]


def _move(table: str, where: str = "", column: str = "branch_code", to: str = f"'{MAIN}'") -> None:
    cond = f"{column} IS NOT NULL AND {column} <> '{MAIN}'{where}"
    op.execute(f"INSERT INTO branch_merge_archive (table_name, row_id, old_code) SELECT '{table}', id, {column} FROM {table} WHERE {cond}")
    op.execute(f"UPDATE {table} SET {column} = {to} WHERE {cond}")


def _keep(table: str, where: str) -> None:
    op.execute(f"INSERT INTO branch_merge_archive (table_name, row_id, row_data) SELECT '{table}', t.id, to_jsonb(t) FROM {table} t WHERE {where}")


def upgrade() -> None:
    conn = op.get_bind()
    op.create_table(
        "branch_merge_archive",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("table_name", sa.String(100), nullable=False),
        sa.Column("row_id", sa.BigInteger(), nullable=False),
        sa.Column("old_code", sa.String(255), nullable=True),
        sa.Column("row_data", sa.dialects.postgresql.JSONB(), nullable=True),
    )
    op.create_index("ix_branch_merge_archive_table_row", "branch_merge_archive", ["table_name", "row_id"])

    # the one site
    op.execute(f"""
        INSERT INTO branches (branch_code, branch_name, active, created_at, updated_at)
        SELECT '{MAIN}', CASE WHEN EXISTS (SELECT 1 FROM branches WHERE lower(btrim(branch_name)) = 'main') THEN 'Main site (all records)' ELSE 'Main' END,
               true, now(), now()
        WHERE NOT EXISTS (SELECT 1 FROM branches WHERE branch_code = '{MAIN}')""")
    _keep("branches", "true")
    op.execute(f"UPDATE branches SET active = (branch_code = '{MAIN}')")

    # everyone works in it
    _keep("accounts_user_branches", "true")
    op.execute("INSERT INTO branch_merge_archive (table_name, row_id, old_code) SELECT 'accounts_user', id, primary_branch_id::text FROM accounts_user")
    op.execute("DELETE FROM accounts_user_branches")
    op.execute(f"INSERT INTO accounts_user_branches (user_id, branches_id) SELECT u.id, b.id FROM accounts_user u, branches b WHERE b.branch_code = '{MAIN}'")
    op.execute(f"UPDATE accounts_user SET primary_branch_id = (SELECT id FROM branches WHERE branch_code = '{MAIN}')")
    _move("user_preferences", column="default_branch", to="NULL")

    # several petty cash funds may be open at the same time
    op.execute("DROP INDEX IF EXISTS uq_petty_cash_open_branch")
    for table in _tables(conn):
        _move(table)

    # a cost center or print template that belonged to one branch is now a normal one
    _keep("cost_centers", "branch_code IS NOT NULL OR is_branch_default")
    op.execute("UPDATE cost_centers SET branch_code = NULL, is_branch_default = false WHERE branch_code IS NOT NULL OR is_branch_default")
    _keep("document_templates", "branch_code IS NOT NULL")
    op.execute("UPDATE document_templates SET is_default = false, branch_code = NULL WHERE branch_code IS NOT NULL")

    # reorder rules: one per item; the branch minimums and maximums add up
    _keep("mfg_reorder_rules", f"branch_code <> '{MAIN}'")
    for key in ("material_id", "product_id"):
        op.execute(f"""
            UPDATE mfg_reorder_rules r SET min_quantity = s.min_quantity, max_quantity = s.max_quantity
            FROM (SELECT min(id) AS id, sum(min_quantity) AS min_quantity, sum(max_quantity) AS max_quantity FROM mfg_reorder_rules
                  WHERE {key} IS NOT NULL GROUP BY {key} HAVING count(*) > 1) s
            WHERE r.id = s.id""")
        op.execute(f"DELETE FROM mfg_reorder_rules r USING mfg_reorder_rules k WHERE r.{key} = k.{key} AND r.id > k.id")
    op.execute(f"UPDATE mfg_reorder_rules SET branch_code = '{MAIN}'")

    # monthly commission summaries: a month several branches share stays as it was calculated
    alone = (" AND NOT EXISTS (SELECT 1 FROM monthly_branch_sales_summary o WHERE o.id <> monthly_branch_sales_summary.id "
             "AND o.fiscal_year = monthly_branch_sales_summary.fiscal_year AND o.fiscal_month = monthly_branch_sales_summary.fiscal_month)")
    _move("monthly_branch_sales_summary", alone)
    _move("sales_officer_monthly_commissions")

    op.execute("""UPDATE auth_group SET name = 'Manager' WHERE name = 'Branch Manager'
                  AND NOT EXISTS (SELECT 1 FROM auth_group WHERE name = 'Manager')""")

    # the permissions of the removed pages
    for table in ("auth_group_permissions", "accounts_user_user_permissions"):
        where = f"permission_id IN (SELECT id FROM auth_permission WHERE {PERMISSIONS})"
        _keep(table, where)
        op.execute(f"DELETE FROM {table} WHERE {where}")
    _keep("auth_permission", PERMISSIONS)
    op.execute(f"DELETE FROM auth_permission WHERE {PERMISSIONS}")


def downgrade() -> None:
    conn = op.get_bind()
    for table in _tables(conn) + ["monthly_branch_sales_summary", "sales_officer_monthly_commissions"]:
        op.execute(f"UPDATE {table} t SET branch_code = a.old_code FROM branch_merge_archive a WHERE a.table_name = '{table}' AND a.row_id = t.id")
    op.execute("UPDATE user_preferences t SET default_branch = a.old_code FROM branch_merge_archive a WHERE a.table_name = 'user_preferences' AND a.row_id = t.id")
    op.execute("UPDATE accounts_user t SET primary_branch_id = a.old_code::int FROM branch_merge_archive a WHERE a.table_name = 'accounts_user' AND a.row_id = t.id")
    op.execute("UPDATE branches t SET active = (a.row_data->>'active')::boolean FROM branch_merge_archive a WHERE a.table_name = 'branches' AND a.row_id = t.id")
    op.execute("""UPDATE cost_centers t SET branch_code = a.row_data->>'branch_code', is_branch_default = (a.row_data->>'is_branch_default')::boolean
                  FROM branch_merge_archive a WHERE a.table_name = 'cost_centers' AND a.row_id = t.id""")
    op.execute("""UPDATE document_templates t SET branch_code = a.row_data->>'branch_code', is_default = (a.row_data->>'is_default')::boolean
                  FROM branch_merge_archive a WHERE a.table_name = 'document_templates' AND a.row_id = t.id""")
    op.execute("DELETE FROM mfg_reorder_rules WHERE id IN (SELECT row_id FROM branch_merge_archive WHERE table_name = 'mfg_reorder_rules')")
    op.execute("""DELETE FROM accounts_user_branches WHERE user_id IN
                  (SELECT row_id FROM branch_merge_archive WHERE table_name = 'accounts_user')""")
    for table in ("mfg_reorder_rules", "accounts_user_branches", "auth_permission", "auth_group_permissions", "accounts_user_user_permissions"):
        op.execute(f"""INSERT INTO {table} SELECT r.* FROM branch_merge_archive a, jsonb_populate_record(NULL::{table}, a.row_data) r
                       WHERE a.table_name = '{table}' ON CONFLICT DO NOTHING""")
    op.execute("""UPDATE auth_group SET name = 'Branch Manager' WHERE name = 'Manager'
                  AND NOT EXISTS (SELECT 1 FROM auth_group WHERE name = 'Branch Manager')""")
    op.execute("CREATE UNIQUE INDEX uq_petty_cash_open_branch ON petty_cash (branch_code) WHERE status = 'active'")
    op.drop_table("branch_merge_archive")
