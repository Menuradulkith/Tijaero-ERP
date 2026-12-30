"""Customer addresses by type with their own contacts, customer agent = ERP user, agent commissions removed

Nothing is thrown away: every value that has no home in the new layout is kept in customer_agent_archive
(old address columns, agent flags and links, removed permissions), and the three agent commission tables
are renamed to archive_*. Journals already posted for commission payments are not touched.

Revision ID: s162_customer_addresses
Revises: s161_customer_approval
Create Date: 2026-12-29
"""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from alembic import op

revision = 's162_customer_addresses'
down_revision = 's161_customer_approval'
branch_labels = None
depends_on = None

ARCHIVE = 'customer_agent_archive'
PARTS = [('address_line1', 255), ('address_line2', 255), ('city', 120), ('state', 120), ('postal_code', 20)]
# kind -> the old one-box column
TEXT_COLUMN = {'billing': 'payment_address', 'shipping': 'delivery_address'}
OLD_CUSTOMER_COLUMNS = (
    [f'{kind}_{part}' for kind in TEXT_COLUMN for part, _ in PARTS]
    + [f'{kind}_country_id' for kind in TEXT_COLUMN]
    + list(TEXT_COLUMN.values()) + ['is_customer_agent', 'commission_rate']
)
COMMISSION_TABLES = [
    'customer_agent_commissions', 'customer_agent_commission_payments', 'customer_agent_commission_payment_items',
]
# table, constraint, column, target: dropped so that archived rows never block deleting a customer or an order
COMMISSION_FKS = [
    ('customer_agent_commissions', 'customer_agent_commissions_customer_agent_id_fkey', 'customer_agent_id', 'customers'),
    ('customer_agent_commissions', 'customer_agent_commissions_invoice_id_fkey', 'invoice_id', 'invoices'),
    ('customer_agent_commissions', 'customer_agent_commissions_represented_customer_id_fkey', 'represented_customer_id', 'customers'),
    ('customer_agent_commission_payments', 'customer_agent_commission_payments_customer_agent_id_fkey', 'customer_agent_id', 'customers'),
]
# Everything of the feature except commission_payment_approvals:approve, which HR sales commissions use (renamed below).
REMOVED_PERMISSIONS = """
    select id from auth_permission
    where resource in ('agent_commissions', 'commission_approvals', 'commission_payments')
       or (resource = 'commission_payment_approvals' and action <> 'approve')
"""


def _archive(table: str, where: str) -> None:
    op.execute(f"insert into {ARCHIVE} (table_name, row_id, row_data) select '{table}', t.id, to_jsonb(t) from {table} t where {where}")


def _clean(expr: str) -> str:
    """Trimmed, on one line, null when empty."""
    return f"nullif(btrim(regexp_replace({expr}, '\\s*,?\\s*[\\r\\n]+\\s*', ', ', 'g'), E' \\t,'), '')"


def upgrade() -> None:
    op.create_table(
        ARCHIVE,
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('table_name', sa.String(80), nullable=False),
        sa.Column('row_id', sa.Integer(), nullable=False),
        sa.Column('row_data', JSONB(), nullable=False),
        sa.Column('archived_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
    )
    op.create_index('ix_customer_agent_archive_table_row', ARCHIVE, ['table_name', 'row_id'])
    columns = ', '.join(f"'{c}', t.{c}" for c in OLD_CUSTOMER_COLUMNS)
    op.execute(f"insert into {ARCHIVE} (table_name, row_id, row_data) select 'customers', t.id, jsonb_build_object({columns}) from customers t")
    for table in ('invoices', 'sales_quotes'):
        op.execute(f"insert into {ARCHIVE} (table_name, row_id, row_data) select '{table}', id, jsonb_build_object('customer_agent_id', customer_agent_id) "
                   f"from {table} where customer_agent_id is not null")

    # ── Addresses ──
    op.create_table(
        'customer_addresses',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('customer_id', sa.Integer(), sa.ForeignKey('customers.id', ondelete='CASCADE'), nullable=False),
        sa.Column('address_type', sa.String(20), nullable=False),
        sa.Column('address_line1', sa.String(1000)),
        sa.Column('address_line2', sa.String(255)),
        sa.Column('city', sa.String(120)),
        sa.Column('state', sa.String(120)),
        sa.Column('postal_code', sa.String(20)),
        sa.Column('country_id', sa.Integer(), sa.ForeignKey('country.id')),
        sa.Column('created_by', sa.Integer()),
        sa.Column('updated_by', sa.Integer()),
        sa.Column('created_at', sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column('updated_at', sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint('customer_id', 'address_type', name='uq_customer_addresses_type'),
        sa.CheckConstraint("address_type IN ('billing', 'shipping', 'warehouse')", name='ck_customer_addresses_type'),
    )
    for kind, text_column in TEXT_COLUMN.items():
        parts = {part: _clean(f'c.{kind}_{part}') for part, _ in PARTS}
        structured = ' or '.join(f'{p} is not null' for p in parts.values())
        text = f'left({_clean(f"c.{text_column}")}, 1000)'
        # The one-box text is only used when nothing was entered in the separate boxes.
        line1 = f"case when {structured} then {parts['address_line1']} else {text} end"
        where = f'({structured}) or {text} is not null'
        if kind == 'shipping':
            # No shipping row when it says the same as billing: shipping falls back to the billing address.
            same_parts = ' and '.join(f"{p} is not distinct from {_clean(f'c.billing_{part}')}" for part, p in parts.items())
            where = (f"(({structured}) and not ({same_parts})) or (not ({structured}) and {text} is not null "
                     f"and lower({text}) is distinct from lower({_clean('c.payment_address')}))")
        op.execute(f"""
            insert into customer_addresses (customer_id, address_type, address_line1, address_line2, city, state, postal_code, country_id)
            select c.id, '{kind}', {line1}, {parts['address_line2']}, {parts['city']}, {parts['state']}, {parts['postal_code']},
                   c.{kind}_country_id
            from customers c where {where}
        """)

    # ── Contacts move under an address: billing, else shipping, else a billing address still to be filled in ──
    op.execute("""
        insert into customer_addresses (customer_id, address_type)
        select distinct p.customer_id, 'billing' from customer_contact_person p
        where not exists (select 1 from customer_addresses a where a.customer_id = p.customer_id)
    """)
    op.add_column('customer_contact_person', sa.Column('address_id', sa.Integer(), nullable=True))
    op.execute("""
        update customer_contact_person p set address_id =
            (select a.id from customer_addresses a where a.customer_id = p.customer_id order by a.address_type limit 1)
    """)
    op.alter_column('customer_contact_person', 'address_id', nullable=False)
    op.create_foreign_key('customer_contact_person_address_id_fkey', 'customer_contact_person', 'customer_addresses',
                          ['address_id'], ['id'], ondelete='CASCADE')
    op.drop_index('uq_customer_contact_one_primary', table_name='customer_contact_person')
    op.drop_index('ix_customer_contact_person_customer_id', table_name='customer_contact_person')
    op.drop_column('customer_contact_person', 'customer_id')
    op.create_index('ix_customer_contact_person_address_id', 'customer_contact_person', ['address_id'])
    op.create_index('uq_customer_contact_one_primary', 'customer_contact_person', ['address_id'], unique=True,
                    postgresql_where=sa.text('is_primary'))

    # ── The agent is an ERP user ──
    op.add_column('customers', sa.Column('agent_user_id', sa.Integer(), nullable=True))
    op.create_foreign_key('fk_customers_agent_user', 'customers', 'accounts_user', ['agent_user_id'], ['id'], ondelete='SET NULL')
    op.create_index('ix_customers_agent_user_id', 'customers', ['agent_user_id'])
    for column in OLD_CUSTOMER_COLUMNS:
        op.drop_column('customers', column)
    for table in ('invoices', 'sales_quotes'):
        op.drop_column(table, 'customer_agent_id')

    # ── Agent commissions ──
    for table, constraint, _, _ in COMMISSION_FKS:
        op.drop_constraint(constraint, table, type_='foreignkey')
    for table in COMMISSION_TABLES:
        op.rename_table(table, f'archive_{table}')
    op.execute("update approvals set status = 'cancelled' where status = 'pending' "
               "and (approval_for like 'commission_payment:%' or approval_for like 'commission_approval:%')")
    for table in ('auth_group_permissions', 'accounts_user_user_permissions'):
        _archive(table, f't.permission_id in ({REMOVED_PERMISSIONS})')
        op.execute(f'delete from {table} where permission_id in ({REMOVED_PERMISSIONS})')
    _archive('auth_permission', f't.id in ({REMOVED_PERMISSIONS})')
    op.execute(f'delete from auth_permission where id in ({REMOVED_PERMISSIONS})')
    # Approving HR sales commissions shared this permission: the same groups and users keep it under an HR name.
    op.execute("""
        update auth_permission set resource = 'hr_sales_commissions', name = 'approve_hr_sales_commissions',
               description = 'Approve/reject HR sales commissions'
        where resource = 'commission_payment_approvals' and action = 'approve'
    """)


def downgrade() -> None:
    op.execute("""
        update auth_permission set resource = 'commission_payment_approvals', name = 'approve_commission_payment_approvals',
               description = 'Approve/reject commission payments'
        where resource = 'hr_sales_commissions' and action = 'approve'
    """)
    for table in ('auth_permission', 'auth_group_permissions', 'accounts_user_user_permissions'):
        # A group or user deleted since then does not get its grant back.
        owner = {'auth_group_permissions': "exists (select 1 from auth_group g where g.id = (a.row_data->>'group_id')::int)",
                 'accounts_user_user_permissions': "exists (select 1 from accounts_user u where u.id = (a.row_data->>'user_id')::int)"}
        op.execute(f"insert into {table} select r.* from {ARCHIVE} a, jsonb_populate_record(null::{table}, a.row_data) r "
                   f"where a.table_name = '{table}' and {owner.get(table, 'true')} on conflict do nothing")

    for table in COMMISSION_TABLES:
        op.rename_table(f'archive_{table}', table)
    for table, constraint, column, target in COMMISSION_FKS:
        # Not valid: a customer or order deleted meanwhile leaves its commission row behind.
        op.execute(f'alter table {table} add constraint {constraint} foreign key ({column}) references {target} (id) not valid')

    for table in ('invoices', 'sales_quotes'):
        op.add_column(table, sa.Column('customer_agent_id', sa.Integer(), nullable=True))
        op.execute(f"update {table} t set customer_agent_id = (a.row_data->>'customer_agent_id')::int from {ARCHIVE} a "
                   f"where a.table_name = '{table}' and a.row_id = t.id "
                   f"and exists (select 1 from customers c where c.id = (a.row_data->>'customer_agent_id')::int)")
        op.create_foreign_key(f'{table}_customer_agent_id_fkey', table, 'customers', ['customer_agent_id'], ['id'])

    for kind, text_column in TEXT_COLUMN.items():
        op.add_column('customers', sa.Column(text_column, sa.Text()))
        for part, size in PARTS:
            op.add_column('customers', sa.Column(f'{kind}_{part}', sa.String(size)))
        op.add_column('customers', sa.Column(f'{kind}_country_id', sa.Integer()))
        op.create_foreign_key(f'fk_customers_{kind}_country_id', 'customers', 'country', [f'{kind}_country_id'], ['id'])
    op.add_column('customers', sa.Column('is_customer_agent', sa.Boolean(), nullable=False, server_default='false'))
    op.alter_column('customers', 'is_customer_agent', server_default=None)
    op.add_column('customers', sa.Column('commission_rate', sa.Numeric(5, 2)))
    op.execute(f"update customers t set is_customer_agent = coalesce((a.row_data->>'is_customer_agent')::boolean, false), "
               f"commission_rate = (a.row_data->>'commission_rate')::numeric from {ARCHIVE} a where a.table_name = 'customers' and a.row_id = t.id")
    for kind, text_column in TEXT_COLUMN.items():
        columns = [f'{kind}_{part}' for part, _ in PARTS]
        sets = ', '.join(f'{kind}_{part} = left(a.{part}, {size})' for part, size in PARTS)
        op.execute(f"""
            update customers t set {sets}, {kind}_country_id = a.country_id,
                {text_column} = nullif(concat_ws(', ', a.address_line1, a.address_line2, a.city, a.state, a.postal_code), '')
            from customer_addresses a where a.customer_id = t.id and a.address_type = '{kind}'
        """)
        # Not edited since the upgrade: put back exactly what was there.
        sets = ', '.join(f"{c} = a.row_data->>'{c}'" for c in columns + [text_column])
        op.execute(f"""
            update customers t set {sets}, {kind}_country_id = (a.row_data->>'{kind}_country_id')::int
            from {ARCHIVE} a where a.table_name = 'customers' and a.row_id = t.id
              and not exists (select 1 from customer_addresses n where n.customer_id = t.id and n.updated_at > a.archived_at)
        """)

    # A customer has one primary contact again: billing's first.
    op.add_column('customer_contact_person', sa.Column('customer_id', sa.Integer(), nullable=True))
    op.execute('update customer_contact_person p set customer_id = a.customer_id from customer_addresses a where a.id = p.address_id')
    op.alter_column('customer_contact_person', 'customer_id', nullable=False)
    op.create_foreign_key('customer_contact_person_customer_id_fkey', 'customer_contact_person', 'customers',
                          ['customer_id'], ['id'], ondelete='CASCADE')
    op.drop_index('uq_customer_contact_one_primary', table_name='customer_contact_person')
    op.execute("""
        update customer_contact_person p set is_primary = false where is_primary and p.id <> (
            select q.id from customer_contact_person q join customer_addresses a on a.id = q.address_id
            where q.customer_id = p.customer_id and q.is_primary order by a.address_type, q.id limit 1)
    """)
    op.drop_index('ix_customer_contact_person_address_id', table_name='customer_contact_person')
    op.drop_column('customer_contact_person', 'address_id')
    op.create_index('ix_customer_contact_person_customer_id', 'customer_contact_person', ['customer_id'])
    op.create_index('uq_customer_contact_one_primary', 'customer_contact_person', ['customer_id'], unique=True,
                    postgresql_where=sa.text('is_primary'))
    op.drop_table('customer_addresses')
    op.drop_index('ix_customers_agent_user_id', table_name='customers')
    op.drop_column('customers', 'agent_user_id')
    op.drop_table(ARCHIVE)
