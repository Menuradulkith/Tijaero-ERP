import enum

from app.common.base_models import TimestampMixin, AuditMixin
from app.db.base import Base
from sqlalchemy import TIMESTAMP, Boolean, Column, Date
from sqlalchemy import Enum as SQLEnum
from sqlalchemy import ForeignKey, Integer, Numeric, String, Text
from sqlalchemy.orm import relationship


class QuoteType(str, enum.Enum):
    QUOTATION = "quotation"


class QuoteStatus(str, enum.Enum):

    CREATED = "created"  # saved, not sent yet; the only status that can be edited
    PENDING_APPROVAL = "pending_approval"
    SUBMITTED = "submitted"  # Sent/submitted to customer
    UNDER_REVIEW = "under_review"  # Customer reviewing
    APPROVED = "approved"
    SENT = "sent"  # sent to the customer, waiting for the answer
    CONFIRMED = "confirmed"  # the customer accepted it
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    EXPIRED = "expired"
    PARTIALLY_PROCESSED = "partially_processed"  # Some items converted/procured
    COMPLETED = "completed"  # All items fulfilled/cancelled/converted — the real terminal "done" state
    SO_CREATED = "so_created"  # Sales Order created from this quotation


# A quotation in one of these is past the point of expiring: closed, being processed, or accepted by the customer
NOT_EXPIRING_STATUSES = tuple(s.value for s in (
    QuoteStatus.EXPIRED, QuoteStatus.COMPLETED, QuoteStatus.REJECTED, QuoteStatus.SO_CREATED,
    QuoteStatus.PARTIALLY_PROCESSED, QuoteStatus.ACCEPTED, QuoteStatus.CONFIRMED,
))


class DiscountType(str, enum.Enum):
    NONE = "none"
    PERCENTAGE = "percentage"
    FIXED = "fixed"


class SalesQuote(Base, AuditMixin):


    __tablename__ = "sales_quotes"

    id = Column(Integer, primary_key=True, index=True)
    quote_no = Column(String(200), unique=True, nullable=False, index=True)
    quote_type = Column(
        String(30), nullable=False, default=QuoteType.QUOTATION.value
    )  
    branch_code = Column(String(200), nullable=False) 
    customer_id = Column(Integer, ForeignKey("customers.id"), nullable=False)
    sale_rep_id = Column(Integer, ForeignKey("employees.id"), nullable=True)  # Optional
    created_date = Column(Date, nullable=False)
    created_date_time = Column(TIMESTAMP, nullable=False)
    valid_until = Column(Date, nullable=False)  # shown as "Expiry Date"
    expected_delivery_date = Column(Date, nullable=True)  # shown as "Requested Delivery Date"
    payment_term_days = Column(Integer, nullable=True)  # days after invoicing, like customers.credit_days; 0 = due on receipt
    shipment_method = Column(String(10), nullable=True)  # app.common.enums.ShipmentMethod

    status = Column(String(30), nullable=False, default=QuoteStatus.CREATED.value)
    approval = Column(Boolean, nullable=False, default=False)
    approval_id = Column(Integer, ForeignKey("approvals.id"), nullable=True)
    special = Column(Boolean, nullable=False, default=False)
    sys_code = Column(Integer, nullable=True)

    is_estimate = Column(
        Boolean, nullable=False, default=True
    )  
    remarks = Column(Text, nullable=True)  
    customer_notes = Column(Text, nullable=True)
    discount_type = Column(
        String(30), nullable=False, default=DiscountType.NONE.value
    )
    discount_percentage = Column(Numeric(60, 2), nullable=False, default=0)
    tax_mode = Column(String(20), nullable=False, default="none")  # none, inclusive, exclusive
    tax_rate = Column(Numeric(5, 2), nullable=False, default=0)
    total_amount = Column(Numeric(60, 2), nullable=False, default=0)

    converted_to_invoice_id = Column(Integer, ForeignKey("invoices.id"), nullable=True)
    converted_at = Column(TIMESTAMP, nullable=True)
    converted_by = Column(Integer, ForeignKey("accounts_user.id"), nullable=True)
    
    # Workflow date tracking
    submitted_date = Column(TIMESTAMP, nullable=True)  # When submitted to customer
    # The customer's go-ahead after the quote was sent. Until it is set, a sent quote can only be
    # confirmed or rejected; PO/SO creation opens up after.
    confirmed_date = Column(TIMESTAMP, nullable=True)
    po_created_date = Column(TIMESTAMP, nullable=True)  # When PO was created from this quote
    approved_date = Column(TIMESTAMP, nullable=True)  # When customer approved
    approved_by_customer = Column(String(200), nullable=True)  # Customer contact who approved
    rejection_date = Column(TIMESTAMP, nullable=True)  # When rejected
    conversion_date = Column(TIMESTAMP, nullable=True)  # When converted to invoice
    
    # Linked PO tracking
    linked_po_id = Column(Integer, ForeignKey("purchasing_orders.id"), nullable=True)
    
    # Revision tracking
    parent_quote_id = Column(Integer, ForeignKey("sales_quotes.id"), nullable=True)
    revision_number = Column(Integer, nullable=False, default=1)
    
    # Rejection / expiry tracking
    rejection_reason = Column(Text, nullable=True)
    
    # Relationships
    customer = relationship(
        "Customer", foreign_keys=[customer_id], backref="sales_quotes"
    )
    sale_rep = relationship("Employee", backref="sales_quotes")
    approval_record = relationship(
        "Approvals", backref="sales_quotes", foreign_keys=[approval_id]
    )
    converted_invoice = relationship(
        "Invoice", foreign_keys=[converted_to_invoice_id], backref="source_quotes"
    )
    converted_by_user = relationship(
        "User", foreign_keys=[converted_by], backref="converted_quotes"
    )
    linked_po = relationship(
        "PurchasingOrder", foreign_keys="SalesQuote.linked_po_id", backref="source_quote_link"
    )
    items = relationship(
        "SalesQuoteItem", back_populates="quote", cascade="all, delete-orphan"
    )

    @property
    def discount_value(self):
        """Header discount as entered (percentage or fixed amount), stored in discount_percentage."""
        return self.discount_percentage

    def is_due_to_expire(self, today) -> bool:
        """Past its expiry date without the customer having accepted it (same rule as get_expired_quotes)."""
        return self.valid_until < today and self.confirmed_date is None and self.status not in NOT_EXPIRING_STATUSES

    def expired_message(self) -> str:
        return (f"Quotation {self.quote_no} expired on {self.valid_until.isoformat()}. "
                "Create a revision with a new expiry date.")


class SalesQuoteItem(Base, AuditMixin):

    __tablename__ = "sales_quote_items"

    id = Column(Integer, primary_key=True, index=True)
    quote_id = Column(Integer, ForeignKey("sales_quotes.id"), nullable=False)
    product_id = Column(Integer, ForeignKey("products.id"), nullable=False)

    quantity = Column(Integer, nullable=False)

    selling_price = Column(Numeric(60, 2), nullable=False)  
    minimum_selling_price = Column(
        Numeric(60, 2), nullable=False
    )  
    # Pre-cost of one when the line was priced (see quotation_costs); set by the server, never in the quotation response
    unit_cost = Column(Numeric(18, 2), nullable=True)
    discount_percentage = Column(Numeric(60, 2), nullable=False, default=0) 
    warrenty_month = Column(String(30), nullable=False)
    created_date = Column(TIMESTAMP, nullable=False)

    is_price_estimate = Column(
        Boolean, nullable=False, default=False
    )  
    stock_status = Column(
        String(30), nullable=True, default=None
    )  # 'in_stock', 'needs_procurement', or None (not checked)
    description = Column(Text, nullable=True)  
    remark = Column(Text, nullable=True)  

    # Per-item conversion tracking
    item_status = Column(String(30), nullable=False, default="pending")  # pending, completed, cancelled, partial
    converted_qty = Column(Integer, nullable=False, default=0)  # how many units have been converted to SO

    # Price tier link — nullable for rows created before this feature
    price_tier_id = Column(Integer, ForeignKey("product_price_tiers.id"), nullable=True, index=True)

    quote = relationship("SalesQuote", back_populates="items")
    product = relationship("Product", backref="sales_quote_items")
    price_tier = relationship("ProductPriceTier", back_populates="quote_items")
