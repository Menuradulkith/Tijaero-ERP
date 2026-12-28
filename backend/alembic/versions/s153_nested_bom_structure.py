"""Nested product BOM structure: each step becomes a BOM under the one it is made for.

Existing flat steps (Cutting, Sewing, Packing) become a chain: the last step is the root BOM and each
earlier step sits under the step that follows it, so the working order stays the same.

Revision ID: s153_nested_bom_structure
Revises: s152_hr_payroll_fixes
Create Date: 2026-12-28
"""
import sqlalchemy as sa
from alembic import op

revision = 's153_nested_bom_structure'
down_revision = 's152_hr_payroll_fixes'
branch_labels = None
depends_on = None

T = 'product_bom_steps'
# Parents are stored before their children, so a chain is the old order reversed (both directions).
REVERSE = f"""
    UPDATE {T} s SET sort_order = r.pos FROM (
        SELECT id, row_number() OVER (PARTITION BY structure_id ORDER BY sort_order DESC, id DESC) - 1 AS pos FROM {T}
    ) r WHERE r.id = s.id
"""


def upgrade() -> None:
    op.add_column(T, sa.Column('parent_id', sa.Integer(), nullable=True))
    op.add_column(T, sa.Column('quantity', sa.Numeric(18, 4), nullable=False, server_default='1'))
    op.create_foreign_key('fk_product_bom_steps_parent', T, T, ['parent_id'], ['id'], ondelete='CASCADE')
    op.create_index('ix_product_bom_steps_parent_id', T, ['parent_id'])
    op.create_check_constraint('ck_product_bom_steps_quantity', T, 'quantity > 0')
    op.execute(REVERSE)
    op.execute(f"""
        UPDATE {T} s SET parent_id = r.parent FROM (
            SELECT id, lag(id) OVER (PARTITION BY structure_id ORDER BY sort_order) AS parent FROM {T}
        ) r WHERE r.id = s.id
    """)


def downgrade() -> None:
    op.execute(REVERSE)
    op.drop_constraint('ck_product_bom_steps_quantity', T, type_='check')
    op.drop_index('ix_product_bom_steps_parent_id', table_name=T)
    op.drop_constraint('fk_product_bom_steps_parent', T, type_='foreignkey')
    op.drop_column(T, 'quantity')
    op.drop_column(T, 'parent_id')
