"""Manufacturing BOMs made from an approved product BOM Structure: mfg_boms.structure_id

Revision ID: s156_mfg_bom_structure_link
Revises: s155_bom_structure_approval
Create Date: 2026-12-28
"""
import sqlalchemy as sa
from alembic import op

revision = 's156_mfg_bom_structure_link'
down_revision = 's155_bom_structure_approval'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('mfg_boms', sa.Column(
        'structure_id', sa.Integer(),
        sa.ForeignKey('product_bom_structures.id', name='fk_mfg_boms_structure', ondelete='SET NULL'), nullable=True,
    ))
    op.create_index('ix_mfg_boms_structure_id', 'mfg_boms', ['structure_id'])


def downgrade() -> None:
    op.drop_index('ix_mfg_boms_structure_id', table_name='mfg_boms')
    op.drop_column('mfg_boms', 'structure_id')
