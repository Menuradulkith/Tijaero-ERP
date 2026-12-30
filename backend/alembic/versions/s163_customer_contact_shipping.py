"""Customers: more contact numbers, general contact person, primary address, one contact per address, shipping info

Contact persons: the customer's primary one becomes the general contact, the next ones stay on (or move to) addresses
that have no contact. Every contact row is copied to customer_agent_archive first, with what became of it in
"outcome": general, address or left_over (not shown anywhere any more).
Downgrade keeps the first extra number only and drops shipping agents: the old layout has no place for them.

Revision ID: s163_customer_contact_ship
Revises: s162_customer_addresses
Create Date: 2026-12-29
"""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY
from alembic import op

revision = 's163_customer_contact_ship'
down_revision = 's162_customer_addresses'
branch_labels = None
depends_on = None

ARCHIVE = 'customer_agent_archive'
CONTACT = 'customer_contact_person'
# general contact column on customers -> the same thing on a contact person
GENERAL = {'contact_person_title': ('title', 30), 'contact_person_name': ('full_name', 255),
           'contact_person_designation': ('designation', 255), 'contact_person_phone': ('phone', 20), 'contact_person_email': ('email', 75)}


def _place_contacts(rows, address_ids):
    """rows: (id, customer_id, address_id) best first; returns id -> 'general' | address id | None (left over)."""
    place, waiting, used = {}, [], set()
    has_general = set()
    for cid, customer, address in rows:
        if customer not in has_general:
            has_general.add(customer)
            place[cid] = 'general'
        elif address not in used:
            used.add(address)
            place[cid] = address
        else:
            waiting.append((cid, customer))
    for cid, customer in waiting:
        free = next((a for a in address_ids.get(customer, []) if a not in used), None)
        used.add(free)
        place[cid] = free
    return place


def upgrade() -> None:
    conn = op.get_bind()
    # ── Contact numbers ──
    op.add_column('customers', sa.Column('extra_contact_numbers', ARRAY(sa.String(20)), nullable=False, server_default='{}'))
    op.execute("""
        update customers set extra_contact_numbers = array[btrim(home_contact_number)]
        where btrim(coalesce(home_contact_number, '')) <> '' and btrim(home_contact_number) is distinct from btrim(mobile_contact_number)
    """)
    op.drop_column('customers', 'home_contact_number')

    # ── Primary address: billing (the old payment address), else the first ──
    op.add_column('customer_addresses', sa.Column('is_primary', sa.Boolean(), nullable=False, server_default='false'))
    op.execute("""
        update customer_addresses set is_primary = true
        where id in (select distinct on (customer_id) id from customer_addresses order by customer_id, address_type, id)
    """)
    op.create_index('uq_customer_addresses_one_primary', 'customer_addresses', ['customer_id'], unique=True,
                    postgresql_where=sa.text('is_primary'))

    # ── One general contact per customer, one contact per address ──
    for column, (_, size) in GENERAL.items():
        op.add_column('customers', sa.Column(column, sa.String(size)))
    rows = conn.execute(sa.text(f"""
        select p.id, a.customer_id, p.address_id from {CONTACT} p join customer_addresses a on a.id = p.address_id
        where p.active order by p.is_primary desc, a.address_type, p.id
    """)).fetchall()
    address_ids = {}
    for aid, customer in conn.execute(sa.text('select id, customer_id from customer_addresses order by address_type')):
        address_ids.setdefault(customer, []).append(aid)
    place = _place_contacts(rows, address_ids)
    general = [cid for cid, to in place.items() if to == 'general']
    kept = {cid: to for cid, to in place.items() if to not in ('general', None)}
    conn.execute(sa.text(f"""
        insert into {ARCHIVE} (table_name, row_id, row_data)
        select '{CONTACT}', p.id, to_jsonb(p) || jsonb_build_object('customer_id', a.customer_id, 'outcome',
            case when p.id = any(:general) then 'general' when p.id = any(:kept) then 'address' else 'left_over' end)
        from {CONTACT} p join customer_addresses a on a.id = p.address_id
    """), {'general': general, 'kept': list(kept)})
    sets = ', '.join(f'{column} = p.{field}' for column, (field, _) in GENERAL.items())
    conn.execute(sa.text(f"""
        update customers c set {sets} from {CONTACT} p join customer_addresses a on a.id = p.address_id
        where a.customer_id = c.id and p.id = any(:general)
    """), {'general': general})
    conn.execute(sa.text(f'delete from {CONTACT} where not (id = any(:kept))'), {'kept': list(kept)})
    for cid, address in kept.items():
        conn.execute(sa.text(f'update {CONTACT} set address_id = :a where id = :i and address_id <> :a'), {'a': address, 'i': cid})
    op.drop_index('uq_customer_contact_one_primary', table_name=CONTACT)
    op.drop_index('ix_customer_contact_person_address_id', table_name=CONTACT)
    op.create_unique_constraint('customer_contact_person_address_id_key', CONTACT, ['address_id'])
    op.drop_column(CONTACT, 'is_primary')
    op.drop_column(CONTACT, 'active')

    # ── Shipping info ──
    op.create_table(
        'shipping_agents',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('name', sa.String(255), nullable=False),
        sa.Column('company', sa.String(255)),
        sa.Column('phone', sa.String(20)),
        sa.Column('email', sa.String(75)),
        sa.Column('address', sa.String(1000)),
        sa.Column('created_by', sa.Integer()),
        sa.Column('updated_by', sa.Integer()),
        sa.Column('created_at', sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column('updated_at', sa.DateTime(), nullable=False, server_default=sa.func.now()),
    )
    op.execute("create unique index uq_shipping_agents_name_company on shipping_agents (lower(btrim(name)), lower(btrim(coalesce(company, ''))))")
    op.add_column('customers', sa.Column('incoterm', sa.String(3)))
    op.add_column('customers', sa.Column('shipment_method', sa.String(10)))
    op.add_column('customers', sa.Column('shipping_agent_id', sa.Integer()))
    op.create_foreign_key('fk_customers_shipping_agent', 'customers', 'shipping_agents', ['shipping_agent_id'], ['id'], ondelete='SET NULL')
    op.create_index('ix_customers_shipping_agent_id', 'customers', ['shipping_agent_id'])


def downgrade() -> None:
    op.drop_index('ix_customers_shipping_agent_id', table_name='customers')
    for column in ('shipping_agent_id', 'shipment_method', 'incoterm'):
        op.drop_column('customers', column)
    op.drop_table('shipping_agents')

    op.add_column('customers', sa.Column('home_contact_number', sa.String(20)))
    op.execute('update customers set home_contact_number = extra_contact_numbers[1]')
    op.drop_column('customers', 'extra_contact_numbers')

    # Contacts: rows still there get their old flags and address back, the others return from the archive.
    op.drop_constraint('customer_contact_person_address_id_key', CONTACT, type_='unique')
    op.create_index('ix_customer_contact_person_address_id', CONTACT, ['address_id'])
    op.add_column(CONTACT, sa.Column('is_primary', sa.Boolean(), nullable=False, server_default='false'))
    op.add_column(CONTACT, sa.Column('active', sa.Boolean(), nullable=False, server_default='true'))
    old = f"{ARCHIVE} o where o.table_name = '{CONTACT}'"
    address_exists = "exists (select 1 from customer_addresses a where a.id = (o.row_data->>'address_id')::int)"
    op.execute(f"""
        update {CONTACT} p set is_primary = (o.row_data->>'is_primary')::boolean, active = (o.row_data->>'active')::boolean,
               address_id = case when {address_exists} then (o.row_data->>'address_id')::int else p.address_id end
        from {old} and o.row_id = p.id
    """)
    op.execute(f"insert into {CONTACT} select r.* from {ARCHIVE} o, jsonb_populate_record(null::{CONTACT}, o.row_data) r "
               f"where o.table_name = '{CONTACT}' and {address_exists} on conflict do nothing")
    # The general contact as it is now; one entered since the upgrade goes to the primary address.
    sets = ', '.join(f'{field} = c.{column}' for column, (field, _) in GENERAL.items())
    op.execute(f"""
        update {CONTACT} p set {sets} from customers c, {old} and o.row_id = p.id and o.row_data->>'outcome' = 'general'
          and c.id = (o.row_data->>'customer_id')::int and c.contact_person_name is not null
    """)
    new_general = f"""c.contact_person_name is not null and not exists (select 1 from {old} and o.row_data->>'outcome' = 'general'
                      and (o.row_data->>'customer_id')::int = c.id and exists (select 1 from {CONTACT} p where p.id = o.row_id))"""
    op.execute(f"""
        insert into customer_addresses (customer_id, address_type, is_primary) select c.id, 'billing', true from customers c
        where {new_general} and not exists (select 1 from customer_addresses a where a.customer_id = c.id)
    """)
    op.execute(f"""
        insert into {CONTACT} (address_id, {', '.join(f for f, _ in GENERAL.values())}, created_at, updated_at)
        select a.id, {', '.join(f'c.{column}' for column in GENERAL)}, now(), now()
        from customers c join customer_addresses a on a.customer_id = c.id and a.is_primary where {new_general}
    """)
    op.execute(f"""
        update {CONTACT} p set is_primary = (p.id = (select q.id from {CONTACT} q where q.address_id = p.address_id and q.active
                                                    order by q.is_primary desc, q.id limit 1))
        where p.active
    """)
    op.create_index('uq_customer_contact_one_primary', CONTACT, ['address_id'], unique=True, postgresql_where=sa.text('is_primary'))
    op.execute(f"delete from {ARCHIVE} where table_name = '{CONTACT}'")
    for column in GENERAL:
        op.drop_column('customers', column)
    op.drop_index('uq_customer_addresses_one_primary', table_name='customer_addresses')
    op.drop_column('customer_addresses', 'is_primary')
