"""Customer approval: a complete draft is submitted, and becomes active only when approved + RBAC customer_approvals

Revision ID: s161_customer_approval
Revises: s160_single_site
Create Date: 2026-12-29
"""
import sqlalchemy as sa
from alembic import op

revision = 's161_customer_approval'
down_revision = 's160_single_site'
branch_labels = None
depends_on = None

T = 'customers'
CK = 'ck_customers_pending_is_draft'
_ACTIONS = [
    ('view', 'View customer approvals'),
    ('approve', 'Approve/reject customers'),
]


def upgrade() -> None:
    op.add_column(T, sa.Column('submitted_by', sa.Integer(), nullable=True))
    op.add_column(T, sa.Column('submitted_at', sa.DateTime(), nullable=True))
    op.add_column(T, sa.Column('rejection_reason', sa.Text(), nullable=True))
    # Set only while the customer is waiting for that approval.
    op.add_column(T, sa.Column(
        'approval_id', sa.Integer(),
        sa.ForeignKey('approvals.id', name='fk_customers_approval', ondelete='SET NULL'), nullable=True,
    ))
    op.create_index('ix_customers_approval_id', T, ['approval_id'])
    op.create_check_constraint(CK, T, 'approval_id IS NULL OR is_draft')

    conn = op.get_bind()
    for action, description in _ACTIONS:
        conn.execute(sa.text(
            "insert into auth_permission (name, resource, action, description, created_at, updated_at) "
            "select cast(:name as varchar), 'customer_approvals', cast(:action as varchar), cast(:description as varchar), now(), now() "
            "where not exists (select 1 from auth_permission where resource = 'customer_approvals' and action = cast(:action as varchar))"
        ), {"name": f"{action}_customer_approvals", "action": action, "description": description})
    conn.execute(sa.text("""
        insert into auth_group_permissions (group_id, permission_id)
        select g.id, p.id from auth_group g join auth_permission p on p.resource = 'customer_approvals'
        where g.name in ('Admin', 'Sales Manager', 'Manager')
          and not exists (select 1 from auth_group_permissions x where x.group_id = g.id and x.permission_id = p.id)
    """))


def downgrade() -> None:
    conn = op.get_bind()
    perm_ids = "select id from auth_permission where resource = 'customer_approvals'"
    conn.execute(sa.text(f"delete from auth_group_permissions where permission_id in ({perm_ids})"))
    conn.execute(sa.text(f"delete from accounts_user_user_permissions where permission_id in ({perm_ids})"))
    conn.execute(sa.text("delete from auth_permission where resource = 'customer_approvals'"))
    conn.execute(sa.text("update approvals set status = 'cancelled' where status = 'pending' and approval_for like 'customer:%'"))
    op.drop_constraint(CK, T, type_='check')
    op.drop_index('ix_customers_approval_id', table_name=T)
    for column in ('approval_id', 'rejection_reason', 'submitted_at', 'submitted_by'):
        op.drop_column(T, column)
