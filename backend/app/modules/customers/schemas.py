import re
from pydantic import BaseModel, BeforeValidator, EmailStr, Field, StringConstraints, model_validator, field_validator
from app.common.validators import normalize_phone_number
from typing import Annotated, Generic, Literal, Optional, List, TypeVar
from datetime import datetime, date
from decimal import Decimal

from app.common.base_schemas import TijaeroBaseSchema, VersionedSchema
from app.modules.customers.enums import CustomerAddressType, CustomerType, CustomerCategory, CustomerAccountingGroup
from app.common.enums import Incoterm, ShipmentMethod, SupplierTaxArea as TaxArea
from app.core.money import MAX_MONEY, MoneyIn, PositiveMoneyIn
from app.common.site import MAIN_SITE


# ---- input hygiene ----------------------------------------------------------
# Every text column has a length limit, so an over-long value is a 422 with a
# field message instead of a database error (500). Text is trimmed; optional
# text/date/number that arrives blank ("" from an untouched form field)
# becomes None; an explicit null on a required field is a 422.
INT4_MAX = 2_147_483_647
T = TypeVar("T")


class Page(BaseModel, Generic[T]):
    """One page of a server-side paged list; total is the filtered row count across all pages."""
    items: List[T]
    total: int
    page: int
    size: int
    pages: int


def _blank_to_none(v):
    if isinstance(v, str):
        v = v.strip()
        return v or None
    return v


def ReqStr(n: int):
    return Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=n)]


def OptStr(n: int, pattern: Optional[str] = None):
    return Annotated[
        Optional[Annotated[str, StringConstraints(max_length=n, pattern=pattern)]],
        BeforeValidator(_blank_to_none),
    ]


_EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
GENDERS = {"m", "f", "u", "other", "male", "female"}
CIVIL_STATUSES = {"single", "married", "separated", "divorced", "widowed", "other"}
# Same choices as the customer form's Title select (TITLE_CHOICES).
TITLES = ("mr", "mrs", "miss", "dr")


def _swift(v, label):
    if v is None or not str(v).strip():
        return None
    v = str(v).strip().replace(" ", "").upper()
    if not re.fullmatch(r"[A-Z0-9]{8}([A-Z0-9]{3})?", v):
        raise ValueError(f"{label} SWIFT/BIC code must be 8 or 11 letters/digits")
    return v


def _check_email(v):
    if v is not None and not _EMAIL_RE.match(v):
        raise ValueError("Enter a valid email address")
    return v


def _check_birthdate(v):
    if v is not None and (v > date.today() or v.year < 1900):
        raise ValueError("Birthdate is not valid")
    return v


def _currency(v):
    if v is None:
        return None
    v = str(v).strip().upper()
    if not v:
        return None
    if not re.fullmatch(r"[A-Z]{3}", v):
        raise ValueError("Currency must be a 3-letter code, e.g. LKR")
    return v


def _reject_null(*names):
    def check(cls, values):
        if isinstance(values, dict):
            for n in names:
                if n in values and values[n] is None:
                    raise ValueError(f"{n} cannot be null")
        return values
    return model_validator(mode="before")(classmethod(check))


# Person-only fields that an individual must supply but a business need not.
_INDIVIDUAL_REQUIRED = ("title", "gender", "civil_status", "no_of_kids", "mobile_contact_number")

# Fields of the general contact person; none is required, but details need a name to belong to.
CONTACT_PERSON_FIELDS = tuple(f"contact_person_{f}" for f in ("title", "name", "designation", "phone", "email"))


class CustomerBase(BaseModel):
    # Response-side fields only (Customer): no input constraints here, so a legacy
    # row never 500s a list. Input rules live in _CustomerInput/CustomerCreate/Update.
    customer_type: CustomerType = Field(default=CustomerType.INDIVIDUAL, description="individual or business")
    customer_name: str = Field(..., description="Customer name (primary contact for a business)")
    title: Optional[str] = Field(None, description="Title (Mr/Ms/Mrs); required for individuals")
    email: Optional[str] = Field(None, description="Customer email address")
    mobile_contact_number: Optional[str] = Field(None, description="Mobile contact number; required for individuals")
    extra_contact_numbers: List[str] = Field(default_factory=list, description="More contact numbers of the customer")
    contact_person_title: Optional[str] = Field(None, description="General contact person at the customer")
    contact_person_name: Optional[str] = None
    contact_person_designation: Optional[str] = None
    contact_person_phone: Optional[str] = None
    contact_person_email: Optional[str] = None
    company_name: Optional[str] = Field(None, description="Company name; required for businesses")
    tax_registration_number: Optional[str] = Field(None, description="Tax registration number")
    vat_registration_number: Optional[str] = Field(None, description="VAT registration number; needed to submit for approval")
    tax_area: Optional[str] = Field(None, description="Tax treatment; needed to submit for approval")
    accounting_group: Optional[str] = Field(None, description="Receivables group; needed to submit for approval")
    customer_category: Optional[str] = Field("customer", description="customer / prospect / end_customer")
    company_registration_number: Optional[str] = Field(None, description="Company registration number")
    occupation: Optional[str] = Field(None, description="Occupation")
    gender: Optional[str] = Field(None, description="Gender; required for individuals")
    civil_status: Optional[str] = Field(None, description="Civil status; required for individuals")
    no_of_kids: Optional[str] = Field(None, description="Number of kids; required for individuals")
    birthdate: Optional[date] = Field(None, description="Birth date")
    id_card_number: Optional[str] = Field(None, description="ID card number")
    passport_no: Optional[str] = Field(None, description="Passport number")
    bank_details: Optional[str] = Field(None, description="Bank details")
    bank_account_name: Optional[str] = Field(None, description="Bank account name; required on create")
    bank_name: Optional[str] = Field(None, description="Bank name; required on create")
    bank_account_no: Optional[str] = Field(None, description="Bank account number; required on create")
    bank_branch: Optional[str] = Field(None)
    bank_branch_code: Optional[str] = Field(None)
    bank_swift_code: Optional[str] = Field(None)
    correspondent_bank_name: Optional[str] = Field(None)
    correspondent_bank_location: Optional[str] = Field(None)
    correspondent_bank_swift_code: Optional[str] = Field(None)
    correspondent_bank_iban: Optional[str] = Field(None)
    name_in_cheque_card: Optional[str] = Field(None, description="Name in cheque/card")
    credit_days: int = Field(default=0, description="Credit days")

    max_credit_limit: int = Field(default=0, description="Maximum credit limit")
    left_credit_amount: Optional[int] = Field(None, description="Left credit amount")
    initial_credit_amount: Optional[int] = Field(None, description="Initial credit amount")
    active: bool = Field(default=True, description="Is active")
    agent_user_id: Optional[int] = Field(None, description="The sales user who looks after this customer")
    incoterm: Optional[str] = Field(None, description="Incoterms 2020 code")
    shipment_method: Optional[str] = Field(None, description="sea or air")
    shipping_agent_id: Optional[int] = Field(None, description="The freight company used for this customer")
    country_id: Optional[int] = Field(None, description="Country ID")
    default_currency: Optional[str] = Field(None, description="Currency code (ISO 4217)")

class CustomerContactPerson(TijaeroBaseSchema):
    title: Optional[str] = None
    full_name: str
    designation: Optional[str] = None
    email: Optional[str] = None  # lenient on read; validated on input
    phone: Optional[str] = None


class CustomerAddress(TijaeroBaseSchema):
    address_type: CustomerAddressType
    is_primary: bool = False
    address_line1: Optional[str] = None
    address_line2: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    postal_code: Optional[str] = None
    country_id: Optional[int] = None
    contact: Optional[CustomerContactPerson] = None


class ShippingAgent(TijaeroBaseSchema):
    id: int
    name: str
    company: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None
    address: Optional[str] = None


class CustomerContactPersonInput(BaseModel):
    _v_phone = field_validator("phone", mode="before")(normalize_phone_number)
    title: ReqStr(30)
    full_name: ReqStr(255)
    designation: OptStr(255) = None
    email: OptStr(75) = None
    phone: Optional[str] = Field(None, max_length=20)

    @field_validator("email")
    @classmethod
    def _email_ok(cls, v):
        return _check_email(v)

    @model_validator(mode="after")
    def check_phone(self):
        if not (self.phone or "").strip():
            raise ValueError("Contact No is required")
        return self


class CustomerAddressInput(BaseModel):
    """One address with the person to contact there."""
    address_type: CustomerAddressType
    is_primary: bool = False
    address_line1: OptStr(1000) = None
    address_line2: OptStr(255) = None
    city: OptStr(120) = None
    state: OptStr(120) = None
    postal_code: OptStr(20) = None
    country_id: Optional[int] = Field(None, ge=1, le=INT4_MAX)
    contact: Optional[CustomerContactPersonInput] = None


class ShippingAgentInput(BaseModel):
    """A new shipping agent, or (with `id`) corrected details of the one this customer already has."""
    _v_phone = field_validator("phone", mode="before")(normalize_phone_number)
    id: Optional[int] = Field(None, ge=1, le=INT4_MAX)
    name: ReqStr(255)
    company: OptStr(255) = None
    phone: Optional[str] = Field(None, max_length=20)
    email: OptStr(75) = None
    address: OptStr(1000) = None

    @field_validator("email")
    @classmethod
    def _email_ok(cls, v):
        return _check_email(v)


class CustomerAgent(BaseModel):
    """A user who can be picked as a customer's agent."""
    id: int
    name: str


class _CustomerInput(BaseModel):
    """Fields shared by create and update (all optional here; create adds the required ones).
    The credit balances (left_/initial_credit_amount) are NOT accepted: they are
    derived from max_credit_limit and the customer's documents."""
    _v_phone = field_validator("mobile_contact_number", "contact_person_phone", mode="before")(normalize_phone_number)

    title: OptStr(30) = None
    email: OptStr(75) = None
    mobile_contact_number: Optional[str] = Field(None, max_length=20)
    extra_contact_numbers: List[Annotated[str, StringConstraints(max_length=20)]] = Field(default_factory=list, max_length=20)
    contact_person_title: OptStr(30) = None
    contact_person_name: OptStr(255) = None
    contact_person_designation: OptStr(255) = None
    contact_person_phone: Optional[str] = Field(None, max_length=20)
    contact_person_email: OptStr(75) = None
    company_name: OptStr(255) = None
    tax_registration_number: OptStr(50) = None
    vat_registration_number: OptStr(50) = None
    tax_area: Optional[TaxArea] = None
    accounting_group: Optional[CustomerAccountingGroup] = None
    customer_category: Optional[CustomerCategory] = None
    company_registration_number: OptStr(50) = None
    occupation: OptStr(255) = None
    gender: OptStr(30) = None
    civil_status: OptStr(30) = None
    no_of_kids: OptStr(2, pattern=r"^\d{1,2}$") = None
    birthdate: Annotated[Optional[date], BeforeValidator(_blank_to_none)] = None
    id_card_number: OptStr(12, pattern=r"^[A-Za-z0-9-]{4,12}$") = None
    passport_no: OptStr(50, pattern=r"^[A-Za-z0-9-]{4,50}$") = None
    bank_details: OptStr(1000) = None
    bank_account_name: OptStr(255) = None
    bank_name: OptStr(255) = None
    bank_account_no: OptStr(50) = None
    bank_branch: OptStr(255) = None
    bank_branch_code: OptStr(30) = None
    bank_swift_code: OptStr(20) = None
    correspondent_bank_name: OptStr(255) = None
    correspondent_bank_location: OptStr(255) = None
    correspondent_bank_swift_code: OptStr(20) = None
    correspondent_bank_iban: OptStr(34) = None
    name_in_cheque_card: OptStr(255) = None
    country_id: Optional[int] = Field(None, ge=1, le=INT4_MAX)
    default_currency: Optional[str] = None
    agent_user_id: Optional[int] = Field(None, ge=1, le=INT4_MAX)
    incoterm: Annotated[Optional[Incoterm], BeforeValidator(_blank_to_none)] = None
    shipment_method: Annotated[Optional[ShipmentMethod], BeforeValidator(_blank_to_none)] = None
    shipping_agent_id: Optional[int] = Field(None, ge=1, le=INT4_MAX, description="Pick an existing shipping agent")
    shipping_agent: Optional[ShippingAgentInput] = Field(None, description="Or enter one; not together with shipping_agent_id")
    # The whole list: an address type that is left out is removed.
    addresses: Optional[List[CustomerAddressInput]] = None

    _v_cur = field_validator("default_currency", mode="before")(_currency)

    @field_validator("addresses")
    @classmethod
    def _one_address_per_type(cls, v):
        kinds = [a.address_type for a in v or []]
        if len(kinds) != len(set(kinds)):
            raise ValueError("A customer can have only one address of each type")
        if sum(a.is_primary for a in v or []) > 1:
            raise ValueError("Only one address can be the primary address")
        return v

    @field_validator("extra_contact_numbers", mode="before")
    @classmethod
    def _v_extra_numbers(cls, v):
        return [n for n in map(normalize_phone_number, v) if n] if isinstance(v, list) else v

    @model_validator(mode="after")
    def _one_way_to_give_a_shipping_agent(self):
        if self.shipping_agent and self.shipping_agent_id:
            raise ValueError("Pick an existing shipping agent or enter a new one, not both")
        return self

    @field_validator("bank_swift_code", mode="before")
    @classmethod
    def _v_swift(cls, v):
        return _swift(v, "Bank")

    @field_validator("correspondent_bank_swift_code", mode="before")
    @classmethod
    def _v_corr_swift(cls, v):
        return _swift(v, "Correspondent")

    @field_validator("title", mode="before")
    @classmethod
    def _v_title(cls, v):
        if v is None or not str(v).strip():
            return None
        v = str(v).strip().rstrip(".").lower()
        if v not in TITLES:
            raise ValueError("Title must be one of: Mr, Mrs, Miss, Dr")
        return v

    @field_validator("correspondent_bank_iban", mode="before")
    @classmethod
    def _v_corr_iban(cls, v):
        if v is None or not str(v).strip():
            return None
        v = str(v).replace(" ", "").upper()
        # ISO 13616: 2-letter country, 2 check digits, up to 30 letters/digits.
        if not re.fullmatch(r"[A-Z]{2}[0-9]{2}[A-Z0-9]{11,30}", v):
            raise ValueError("Correspondent IBAN must be a 2-letter country code, 2 check digits and the account number (15-34 characters)")
        return v

    @field_validator("email", "contact_person_email")
    @classmethod
    def _email_ok(cls, v):
        return _check_email(v)

    @field_validator("birthdate")
    @classmethod
    def _birthdate_ok(cls, v):
        return _check_birthdate(v)

    @field_validator("gender")
    @classmethod
    def _gender_ok(cls, v):
        if v is not None and v.lower() not in GENDERS:
            raise ValueError("Gender must be one of: m (male), f (female), u (unspecified)")
        return v.lower() if v else v

    @field_validator("civil_status")
    @classmethod
    def _civil_ok(cls, v):
        if v is not None and v.lower() not in CIVIL_STATUSES:
            raise ValueError("Civil status must be one of: " + ", ".join(sorted(CIVIL_STATUSES)))
        return v.lower() if v else v


class CustomerCreate(_CustomerInput):
    customer_type: CustomerType = Field(default=CustomerType.INDIVIDUAL, description="individual or business")
    customer_name: ReqStr(255) = Field(..., description="Customer name (primary contact for a business)")
    credit_days: int = Field(default=0, ge=0, le=3650)
    max_credit_limit: int = Field(default=0, ge=0, le=INT4_MAX)
    active: bool = True
    # Mandatory on a new customer. (Tax area, accounting group and VAT no are on the Payment tab: needed to submit it.)
    customer_category: CustomerCategory

    @model_validator(mode="after")
    def check_required_for_type(self):
        if self.customer_type == CustomerType.BUSINESS:
            if not (self.company_name or "").strip():
                raise ValueError("company_name is required for business customers")
            if not (self.mobile_contact_number or "").strip():
                raise ValueError("mobile_contact_number is required for business customers")
        else:
            missing = [f for f in _INDIVIDUAL_REQUIRED if not (getattr(self, f) or "").strip()]
            if missing:
                raise ValueError(f"Required for individual customers: {', '.join(missing)}")
        return self


class CustomerUpdate(_CustomerInput):
    customer_type: Optional[CustomerType] = None
    customer_name: Optional[ReqStr(255)] = None
    credit_days: Optional[int] = Field(None, ge=0, le=3650)
    max_credit_limit: Optional[int] = Field(None, ge=0, le=INT4_MAX)
    active: Optional[bool] = None
    # Optimistic concurrency: the `version` token from the Customer response.
    expected_version: Optional[str] = Field(None, max_length=64)

    _no_nulls = _reject_null("customer_name", "customer_type", "credit_days", "max_credit_limit", "active", "addresses", "extra_contact_numbers",
                             "tax_area", "accounting_group", "vat_registration_number", "customer_category")


class CustomerSubmit(BaseModel):
    expected_version: Optional[str] = Field(None, max_length=64)


class Customer(CustomerBase, TijaeroBaseSchema, VersionedSchema):
    id: int
    customer_no: str
    date_joined: datetime
    created_at: datetime
    updated_at: datetime
    created_by: Optional[int] = None
    updated_by: Optional[int] = None
    created_by_name: Optional[str] = None
    updated_by_name: Optional[str] = None
    agent_name: Optional[str] = None
    addresses: List[CustomerAddress] = []
    shipping_agent: Optional[ShippingAgent] = None
    shipping_agent_shared: bool = False  # other customers use it too: its details are not edited from here
    is_draft: bool = False
    pending_approval: bool = False
    approval_id: Optional[int] = None
    submitted_at: Optional[datetime] = None
    submitted_by_name: Optional[str] = None
    rejection_reason: Optional[str] = None
    # Tabs with required fields still empty (read only)
    missing_tabs: List[str] = []

class CustomerList(BaseModel):
    total: int
    items: list[Customer]

class CustomerAdvancePaymentsBase(BaseModel):
    advance_payments_no: Optional[str] = None
    payment_method: str
    branch_code: str = MAIN_SITE
    payment_amount: Decimal
    remarks: Optional[str] = None
    customer_id: int
    cheque_date: date
    active: bool = True

class CustomerAdvancePaymentsCreate(CustomerAdvancePaymentsBase):
    payment_amount: PositiveMoneyIn

class CustomerAdvancePaymentsUpdate(BaseModel):
    payment_method: Optional[str] = None
    branch_code: Optional[str] = None
    payment_amount: Optional[PositiveMoneyIn] = None
    remarks: Optional[str] = None
    cheque_date: Optional[date] = None
    active: Optional[bool] = None

class CustomerAdvancePayments(CustomerAdvancePaymentsBase, TijaeroBaseSchema):
    id: int
    created_date: date

class CustomerCreditNotesBase(BaseModel):
    customer_id: int
    amount: Decimal
    remark: str
    invoice_no: Optional[str] = None

class CustomerCreditNotesCreate(CustomerCreditNotesBase):
    amount: PositiveMoneyIn

class CustomerCreditNotes(CustomerCreditNotesBase, TijaeroBaseSchema):
    id: int
    date: datetime


# Customer Credits Settle Schemas
class CustomerCreditsSettleTransactionBase(BaseModel):
    payment_method: str
    cheque_date: date
    payment_amount: Decimal
    payment_method_number: Optional[str] = None
    remarks: Optional[str] = None
    invoice_id: int

class CustomerCreditsSettleTransactionCreate(CustomerCreditsSettleTransactionBase):
    payment_amount: PositiveMoneyIn
    # The remark is copied into the cashbook and approval notes, which are shorter.
    payment_method_number: Optional[str] = Field(None, max_length=100)
    remarks: Optional[str] = Field(None, max_length=500)

class CustomerCreditsSettleTransaction(CustomerCreditsSettleTransactionBase, TijaeroBaseSchema):
    id: int
    customer_credit_settle_id: int
    created_date: datetime

class CustomerCreditsSettleBase(BaseModel):
    customer_credits_settle_no: Optional[str] = None
    branch_code: str = MAIN_SITE
    customer_id: int

class CustomerCreditsSettleCreate(CustomerCreditsSettleBase):
    transactions: List[CustomerCreditsSettleTransactionCreate]

class CustomerCreditsSettleUpdate(BaseModel):
    branch_code: Optional[str] = None

class CustomerCreditsSettle(CustomerCreditsSettleBase, TijaeroBaseSchema):
    id: int
    created_date: datetime

class CustomerCreditsSettleWithTransactions(CustomerCreditsSettle):
    transactions: List[CustomerCreditsSettleTransaction] = []


# Customer Payment Report Schemas
class CustomerPaymentReportItem(BaseModel):
    id: int
    date: str
    customer_id: int
    customer_name: str
    document_no: str
    invoice_refs: str
    payment_method: str
    amount: float
    branch_code: str = MAIN_SITE
    remarks: str

    class Config:
        from_attributes = True


class CustomerPaymentReportSummary(BaseModel):
    total_amount: float
    total_count: int
    credit_settlements: float
    credit_settlements_count: int


class CustomerPaymentReport(BaseModel):
    items: List[CustomerPaymentReportItem]
    summary: CustomerPaymentReportSummary


# Outstanding Documents Schemas
class OutstandingDocumentItem(BaseModel):
    invoice_id: int
    invoice_no: str
    invoice_date: str
    customer_id: int
    customer_name: str
    credit_amount: float
    paid_amount: float
    balance_due: float
    due_date: str
    days_overdue: int
    is_overdue: bool
    branch_code: str = MAIN_SITE


class OutstandingDocumentSummary(BaseModel):
    total_documents: int = 0
    total_outstanding: float = 0
    total_overdue: float = 0
    overdue_count: int = 0


class OutstandingDocumentsReport(BaseModel):
    items: List[OutstandingDocumentItem] = []
    summary: OutstandingDocumentSummary = OutstandingDocumentSummary()


# Customer Coupon Codes Schemas
class CustomerCuponCodesBase(BaseModel):
    # Lenient: shared with the CustomerCuponCodes response. Input rules are on Create/Update.
    cupon_code: str = Field(..., description="Coupon barcode/code")
    description: Optional[str] = Field(None, description="Coupon description")
    discount_type: str = Field(default="PERCENT", description="PERCENT or AMOUNT")
    discount_value: Decimal = Field(default=0, description="Discount value")
    minimum_invoice_amount: Decimal = Field(default=0, description="Minimum invoice amount required")
    limit_by_usage: int = Field(default=1000, description="Total global usage limit")
    limit_for_customer: int = Field(default=10, description="Per customer usage limit")
    valid_until_date: date
    active: bool = Field(default=True, description="Is coupon active")
    limit_validity_product_id: Optional[int] = Field(None, description="Legacy single product ID (deprecated)")
    product_ids: Optional[List[int]] = Field(default=[], description="List of product IDs for validity restriction")
    category_ids: Optional[List[int]] = Field(default=[], description="List of category IDs for validity restriction")
    brand_ids: Optional[List[int]] = Field(default=[], description="List of brand IDs for validity restriction")

def _check_coupon_percent(discount_type, discount_value):
    if discount_type and str(discount_type).upper() == "PERCENT" and discount_value is not None and discount_value > 100:
        raise ValueError("A percentage discount must be between 0 and 100")


class CustomerCuponCodesCreate(CustomerCuponCodesBase):
    cupon_code: str = Field(..., min_length=1, max_length=50, description="Coupon barcode/code")
    description: Optional[str] = Field(None, max_length=255, description="Coupon description")
    discount_value: MoneyIn = Field(default=Decimal("0"), description="Discount value")
    minimum_invoice_amount: MoneyIn = Field(default=Decimal("0"), description="Minimum invoice amount required")
    limit_by_usage: int = Field(default=1000, ge=1, le=INT4_MAX, description="Total global usage limit")
    limit_for_customer: int = Field(default=10, ge=1, le=INT4_MAX, description="Per customer usage limit")

    @model_validator(mode="after")
    def _percent_range(self):
        _check_coupon_percent(self.discount_type, self.discount_value)
        return self

class CustomerCuponCodesUpdate(BaseModel):
    cupon_code: Optional[str] = Field(None, min_length=1, max_length=50)
    description: Optional[str] = Field(None, max_length=255)
    discount_type: Optional[str] = None
    discount_value: Optional[MoneyIn] = None
    minimum_invoice_amount: Optional[MoneyIn] = None
    limit_by_usage: Optional[int] = Field(None, ge=1, le=INT4_MAX)
    limit_for_customer: Optional[int] = Field(None, ge=1, le=INT4_MAX)
    valid_until_date: Optional[date] = None
    active: Optional[bool] = None
    limit_validity_product_id: Optional[int] = None
    product_ids: Optional[List[int]] = None
    category_ids: Optional[List[int]] = None
    brand_ids: Optional[List[int]] = None

class CustomerCuponCodes(CustomerCuponCodesBase, TijaeroBaseSchema):
    id: int
    created_date: Optional[datetime] = None
    usage_count: int = 0  # Track total usage count
    product_ids: List[int] = []  # Computed field for restricted product IDs
    category_ids: List[int] = []  # Computed field for restricted category IDs
    brand_ids: List[int] = []  # Computed field for restricted brand IDs


# Coupon Usage Schemas
class CouponUsageBase(BaseModel):
    coupon_id: int
    customer_id: int
    invoice_id: int
    discount_amount: Decimal

class CouponUsageCreate(CouponUsageBase):
    discount_amount: MoneyIn

class CouponUsage(CouponUsageBase, TijaeroBaseSchema):
    id: int
    used_date: datetime
    invoice_no: Optional[str] = None
    customer_name: Optional[str] = None


# Coupon Validation Request/Response
class LineItemForCoupon(BaseModel):
    product_id: int
    quantity: int = Field(..., ge=1, le=INT4_MAX)
    selling_price: MoneyIn

class CouponValidationRequest(BaseModel):
    coupon_code: str
    customer_id: int
    invoice_subtotal: MoneyIn
    invoice_discount_type: Optional[str] = Field(default=None, description="'percent' or 'amount'")
    invoice_discount_value: Optional[MoneyIn] = Field(default=Decimal("0"), description="Invoice discount percentage or amount")
    product_ids: Optional[List[int]] = Field(default=[], description="List of product IDs in invoice")
    category_ids: Optional[List[int]] = Field(default=[], description="List of category IDs in invoice")
    line_items: Optional[List[LineItemForCoupon]] = Field(default=[], description="Line items with quantities and prices")

class CouponValidationResponse(BaseModel):
    valid: bool
    coupon_id: Optional[int] = None
    discount_type: Optional[str] = None
    discount_value: Optional[Decimal] = None
    calculated_discount: Optional[Decimal] = None
    message: str


# Customer Gift Voucher Schemas
class CustomerGiftVoucherBase(BaseModel):
    date: date
    amount: Decimal
    barcode_no: int
    valid_period_in_months: int = 12
    purchased_invoice_no: Optional[str] = None

class CustomerGiftVoucherCreate(CustomerGiftVoucherBase):
    amount: PositiveMoneyIn

class CustomerGiftVoucherUpdate(BaseModel):
    claimed_date: Optional[datetime] = None
    claimed_invoice_no: Optional[str] = None

class CustomerGiftVoucher(CustomerGiftVoucherBase, TijaeroBaseSchema):
    id: int
    claimed_date: Optional[datetime] = None
    claimed_invoice_no: Optional[str] = None


# Customer Support Schemas
class CustomerCallLogBase(BaseModel):
    contact_person: Optional[str] = None
    comment: Optional[str] = None

class CustomerCallLogCreate(CustomerCallLogBase):
    customer_support_id: Optional[int] = None

class CustomerCallLog(CustomerCallLogBase, TijaeroBaseSchema):
    id: int
    date: datetime
    customer_support_id: Optional[int] = None

class CustomerSupportBase(BaseModel):
    job_number: str
    job_type: str
    date: date
    job_description: Optional[str] = None
    contact_person: str
    branch_code: str = MAIN_SITE
    assigned_user_id: int
    customer_id: Optional[int] = None
    invoice_id: Optional[int] = None

class CustomerSupportCreate(CustomerSupportBase):
    pass

class CustomerSupportUpdate(BaseModel):
    job_type: Optional[str] = None
    date: Optional[date] = None
    job_description: Optional[str] = None
    contact_person: Optional[str] = None
    branch_code: Optional[str] = None
    assigned_user_id: Optional[int] = None
    customer_id: Optional[int] = None
    invoice_id: Optional[int] = None

class CustomerSupport(CustomerSupportBase, TijaeroBaseSchema):
    id: int

class CustomerSupportWithCallLogs(CustomerSupport):
    call_logs: List[CustomerCallLog] = []


# =============================================================================
# Gift Voucher Schemas
# =============================================================================

_VOUCHER_CODE_RE = re.compile(r"[A-Za-z0-9._\-/]+")


def _voucher_amount_cents(v):
    """Reject sub-cent amounts (0.005 would otherwise round up to a Rs. 0.01 voucher).
    Float noise such as 10.100000000000001 is tolerated and rounded by PositiveMoneyIn."""
    if v is None or isinstance(v, bool):
        return v
    try:
        d = Decimal(str(v).strip())
    except Exception:
        return v
    if d.is_finite() and abs(d) <= MAX_MONEY and abs(d - d.quantize(Decimal("0.01"))) > Decimal("0.000001"):
        raise ValueError("Amount can have at most 2 decimal places")
    return v


class GiftVoucherBase(BaseModel):
    # Lenient: shared with the GiftVoucher response (a legacy 0.00 voucher must not 500 the list).
    barcode_no: str = Field(..., description="Voucher barcode/code")
    amount: Decimal = Field(..., description="Voucher amount")
    valid_period_in_months: int = Field(default=12, description="Validity period in months")

class GiftVoucherCreate(GiftVoucherBase):
    barcode_no: str = Field(..., min_length=1, max_length=50, description="Voucher barcode/code")
    amount: PositiveMoneyIn = Field(..., description="Voucher amount")
    valid_period_in_months: int = Field(default=12, ge=1, le=60, description="Validity period in months")
    purchased_invoice_no: Optional[str] = Field(None, max_length=200, description="Invoice number where voucher was purchased")
    # Payment details for cashbook entry
    payment_method: str = Field(default="cash", description="Payment method used to purchase voucher (cash, card, bank_transfer, cheque)")
    branch_code: Optional[str] = Field(None, description="Branch where voucher was sold")
    customer_name: Optional[str] = Field(None, description="Customer who purchased the voucher (optional for walk-in)")

    @field_validator("payment_method")
    @classmethod
    def _method(cls, v):
        # The sale is booked to Cash on Hand for "cash" and to the bank otherwise.
        v = (v or "cash").strip().lower().replace(" ", "_")
        if v not in ("cash", "card", "bank_transfer", "cheque"):
            raise ValueError("Payment method must be cash, card, bank transfer or cheque")
        return v

    @field_validator("barcode_no")
    @classmethod
    def _barcode(cls, v):
        v = v.strip()
        if not v:
            raise ValueError("Voucher code can't be blank")
        if not _VOUCHER_CODE_RE.fullmatch(v):
            raise ValueError("Voucher code may only contain letters, digits and . _ - /")
        return v

    @field_validator("amount", mode="before")
    @classmethod
    def _amount_cents(cls, v):
        return _voucher_amount_cents(v)

    @field_validator("purchased_invoice_no")
    @classmethod
    def _invoice_no(cls, v):
        return (v.strip() or None) if isinstance(v, str) else v

class GiftVoucherUpdate(BaseModel):
    amount: Optional[PositiveMoneyIn] = None
    valid_period_in_months: Optional[int] = Field(None, ge=1, le=60)
    status: Optional[str] = None
    purchased_invoice_no: Optional[str] = Field(None, max_length=200)

    @field_validator("amount", mode="before")
    @classmethod
    def _amount_cents(cls, v):
        return _voucher_amount_cents(v)

    @field_validator("purchased_invoice_no")
    @classmethod
    def _invoice_no(cls, v):
        return (v.strip() or None) if isinstance(v, str) else v

class GiftVoucher(GiftVoucherBase, TijaeroBaseSchema):
    id: int
    balance: Decimal
    date: date
    status: str
    purchased_invoice_no: Optional[str] = None
    claimed_date: Optional[datetime] = None
    claimed_invoice_no: Optional[str] = None
    created_at: Optional[datetime] = None

class VoucherUsageBase(BaseModel):
    voucher_id: int
    invoice_id: int
    amount_used: Decimal

class VoucherUsageCreate(VoucherUsageBase):
    amount_used: PositiveMoneyIn

class VoucherUsage(VoucherUsageBase, TijaeroBaseSchema):
    id: int
    used_date: datetime
    invoice_no: Optional[str] = None

class VoucherValidationRequest(BaseModel):
    barcode_no: str = Field(..., description="Voucher barcode/code to validate")
    invoice_amount_due: MoneyIn = Field(..., description="Invoice amount due")

class VoucherValidationResponse(BaseModel):
    valid: bool
    voucher_id: Optional[int] = None
    barcode_no: Optional[str] = None
    original_amount: Optional[Decimal] = None
    balance: Optional[Decimal] = None
    redeemable_amount: Optional[Decimal] = None  # min(balance, invoice_amount_due)
    expiry_date: Optional[date] = None
    message: str

class VoucherRedeemRequest(BaseModel):
    barcode_no: str = Field(..., description="Voucher barcode/code")
    invoice_id: int = Field(..., description="Invoice to apply voucher to")
    amount_to_redeem: PositiveMoneyIn = Field(..., description="Amount to redeem")

class VoucherRedeemResponse(BaseModel):
    success: bool
    voucher_id: int
    amount_redeemed: Decimal
    remaining_balance: Decimal
    message: str
