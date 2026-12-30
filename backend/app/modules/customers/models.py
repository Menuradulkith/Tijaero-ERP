from typing import Optional

from sqlalchemy import Column, Integer, String, Text, Enum as SQLEnum, ForeignKey, Date, Boolean, TIMESTAMP, Numeric, BigInteger, Index, func, text, Table, CheckConstraint, UniqueConstraint
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import relationship
from app.db.base import Base
from app.common.base_models import AuditMixin
from app.modules.customers.completeness import missing_tabs
from app.modules.customers.enums import CustomerAddressType, CustomerType

# Association table for coupon-product many-to-many relationship
coupon_products = Table(
    'coupon_products',
    Base.metadata,
    Column('coupon_id', Integer, ForeignKey('customer_cupon_codes.id', ondelete='CASCADE'), primary_key=True),
    Column('product_id', Integer, ForeignKey('products.id', ondelete='CASCADE'), primary_key=True)
)

# Association table for coupon-category many-to-many relationship
coupon_categories = Table(
    'coupon_categories',
    Base.metadata,
    Column('coupon_id', Integer, ForeignKey('customer_cupon_codes.id', ondelete='CASCADE'), primary_key=True),
    Column('category_id', Integer, ForeignKey('category.id', ondelete='CASCADE'), primary_key=True)
)

# Association table for coupon-brand many-to-many relationship
coupon_brands = Table(
    'coupon_brands',
    Base.metadata,
    Column('coupon_id', Integer, ForeignKey('customer_cupon_codes.id', ondelete='CASCADE'), primary_key=True),
    Column('brand_id', Integer, ForeignKey('items_brand.id', ondelete='CASCADE'), primary_key=True)
)

class Customer(Base, AuditMixin):
    __tablename__ = "customers"
    __table_args__ = (
        CheckConstraint("NOT (is_draft AND active)", name="ck_customers_draft_not_active"),
        CheckConstraint("approval_id IS NULL OR is_draft", name="ck_customers_pending_is_draft"),
    )
    
    id = Column(Integer, primary_key=True, index=True)
    # Sequential display number shown as the Customers grid's first column
    # (0001, 0002, ...) — see CustomerRepository.get_next_customer_no.
    # Distinct from `id`, which is an internal PK not meant for display.
    customer_no = Column(String(10), unique=True, nullable=False, index=True)
    # "individual" or "business" — decides which fields are required/shown.
    customer_type = Column(String(20), nullable=False, default=CustomerType.INDIVIDUAL.value, server_default=CustomerType.INDIVIDUAL.value, index=True)
    title = Column(String(30))
    customer_name = Column(String(255), nullable=False, index=True)
    name_in_cheque_card = Column(String(255))
    occupation = Column(String(255))
    company_name = Column(String(255))
    tax_registration_number = Column(String(50))
    vat_registration_number = Column(String(50))
    # Tax treatment (same fixed set as Supplier.tax_area — app.common.enums.SupplierTaxArea).
    tax_area = Column(String(30))
    # Receivables grouping — app.modules.customers.enums.CustomerAccountingGroup.
    accounting_group = Column(String(30))
    # customer / prospect / end_customer — app.modules.customers.enums.CustomerCategory.
    customer_category = Column(String(20), nullable=False, default="customer", server_default="customer")
    company_registration_number = Column(String(50))
    bank_details = Column(Text)
    # Structured bank account (account name, bank name and account number
    # are required when a customer is created).
    bank_account_name = Column(String(255))
    bank_name = Column(String(255))
    bank_account_no = Column(String(50))
    bank_branch = Column(String(255))
    bank_branch_code = Column(String(30))
    bank_swift_code = Column(String(20))
    # Correspondent (intermediary) bank used for international transfers.
    correspondent_bank_name = Column(String(255))
    correspondent_bank_location = Column(String(255))
    correspondent_bank_swift_code = Column(String(20))
    correspondent_bank_iban = Column(String(34))
    date_joined = Column(TIMESTAMP, nullable=False)
    birthdate = Column(Date)
    id_card_number = Column(String(12))
    gender = Column(String(30))
    civil_status = Column(String(30))
    passport_no = Column(String(50))
    no_of_kids = Column(String(30))
    email = Column(String(75), index=True)
    mobile_contact_number = Column(String(20))  # the primary number
    extra_contact_numbers = Column(ARRAY(String(20)), nullable=False, default=list, server_default="{}")
    # The general contact person at the customer; each address can have its own (CustomerContactPerson).
    contact_person_title = Column(String(30))
    contact_person_name = Column(String(255))
    contact_person_designation = Column(String(255))
    contact_person_phone = Column(String(20))
    contact_person_email = Column(String(75))
    credit_days = Column(Integer, nullable=False)

    max_credit_limit = Column(Integer, nullable=False)
    left_credit_amount = Column(Integer)
    active = Column(Boolean, nullable=False)
    # Not approved: never active. A new customer is submitted for approval once its tabs are filled in; after
    # that every edit sends it back for approval by itself. Rejecting leaves it here with the reason.
    is_draft = Column(Boolean, nullable=False, default=False, server_default="false")
    approval_id = Column(Integer, ForeignKey("approvals.id", ondelete="SET NULL"), index=True)  # only while waiting for it
    submitted_by = Column(Integer)
    submitted_at = Column(TIMESTAMP)
    rejection_reason = Column(Text)
    # What approving makes it: false when an inactive customer was edited
    active_when_approved = Column(Boolean, nullable=False, default=True, server_default="true")
    country_id = Column(Integer, ForeignKey("country.id"))
    # 3-letter ISO 4217 code the customer is normally invoiced in (defaults to
    # the system currency in the UI); a plain string, not a FK, like Supplier.
    default_currency = Column(String(3))
    initial_credit_amount = Column(Integer)
    # The sales user who looks after this customer (CustomerService.sales_agents lists who can be picked).
    agent_user_id = Column(Integer, ForeignKey("accounts_user.id", ondelete="SET NULL"), index=True)
    # How goods are normally sent to this customer (app.common.enums.Incoterm / ShipmentMethod).
    incoterm = Column(String(3))
    shipment_method = Column(String(10))
    # The freight company, not the sales agent above. One record can be used by many customers.
    shipping_agent_id = Column(Integer, ForeignKey("shipping_agents.id", ondelete="SET NULL"), index=True)

    country = relationship("Country", back_populates="customers", foreign_keys=[country_id])
    invoices = relationship("Invoice", foreign_keys="Invoice.customer_id", back_populates="customer")
    advance_payments = relationship("CustomerAdvancePayments", back_populates="customer")
    credits_settle = relationship("CustomerCreditsSettle", back_populates="customer")
    support_tickets = relationship("CustomerSupport", back_populates="customer")
    credit_notes = relationship("CustomerCreditNotes", back_populates="customer")
    shipping_agent = relationship("ShippingAgent")
    addresses = relationship(
        "CustomerAddress",
        back_populates="customer",
        cascade="all, delete-orphan",
        order_by="CustomerAddress.address_type",  # billing, shipping, warehouse
    )

    def address_for(self, kind: CustomerAddressType) -> Optional["CustomerAddress"]:
        return next((a for a in self.addresses if a.address_type == kind.value), None)

    @property
    def primary_address(self) -> Optional["CustomerAddress"]:
        return next((a for a in self.addresses if a.is_primary), self.addresses[0] if self.addresses else None)

    @property
    def billing_address(self) -> Optional["CustomerAddress"]:
        """The primary address stands in when there is no billing address."""
        return self.address_for(CustomerAddressType.BILLING) or self.primary_address

    @property
    def shipping_address(self) -> Optional["CustomerAddress"]:
        """Where goods go: the primary address when there is no separate shipping address."""
        return self.address_for(CustomerAddressType.SHIPPING) or self.primary_address

    @property
    def missing_tabs(self) -> list:
        return missing_tabs(lambda field: getattr(self, field))

    @property
    def pending_approval(self) -> bool:
        return self.approval_id is not None

    def not_active_reason(self) -> str:
        """Why it cannot be used, to finish "Customer 'X' ... before creating an invoice."."""
        if self.pending_approval:
            return "is waiting for approval. Please get the customer approved"
        if self.is_draft:
            if self.submitted_at:
                return "was rejected. Please correct the customer and get it approved"
            return "is still a draft. Please complete the customer's tabs and get it approved"
        return "is inactive. Please reactivate the customer"


class CustomerAddress(Base, AuditMixin):
    """One address of a customer per address type (billing / shipping / warehouse); one of them is the primary address."""
    __tablename__ = "customer_addresses"
    __table_args__ = (
        UniqueConstraint("customer_id", "address_type", name="uq_customer_addresses_type"),
        CheckConstraint("address_type IN ('billing', 'shipping', 'warehouse')", name="ck_customer_addresses_type"),
        Index("uq_customer_addresses_one_primary", "customer_id", unique=True, postgresql_where=text("is_primary")),
    )

    id = Column(Integer, primary_key=True)
    customer_id = Column(Integer, ForeignKey("customers.id", ondelete="CASCADE"), nullable=False)
    address_type = Column(String(20), nullable=False)
    is_primary = Column(Boolean, nullable=False, default=False, server_default="false")
    address_line1 = Column(String(1000))  # long enough for the old one-box addresses
    address_line2 = Column(String(255))
    city = Column(String(120))
    state = Column(String(120))
    postal_code = Column(String(20))
    country_id = Column(Integer, ForeignKey("country.id"))

    customer = relationship("Customer", back_populates="addresses")
    country = relationship("Country")
    contact = relationship(
        "CustomerContactPerson",
        back_populates="address",
        cascade="all, delete-orphan",
        uselist=False,
    )

    @property
    def lines(self) -> list:
        """The address as printed: line 1, line 2, "city, state, postal code"."""
        clean = lambda *parts: [p.strip() for p in parts if p and p.strip()]  # noqa: E731
        return clean(self.address_line1, self.address_line2, ", ".join(clean(self.city, self.state, self.postal_code)))

    @property
    def text(self) -> str:
        return ", ".join(self.lines)


class CustomerContactPerson(Base, AuditMixin):
    """The person to reach at one of the customer's addresses (one per address)."""
    __tablename__ = "customer_contact_person"

    id = Column(Integer, primary_key=True, index=True)
    address_id = Column(Integer, ForeignKey("customer_addresses.id", ondelete="CASCADE"), nullable=False, unique=True)
    title = Column(String(30))
    full_name = Column(String(255), nullable=False)
    designation = Column(String(255))
    email = Column(String(75))
    phone = Column(String(20))

    address = relationship("CustomerAddress", back_populates="contact")


class ShippingAgent(Base, AuditMixin):
    """A freight / forwarding company. Any customer can be linked to it."""
    __tablename__ = "shipping_agents"
    __table_args__ = (
        Index("uq_shipping_agents_name_company", func.lower(func.btrim(text("name"))), func.lower(func.btrim(func.coalesce(text("company"), text("''")))), unique=True),
    )

    id = Column(Integer, primary_key=True)
    name = Column(String(255), nullable=False)
    company = Column(String(255))
    phone = Column(String(20))
    email = Column(String(75))
    address = Column(String(1000))

    @property
    def label(self) -> str:
        return f"{self.name} ({self.company})" if self.company else self.name


class CustomerAdvancePayments(Base, AuditMixin):
    __tablename__ = "customer_advance_payments"
    
    id = Column(Integer, primary_key=True, index=True)
    advance_payments_no = Column(String(200), unique=True, nullable=False)
    payment_method = Column(String(30), nullable=False)
    branch_code = Column(String(200), nullable=False)
    payment_amount = Column(Numeric(60, 2), nullable=False)
    applied_amount = Column(Numeric(60, 2), nullable=False, default=0)  # Amount already applied to invoices
    remaining_amount = Column(Numeric(60, 2), nullable=False, default=0)  # Remaining balance available
    is_fully_applied = Column(Boolean, nullable=False, default=False)  # True when fully consumed
    remarks = Column(Text)
    created_date = Column(Date, nullable=False)
    customer_id = Column(Integer, ForeignKey("customers.id"), nullable=False)
    cheque_date = Column(Date, nullable=False)
    active = Column(Boolean, nullable=False)
    quote_id = Column(Integer, ForeignKey("sales_quotes.id"), nullable=True, unique=True)

    customer = relationship("Customer", back_populates="advance_payments")
    invoices = relationship("Invoice", back_populates="advance_payment")
    quote = relationship("SalesQuote", foreign_keys=[quote_id])


class CustomerCreditNotes(Base, AuditMixin):
    __tablename__ = "customer_credit_notes"
    
    id = Column(Integer, primary_key=True, index=True)
    customer_id = Column(Integer, ForeignKey("customers.id"), nullable=False)
    date = Column(TIMESTAMP, nullable=False)
    amount = Column(Numeric(60, 2), nullable=False)
    remark = Column(Text, nullable=False)
    invoice_no = Column(String(200))
    

    customer = relationship("Customer", back_populates="credit_notes")
    # Note: Credit notes are for sale returns/vouchers, not directly linked to invoices table


class CustomerCreditsSettle(Base, AuditMixin):
    __tablename__ = "customer_credits_settle"
    
    id = Column(Integer, primary_key=True, index=True)
    customer_credits_settle_no = Column(String(200), unique=True, nullable=False)
    branch_code = Column(String(200), nullable=False)
    created_date = Column(TIMESTAMP, nullable=False)
    customer_id = Column(Integer, ForeignKey("customers.id"), nullable=False)

    customer = relationship("Customer", back_populates="credits_settle")
    transactions = relationship("CustomerCreditsSettleTransaction", back_populates="credit_settle")


class CustomerCreditsSettleTransaction(Base, AuditMixin):
    __tablename__ = "customer_credits_settle_transaction"
    
    id = Column(Integer, primary_key=True, index=True)
    payment_method = Column(String(30), nullable=False)
    cheque_date = Column(Date, nullable=False)
    payment_amount = Column(Numeric(60, 2), nullable=False)
    payment_method_number = Column(String(300))
    remarks = Column(Text)
    created_date = Column(TIMESTAMP, nullable=False)
    customer_credit_settle_id = Column(Integer, ForeignKey("customer_credits_settle.id"), nullable=False)
    invoice_id = Column(Integer, ForeignKey("invoices.id"), nullable=False)
    # Bank transfer verification workflow
    status = Column(String(30), nullable=False, server_default="completed")  # completed, pending_verification, rejected
    bank_deposit_id = Column(Integer, ForeignKey("bank_deposits.id"), nullable=True)
    
    credit_settle = relationship("CustomerCreditsSettle", back_populates="transactions")
    invoice = relationship("Invoice", back_populates="credits_settle_transactions")
    bank_deposit = relationship("BankDeposits", foreign_keys=[bank_deposit_id])


class CustomerCuponCodes(Base, AuditMixin):
    __tablename__ = "customer_cupon_codes"
    
    id = Column(Integer, primary_key=True, index=True)
    cupon_code = Column(String(50), unique=True, nullable=False)  # Barcode/coupon code
    description = Column(String(255))  # Optional description
    discount_type = Column(String(20), nullable=False, default="PERCENT")  # PERCENT or AMOUNT
    discount_value = Column(Numeric(60, 2), nullable=False, default=0)  # Discount value
    minimum_invoice_amount = Column(Numeric(60, 2), nullable=False, default=0)  # Minimum invoice amount required
    limit_by_usage = Column(Integer, nullable=False, default=1000)  # Total global usage limit
    limit_for_customer = Column(Integer, nullable=False, default=10)  # Per customer usage limit
    valid_until_date = Column(Date, nullable=False)
    active = Column(Boolean, nullable=False, default=True)
    usage_count = Column(Integer, nullable=False, default=0)  # Track total usage count
    created_date = Column(TIMESTAMP, server_default=func.now())
    
    # Legacy single product field (deprecated - use products relationship instead)
    limit_validity_product_id = Column(Integer, ForeignKey("products.id"))  # Specific product

    # Many-to-many relationship with products for restriction
    products = relationship("Product", secondary=coupon_products, backref="restricted_coupons")
    # Many-to-many relationship with categories for restriction
    categories = relationship("Category", secondary=coupon_categories, backref="restricted_coupons")
    # Many-to-many relationship with brands for restriction
    brands = relationship("ItemsBrand", secondary=coupon_brands, backref="restricted_coupons")
    # Legacy single product relationship (deprecated)
    product = relationship("Product", foreign_keys=[limit_validity_product_id], back_populates="cupon_codes")
    invoices = relationship("Invoice", back_populates="cupon")
    usages = relationship("CouponUsage", back_populates="coupon", cascade="all, delete-orphan")


# POS lookup is case-insensitive, so "X" and "x" must be one coupon (one usage limit).
Index("uq_customer_cupon_codes_upper", func.upper(CustomerCuponCodes.cupon_code), unique=True)


class CouponUsage(Base, AuditMixin):
    """Track coupon usage per customer"""
    __tablename__ = "coupon_usage"
    
    id = Column(Integer, primary_key=True, index=True)
    coupon_id = Column(Integer, ForeignKey("customer_cupon_codes.id"), nullable=False)
    customer_id = Column(Integer, ForeignKey("customers.id"), nullable=False)
    invoice_id = Column(Integer, ForeignKey("invoices.id"), nullable=False)
    discount_amount = Column(Numeric(60, 2), nullable=False)
    used_date = Column(TIMESTAMP, nullable=False)
    
    coupon = relationship("CustomerCuponCodes", back_populates="usages")
    customer = relationship("Customer")
    invoice = relationship("Invoice")


class CustomerGiftVoucher(Base, AuditMixin):
    __tablename__ = "customer_gift_voucher"
    
    id = Column(Integer, primary_key=True, index=True)
    barcode_no = Column(String(50), unique=True, nullable=False)  # Voucher code/barcode
    amount = Column(Numeric(60, 2), nullable=False)  # Original voucher amount
    balance = Column(Numeric(60, 2), nullable=False)  # Remaining balance
    date = Column(Date, nullable=False)  # Issue date
    valid_period_in_months = Column(Integer, nullable=False, default=12)
    status = Column(String(20), nullable=False, default="active")  # active, fully_claimed, expired
    purchased_invoice_no = Column(String(200))  # Invoice where voucher was purchased
    claimed_date = Column(TIMESTAMP)  # When fully claimed
    claimed_invoice_no = Column(String(200))  # Invoice where fully claimed
    # Payment details for cashbook tracking
    payment_method = Column(String(50), default="cash")  # cash, card, bank_transfer, cheque
    branch_code = Column(String(50))  # Branch where voucher was sold
    customer_name = Column(String(200))  # Customer who purchased (optional for walk-in)
    created_at = Column(TIMESTAMP, server_default=func.now())
    
    # Relationship to track usage history
    usages = relationship("VoucherUsage", back_populates="voucher", cascade="all, delete-orphan")


class VoucherUsage(Base, AuditMixin):
    """Track voucher usage per invoice (supports partial redemptions)"""
    __tablename__ = "voucher_usage"
    
    id = Column(Integer, primary_key=True, index=True)
    voucher_id = Column(Integer, ForeignKey("customer_gift_voucher.id"), nullable=False)
    invoice_id = Column(Integer, ForeignKey("invoices.id"), nullable=False)
    amount_used = Column(Numeric(60, 2), nullable=False)
    used_date = Column(TIMESTAMP, nullable=False)
    
    voucher = relationship("CustomerGiftVoucher", back_populates="usages")
    invoice = relationship("Invoice")




