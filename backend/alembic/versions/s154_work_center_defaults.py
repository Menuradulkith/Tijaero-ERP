"""Work center defaults (setup, move / wait, workers, outside price) that fill a BOM operation

Revision ID: s154_work_center_defaults
Revises: s153_nested_bom_structure
Create Date: 2026-12-28
"""
import sqlalchemy as sa
from alembic import op

revision = 's154_work_center_defaults'
down_revision = 's153_nested_bom_structure'
branch_labels = None
depends_on = None

T = 'mfg_work_centers'


def upgrade() -> None:
    op.add_column(T, sa.Column('default_setup_minutes', sa.Numeric(10, 2), nullable=True))
    op.add_column(T, sa.Column('default_move_minutes', sa.Numeric(10, 2), nullable=True))
    op.add_column(T, sa.Column('default_workers', sa.Integer(), nullable=True))
    op.add_column(T, sa.Column('default_outside_unit_cost', sa.Numeric(14, 2), nullable=True))


def downgrade() -> None:
    for col in ('default_outside_unit_cost', 'default_workers', 'default_move_minutes', 'default_setup_minutes'):
        op.drop_column(T, col)
