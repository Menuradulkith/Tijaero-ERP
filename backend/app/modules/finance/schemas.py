from typing import Annotated
from pydantic import BeforeValidator, StringConstraints
from pydantic import BaseModel, Field, field_validator, model_validator
from datetime import date, datetime, timedelta
from typing import Optional, List
from decimal import Decimal

from app.common.base_schemas import TijaeroBaseSchema
from app.core.money import MoneyIn, PositiveMoneyIn

# Create/update (input) models cap money at MAX_MONEY and reject NaN/Infinity;
# the *Base and response models stay lenient so legacy rows still serialise.
from app.common.enums import DocumentStatus, PaymentStatus, ExpenseStatus
from app.common.site import MAIN_SITE


def _blank_to_none(v):
    if isinstance(v, str):
        return v.strip() or None
    return v


def OptText(n: int):
    """Optional input text: trimmed, blank -> None, at most n characters."""
    return Annotated[Optional[Annotated[str, StringConstraints(max_length=n)]], BeforeValidator(_blank_to_none)]


# Optional, but when sent it must hold more than spaces.
NonBlankName = Optional[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]]

class BankDepositBase(BaseModel):
    deposits_amount: Decimal
    remarks: Optional[str] = None
    branch_code: str = MAIN_SITE
    bank_name: Optional[str] = None
    payment_for: Optional[str] = None
    invoice_no: Optional[str] = None

class BankDepositCreate(BankDepositBase):
    deposits_amount: PositiveMoneyIn
    user_id: Optional[int] = None
    remarks: OptText(1000) = None
    bank_name: OptText(20) = None
    payment_for: OptText(500) = None
    invoice_no: OptText(200) = None

class BankDeposit(BankDepositBase, TijaeroBaseSchema):
    id: int
    created_date: datetime
    user_id: Optional[int] = None
    verified: bool = False
    returned: Optional[bool] = None
    status: str = DocumentStatus.PENDING
    confirmed_by: Optional[int] = None
    confirmed_date: Optional[datetime] = None

class CardPaymentBase(BaseModel):
    card_type: str
    amount: Decimal
    remark: Optional[str] = None
    ref_number: Optional[str] = None
    invoice_no: Optional[str] = None
    deposited: bool = False

class CardPaymentCreate(CardPaymentBase):
    amount: PositiveMoneyIn

class CardPayment(CardPaymentBase, TijaeroBaseSchema):
    id: int
    date_time: datetime

CHEQUE_DATE_WINDOW_DAYS = 366


class ChequePaymentBase(BaseModel):
    cheque_number: str
    branch_code: str = MAIN_SITE
    from_party: str = Field(alias="from")
    bank: str
    amount: Decimal
    cheque_date: date
    deposit_date: date
    remark: Optional[str] = None
    payment_for: Optional[str] = None
    invoice_no: Optional[str] = None

class ChequePaymentCreate(ChequePaymentBase):
    amount: PositiveMoneyIn
    cheque_number: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50)]
    from_party: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50)] = Field(alias="from")
    bank: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=20)]
    remark: OptText(255) = None
    payment_for: OptText(500) = None
    invoice_no: OptText(200) = None

    @field_validator("cheque_date", "deposit_date")
    @classmethod
    def _date_window(cls, v, info):
        # Post-dated cheques are normal, but a cheque is stale long before a year has passed.
        today = date.today()
        if v < today - timedelta(days=CHEQUE_DATE_WINDOW_DAYS) or v > today + timedelta(days=CHEQUE_DATE_WINDOW_DAYS):
            label = "Cheque date" if info.field_name == "cheque_date" else "Deposit date"
            raise ValueError(f"{label} must be within one year of today")
        return v

class ChequePayment(ChequePaymentBase, TijaeroBaseSchema):
    id: int
    # Cheque register: received -> deposited -> cleared | bounced
    status: Optional[str] = "received"
    status_date: Optional[date] = None
    bounce_reason: Optional[str] = None
    bounce_journal_entry_id: Optional[int] = None

class CustomerAdvancePaymentBase(BaseModel):
    customer_id: int
    payment_method: str
    branch_code: str = MAIN_SITE
    payment_amount: Decimal
    remarks: Optional[str] = None
    cheque_date: date
    quote_id: Optional[int] = None

class CustomerAdvancePaymentCreate(CustomerAdvancePaymentBase):
    payment_amount: PositiveMoneyIn

class CustomerAdvancePayment(CustomerAdvancePaymentBase, TijaeroBaseSchema):
    id: int
    advance_payments_no: str
    created_date: date
    active: bool
    applied_amount: Decimal = Decimal("0")
    remaining_amount: Decimal = Decimal("0")
    is_fully_applied: bool = False

class CustomerCreditNoteBase(BaseModel):
    customer_id: int
    amount: Decimal
    remark: str
    invoice_no: Optional[str] = None

class CustomerCreditNoteCreate(CustomerCreditNoteBase):
    amount: PositiveMoneyIn
    # Why the customer is owed money: required, so the credit can be audited.
    remark: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]

class CustomerCreditNote(CustomerCreditNoteBase, TijaeroBaseSchema):
    id: int
    date: datetime

# The old "expense method" only ever mirrored the category (reports group by it);
# it is now always derived from the category so the two can't disagree.
_CATEGORY_TO_EXPENSES_METHOD = {
    "meal_expenses": "meal_expenses",
    "salary_expenses": "salary_expenses",
    "utilities": "utilities_expenses",
    "travel_transportation": "travel_expenses",
    "commissions": "commissions",
}


def expenses_method_for_category(category: Optional[str]) -> str:
    return _CATEGORY_TO_EXPENSES_METHOD.get((category or "").strip(), "other_expenses")


class ExpenseBase(BaseModel):
    expenses_no: Optional[str] = None
    expense_type: str = "operational"
    expense_category: str
    expenses_method: Optional[str] = None
    expense_amount: Decimal
    expense_date: Optional[date] = None
    vendor_name: Optional[str] = None
    description: Optional[str] = None
    receipt_number: Optional[str] = None
    receipt_image: Optional[str] = None
    invoice_attachment: Optional[str] = None
    remarks: Optional[str] = None
    bill_reference: Optional[str] = None
    branch_code: str = MAIN_SITE
    account_code: Optional[str] = None
    cost_center: Optional[str] = None

class ExpenseCreate(ExpenseBase):
    expense_amount: PositiveMoneyIn
    vendor_name: NonBlankName = None
    description: OptText(2000) = None
    receipt_number: OptText(200) = None
    remarks: OptText(2000) = None
    bill_reference: OptText(200) = None

    @model_validator(mode="after")
    def _derive_method(self):
        self.expenses_method = expenses_method_for_category(self.expense_category)
        return self

class ExpenseUpdate(BaseModel):
    expense_type: Optional[str] = None
    expense_category: Optional[str] = None
    expenses_method: Optional[str] = None
    expense_amount: Optional[PositiveMoneyIn] = None
    expense_date: Optional[date] = None
    vendor_name: NonBlankName = None
    description: OptText(2000) = None
    receipt_number: OptText(200) = None
    receipt_image: Optional[str] = None
    invoice_attachment: Optional[str] = None
    remarks: OptText(2000) = None
    bill_reference: OptText(200) = None
    account_code: Optional[str] = None
    cost_center: Optional[str] = None

    @model_validator(mode="after")
    def _derive_method(self):
        # Only the category sets the method; a change of category moves it too.
        self.expenses_method = (
            expenses_method_for_category(self.expense_category) if self.expense_category else None
        )
        return self

class Expense(ExpenseBase, TijaeroBaseSchema):
    id: int
    status: str = ExpenseStatus.PENDING
    submitted_by: Optional[int] = None
    submitted_by_name: Optional[str] = None
    approved_by: Optional[int] = None
    # Whoever approved, or rejected, the expense (approved_by holds either).
    approved_by_name: Optional[str] = None
    approved_date: Optional[datetime] = None
    rejection_reason: Optional[str] = None
    payment_status: Optional[str] = None
    payment_date: Optional[date] = None
    payment_method: Optional[str] = None
    payment_reference: Optional[str] = None
    created_date: date
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    # Set on the single-expense read: True when the payment's journal is in the
    # ledger, so the screen does not offer "Record in Accounting" again.
    posted_to_accounts: Optional[bool] = None

class ExpenseApproval(BaseModel):
    remarks: Optional[str] = None

class ExpenseReject(BaseModel):
    rejection_reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]

class ExpensePayment(BaseModel):
    payment_method: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50)]
    payment_reference: OptText(200) = None
    payment_date: Optional[date] = None
    remarks: Optional[str] = None
    # The registered bank account the money left from (bank transfer / cheque).
    bank_account_id: Optional[int] = None

    @model_validator(mode="after")
    def _reference_required(self):
        method = self.payment_method.lower().replace(" ", "_")
        if method in ("bank_transfer", "cheque") and not self.payment_reference:
            raise ValueError("Payment reference is required for bank transfer and cheque payments")
        return self

class ExpenseRecord(BaseModel):
    account_code: str
    cost_center: Optional[str] = None
    remarks: Optional[str] = None

class CustomerCreditsSettleTransactionBase(BaseModel):
    payment_method: str
    cheque_date: date
    payment_amount: Decimal
    payment_method_number: Optional[str] = None
    remarks: Optional[str] = None
    invoice_id: int

class CustomerCreditsSettleTransactionCreate(CustomerCreditsSettleTransactionBase):
    payment_amount: PositiveMoneyIn

class CustomerCreditsSettleTransaction(CustomerCreditsSettleTransactionBase, TijaeroBaseSchema):
    id: int
    created_date: datetime
    customer_credit_settle_id: int

class CustomerCreditsSettleBase(BaseModel):
    customer_id: int
    branch_code: str = MAIN_SITE

class CustomerCreditsSettleCreate(CustomerCreditsSettleBase):
    transactions: List[CustomerCreditsSettleTransactionCreate]

class CustomerCreditsSettle(CustomerCreditsSettleBase, TijaeroBaseSchema):
    id: int
    customer_credits_settle_no: str
    created_date: datetime

class CustomerCreditsSettleWithTransactions(CustomerCreditsSettle):
    transactions: List[CustomerCreditsSettleTransaction] = []

class SupplierCreditsSettleTransactionBase(BaseModel):
    payment_method: str
    cheque_date: date
    payment_amount: Decimal
    payment_method_number: Optional[str] = None
    remarks: Optional[str] = None
    good_received_id: int

class SupplierCreditsSettleTransactionCreate(SupplierCreditsSettleTransactionBase):
    payment_amount: PositiveMoneyIn

class SupplierCreditsSettleTransaction(SupplierCreditsSettleTransactionBase, TijaeroBaseSchema):
    id: int
    created_date: datetime
    supplier_credit_settle_id: Optional[int] = None

class ExpenseListFilter(BaseModel):
    branch_code: Optional[str] = None
    branch_codes: Optional[List[str]] = None  # user-scoped branch list
    status: Optional[str] = None
    expense_category: Optional[str] = None
    payment_status: Optional[str] = None
    search: Optional[str] = None
    date_from: Optional[date] = None
    date_to: Optional[date] = None
    skip: int = 0
    limit: int = 100

class PaymentListFilter(BaseModel):
    branch_code: Optional[str] = None
    branch_codes: Optional[List[str]] = None  # user-scoped branch list
    date_from: Optional[date] = None
    date_to: Optional[date] = None
    verified: Optional[bool] = None
    skip: int = 0
    limit: int = 100


# =============================================================================
# CASHBOOK SCHEMAS
# =============================================================================

class CashbookEntryType(str):
    """Transaction type for cashbook entries"""
    INVOICE_RECEIPT = "invoice_receipt"
    CUSTOMER_CREDIT_SETTLE = "customer_credit_settle"
    CUSTOMER_ADVANCE = "customer_advance"
    SUPPLIER_PAYMENT = "supplier_payment"
    EXPENSE = "expense"
    BANK_DEPOSIT = "bank_deposit"
    VOUCHER_SALE = "voucher_sale"  # Gift voucher sold to customer
    ADJUSTMENT = "adjustment"


class CashbookEntry(TijaeroBaseSchema):
    """Single cashbook transaction entry"""
    id: int
    entry_type: str  # CashbookEntryType value
    transaction_date: datetime
    reference_no: str
    description: str
    party_name: Optional[str] = None
    payment_method: Optional[str] = None
    money_in: Decimal = Decimal("0")
    money_out: Decimal = Decimal("0")
    running_balance: Decimal = Decimal("0")  # Cumulative balance after this transaction
    branch_code: Optional[str] = None
    source_table: str  # Table name for drill-down
    source_id: int  # Record ID for drill-down


class CashbookFilter(BaseModel):
    """Filter criteria for cashbook query"""
    branch_code: Optional[str] = None
    branch_codes: Optional[List[str]] = None  # user-scoped branch list
    date_from: Optional[date] = None
    date_to: Optional[date] = None
    entry_type: Optional[str] = None  # Filter by specific entry type
    payment_method: Optional[str] = None


class CashbookSummary(BaseModel):
    """Summary statistics for cashbook report"""
    total_money_in: Decimal = Decimal("0")
    total_money_out: Decimal = Decimal("0")
    net_movement: Decimal = Decimal("0")
    opening_balance: Decimal = Decimal("0")
    closing_balance: Decimal = Decimal("0")
    # The same balance split into cash in hand (cash + cheques not yet banked)
    # and bank (everything else); a bank deposit moves money from one to the other.
    cash_opening_balance: Decimal = Decimal("0")
    cash_closing_balance: Decimal = Decimal("0")
    bank_opening_balance: Decimal = Decimal("0")
    bank_closing_balance: Decimal = Decimal("0")

    # Breakdown by type - amounts
    invoice_receipts: Decimal = Decimal("0")
    customer_credit_settlements: Decimal = Decimal("0")
    customer_advances: Decimal = Decimal("0")
    voucher_sales: Decimal = Decimal("0")  # Gift voucher sales
    supplier_payments: Decimal = Decimal("0")
    supplier_advances_out: Decimal = Decimal("0")
    purchase_returns_in: Decimal = Decimal("0")
    expenses: Decimal = Decimal("0")
    bank_deposits: Decimal = Decimal("0")
    
    # Breakdown by type - counts
    invoice_receipts_count: int = 0
    customer_credit_settlements_count: int = 0
    customer_advances_count: int = 0
    voucher_sales_count: int = 0  # Gift voucher sales count
    supplier_payments_count: int = 0
    supplier_advances_out_count: int = 0
    purchase_returns_in_count: int = 0
    expenses_count: int = 0
    bank_deposits_count: int = 0


class CashbookReport(BaseModel):
    """Complete cashbook report with entries and summary"""
    entries: List[CashbookEntry]
    summary: CashbookSummary
    date_from: Optional[date] = None
    date_to: Optional[date] = None
    branch_code: Optional[str] = None
    entry_count: int = 0


# =============================================================================
# PETTY CASH FUND SCHEMAS (Scenario 25)
# =============================================================================

class PettyCashFundCreate(BaseModel):
    """Open a new petty cash fund"""
    opening_balance: PositiveMoneyIn
    branch_code: str = MAIN_SITE
    opened_by: Optional[int] = None
    remarks: Optional[str] = None

class PettyCashFundResponse(TijaeroBaseSchema):
    id: int
    petty_cash_no: str
    opening_balance: Decimal
    current_balance: Decimal
    closing_balance: Optional[Decimal] = None
    branch_code: str = MAIN_SITE
    opened_by: Optional[int] = None
    opened_date: date
    status: str
    closed_by: Optional[int] = None
    closed_date: Optional[date] = None
    remarks: Optional[str] = None
    created_date: datetime

class PettyCashFundWithTransactions(PettyCashFundResponse):
    transactions: List["PettyCashTransactionResponse"] = []


# Petty Cash Transaction Schemas
class PettyCashExpenseCreate(BaseModel):
    """Record a petty cash expense"""
    petty_cash_id: int
    amount: PositiveMoneyIn
    expense_type: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    recipient_name: Optional[str] = None
    purpose: Optional[str] = None
    receipt_number: Optional[str] = None
    description: Optional[str] = None
    transaction_date: Optional[date] = None
    recorded_by: Optional[int] = None
    remarks: Optional[str] = None

class PettyCashReplenishCreate(BaseModel):
    """Replenish a petty cash fund"""
    petty_cash_id: int
    amount: PositiveMoneyIn
    approved_by: Optional[int] = None
    description: Optional[str] = None
    transaction_date: Optional[date] = None
    recorded_by: Optional[int] = None
    remarks: Optional[str] = None

class PettyCashTransactionResponse(TijaeroBaseSchema):
    id: int
    transaction_no: str
    petty_cash_id: int
    transaction_type: str
    amount: Decimal
    balance_after: Decimal
    expense_type: Optional[str] = None
    recipient_name: Optional[str] = None
    purpose: Optional[str] = None
    receipt_number: Optional[str] = None
    approved_by: Optional[int] = None
    description: Optional[str] = None
    transaction_date: date
    recorded_by: Optional[int] = None
    branch_code: str = MAIN_SITE
    remarks: Optional[str] = None
    created_date: datetime


class PettyCashReconcileRequest(BaseModel):
    """Close/Reconcile a petty cash fund"""
    physical_cash_count: MoneyIn
    closed_by: Optional[int] = None
    remarks: Optional[str] = None

class PettyCashReconcileResponse(BaseModel):
    fund: PettyCashFundResponse
    expected_balance: Decimal
    physical_cash_count: Decimal
    discrepancy: Decimal
    has_discrepancy: bool
    message: str


class PettyCashListFilter(BaseModel):
    branch_code: Optional[str] = None
    branch_codes: Optional[List[str]] = None  # user-scoped branch list
    status: Optional[str] = None  # active, closed
    date_from: Optional[date] = None
    date_to: Optional[date] = None
    skip: int = 0
    limit: int = 100


class PettyCashSummary(BaseModel):
    """Summary of a petty cash fund"""
    fund_id: int
    petty_cash_no: str
    branch_code: str = MAIN_SITE
    status: str
    opening_balance: Decimal
    current_balance: Decimal
    total_expenses: Decimal
    total_replenishments: Decimal
    expense_count: int
    replenishment_count: int
    last_transaction_date: Optional[date] = None


# =============================================================================
# CREDIT PAYMENT SCHEMAS
# =============================================================================

class CreditPaymentBase(BaseModel):
    customer_id: Optional[int] = None
    amount: Optional[Decimal] = None
    credit_terms: Optional[str] = None
    due_date: Optional[date] = None
    status: Optional[str] = "pending"

class CreditPaymentCreate(CreditPaymentBase):
    amount: Optional[MoneyIn] = None

class CreditPaymentUpdate(BaseModel):
    status: Optional[str] = None
    credit_terms: Optional[str] = None
    due_date: Optional[date] = None
    amount: Optional[MoneyIn] = None

class CreditPaymentResponse(CreditPaymentBase, TijaeroBaseSchema):
    id: int
    customer_name: Optional[str] = None
    invoice_no: Optional[str] = None
    created_date: Optional[datetime] = None


# =============================================================================
# CASH PAYMENT SCHEMAS
# =============================================================================

class CashPaymentResponse(TijaeroBaseSchema):
    id: int
    invoice_no: str
    branch_code: str = MAIN_SITE
    amount: Decimal
    customer_id: int
    customer_name: Optional[str] = None
    created_date: date
    created_date_time: datetime
    remarks: Optional[str] = None
    created_by: Optional[int] = None


# Forward reference resolution
PettyCashFundWithTransactions.model_rebuild()
