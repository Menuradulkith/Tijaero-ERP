"""BOM Structure approval: 'pending' status, who submitted it, its approval row + RBAC bom_approvals

Revision ID: s155_bom_structure_approval
Revises: s154_work_center_defaults
Create Date: 2026-12-28
"""
import sqlalchemy as sa
from alembic import op

revision = 's155_bom_structure_approval'
down_revision = 's154_work_center_defaults'
branch_labels = None
depends_on = None

T = 'product_bom_structures'
CK = 'ck_product_bom_structures_status'
_ACTIONS = [
    ('view', 'View BOM approvals'),
    ('approve', 'Approve/reject BOM structures'),
]


def upgrade() -> None:
    op.add_column(T, sa.Column('submitted_by', sa.Integer(), nullable=True))
    op.add_column(T, sa.Column('submitted_at', sa.DateTime(), nullable=True))
    op.add_column(T, sa.Column(
        'approval_id', sa.Integer(),
        sa.ForeignKey('approvals.id', name='fk_product_bom_structures_approval', ondelete='SET NULL'), nullable=True,
    ))
    op.create_index('ix_product_bom_structures_approval_id', T, ['approval_id'])
    op.drop_constraint(CK, T, type_='check')
    op.create_check_constraint(CK, T, "status IN ('draft', 'pending', 'confirmed', 'rejected')")

    conn = op.get_bind()
    for action, description in _ACTIONS:
        conn.execute(sa.text(
            "insert into auth_permission (name, resource, action, description, created_at, updated_at) "
            "select cast(:name as varchar), 'bom_approvals', cast(:action as varchar), cast(:description as varchar), now(), now() "
            "where not exists (select 1 from auth_permission where resource = 'bom_approvals' and action = cast(:action as varchar))"
        ), {"name": f"{action}_bom_approvals", "action": action, "description": description})
    conn.execute(sa.text("""
        insert into auth_group_permissions (group_id, permission_id)
        select g.id, p.id from auth_group g join auth_permission p on p.resource = 'bom_approvals'
        where g.name in ('Admin', 'Inventory Manager', 'Production Manager')
          and not exists (select 1 from auth_group_permissions x where x.group_id = g.id and x.permission_id = p.id)
    """))


def downgrade() -> None:
    conn = op.get_bind()
    perm_ids = "select id from auth_permission where resource = 'bom_approvals'"
    conn.execute(sa.text(f"delete from auth_group_permissions where permission_id in ({perm_ids})"))
    conn.execute(sa.text(f"delete from accounts_user_user_permissions where permission_id in ({perm_ids})"))
    conn.execute(sa.text("delete from auth_permission where resource = 'bom_approvals'"))
    conn.execute(sa.text(
        "update approvals set status = 'cancelled' where status = 'pending' and approval_for like 'bom_structure:%'"))
    conn.execute(sa.text(f"update {T} set status = 'draft' where status = 'pending'"))
    op.drop_constraint(CK, T, type_='check')
    op.create_check_constraint(CK, T, "status IN ('draft', 'confirmed', 'rejected')")
    op.drop_index('ix_product_bom_structures_approval_id', table_name=T)
    op.drop_column(T, 'approval_id')
    op.drop_column(T, 'submitted_at')
    op.drop_column(T, 'submitted_by')
