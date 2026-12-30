"""
Centralized enumerations for TijaeroERP.

All status string literals used across the ERP must be defined here.
Import and compare against these enums instead of using raw strings.
"""

from enum import Enum


class Status(str, Enum):
    ACTIVE = "active"
    INACTIVE = "inactive"
    DELETED = "deleted"


class DocumentStatus(str, Enum):
    DRAFT = "draft"
    PENDING = "pending"
    PENDING_APPROVAL = "pending_approval"
    SUBMITTED = "submitted"
    APPROVED = "approved"
    REJECTED = "rejected"
    CANCELLED = "cancelled"
    COMPLETED = "completed"


class ApprovalStatus(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    CANCELLED = "cancelled"


class PaymentStatus(str, Enum):
    UNPAID = "unpaid"
    PARTIAL = "partial"
    PAID = "paid"
    REFUNDED = "refunded"
    CANCELLED = "cancelled"


class PaymentMethod(str, Enum):
    CASH = "cash"
    CREDIT = "credit"
    CHEQUE = "cheque"
    CARD_VISA = "card_visa"
    CARD_MASTERCARD = "card_mastercard"
    CARD_AMEX = "card_amex"
    BANK_TRANSFER = "bank_transfer"
    CREDIT_NOTE = "credit_note"


class TrackingType(str, Enum):
    """How a product's stock is tracked (mirrors Odoo/ERPNext/SAP item tracking).

    SERIAL: one unique barcode/serial per unit (quantity is always 1).
    BATCH:  units are grouped into a batch/lot with a batch number and optional expiry.
    NONE:   quantity only, no barcode or batch.
    """
    SERIAL = "serial"
    BATCH = "batch"
    NONE = "none"


class StockStatus(str, Enum):
    AVAILABLE = "available"
    SOLD = "sold"
    RESERVED = "reserved"
    RETURNED = "returned"
    RETURNED_TO_SUPPLIER = "returned_to_supplier"
    RETURNED_NON_RESTOCKABLE = "returned_non_restockable"
    RETURN_PENDING = "return_pending"
    TRANSFERRED = "transferred"
    TRANSFER_PENDING = "transfer_pending"
    IN_TRANSIT = "in_transit"
    DAMAGED = "damaged"
    FROZEN = "frozen"  # quality/admin hold — on hand but blocked from sale
    CANCELLED = "cancelled"  # received on a GRN that was later cancelled
    CONSUMED = "consumed"  # issued to a production order as a component
    ADJUSTED_OUT = "adjusted_out"  # written off by a posted stock count (not found)


class AssetStatus(str, Enum):
    AVAILABLE = "available"
    IN_USE = "in_use"
    RETIRED = "retired"
    DISPOSED = "disposed"
    RETURNED = "returned"  # From sale return (non-restockable)
    TRANSFERRED = "transferred"  # Moved back to sales stock (row kept for the unit's history)


class ExpenseStatus(str, Enum):
    PENDING = "pending"
    SUBMITTED = "submitted"
    APPROVED = "approved"
    REJECTED = "rejected"
    PAID = "paid"
    RECORDED = "recorded"


class ReturnCondition(str, Enum):
    GOOD = "good"
    DAMAGED = "damaged"
    DEFECTIVE = "defective"
    OPENED = "opened"


class ReturnReason(str, Enum):
    DEFECTIVE = "defective"
    WRONG_ITEM = "wrong_item"
    CUSTOMER_CHANGED_MIND = "customer_changed_mind"
    DAMAGED = "damaged"
    OTHER = "other"


class PurchaseOrderStatus(str, Enum):
    DRAFT = "draft"  # saved, not submitted for approval yet
    PENDING_APPROVAL = "pending_approval"
    PENDING = "pending"
    APPROVED = "approved"
    PARTIALLY_COMPLETED = "partially_completed"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    REJECTED = "rejected"
    # Manually closed while only partially received — the supplier has
    # confirmed no more units are coming for the remaining ordered qty, so
    # the order stops counting as "outstanding" without pretending it was
    # fully completed.
    SHORT_CLOSED = "short_closed"


class SupplierTaxArea(str, Enum):
    """A supplier's tax treatment classification — standard ERP "fiscal
    position" concept (cf. Odoo's Fiscal Position, SAP tax classification).
    Independent of the company-wide default tax rate (Settings.default_tax_rate)
    and of tax_registration_number (just an ID string)."""
    DOMESTIC_STANDARD = "domestic_standard"
    DOMESTIC_ZERO_RATED = "domestic_zero_rated"
    DOMESTIC_EXEMPT = "domestic_exempt"
    EXPORT = "export"
    IMPORT = "import"


class SupplierAccountingGroup(str, Enum):
    """Which payables group a supplier belongs to, used to group suppliers for
    accounting and reporting (cf. IFS supplier accounting group / SAP vendor
    account group). A small fixed set, not a table."""
    LOCAL_TRADE = "local_trade"
    FOREIGN_TRADE = "foreign_trade"
    RELATED_PARTY = "related_party"
    SERVICES = "services"
    OTHER = "other"


class Incoterm(str, Enum):
    """Incoterms 2020 (ICC) — who pays freight/insurance and where risk passes."""
    EXW = "EXW"  # Ex Works
    FCA = "FCA"  # Free Carrier
    CPT = "CPT"  # Carriage Paid To
    CIP = "CIP"  # Carriage and Insurance Paid To
    DAP = "DAP"  # Delivered at Place
    DPU = "DPU"  # Delivered at Place Unloaded
    DDP = "DDP"  # Delivered Duty Paid
    FAS = "FAS"  # Free Alongside Ship (sea only)
    FOB = "FOB"  # Free on Board (sea only)
    CFR = "CFR"  # Cost and Freight (sea only)
    CIF = "CIF"  # Cost, Insurance and Freight (sea only)


class ShipmentMethod(str, Enum):
    """How goods from a supplier are normally shipped."""
    AIR = "air"
    SEA = "sea"


class SupplierPaymentMethodType(str, Enum):
    """A supplier's standing/preferred payment method — master data on the
    supplier record (how they're set up to be paid), not a one-off
    transaction payment method. Matches standard ERP vendor-master payment
    method options (SAP, Oracle NetSuite, MS Dynamics)."""
    CASH = "cash"
    CHEQUE = "cheque"
    BANK_TRANSFER = "bank_transfer"
    DIRECT_DEBIT = "direct_debit"
    LETTER_OF_CREDIT = "letter_of_credit"
    CREDIT_CARD = "credit_card"
    DIGITAL_WALLET = "digital_wallet"


class BOMStatus(str, Enum):
    """Bill of materials lifecycle: only an active BOM can be used on a production order."""
    DRAFT = "draft"
    ACTIVE = "active"
    ARCHIVED = "archived"


class ProductionOrderStatus(str, Enum):
    """Production (manufacturing) order lifecycle, the common shape of Odoo / ERPNext /
    Business Central / SAP B1: materials can be issued and output recorded only once the
    order is released; closing settles the WIP balance to the variance account."""
    DRAFT = "draft"
    RELEASED = "released"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    CLOSED = "closed"
    CANCELLED = "cancelled"


class MaterialIssueMethod(str, Enum):
    """MANUAL: issued to the order by a material issue. BACKFLUSH: consumed automatically
    in proportion to the output recorded."""
    MANUAL = "manual"
    BACKFLUSH = "backflush"
