"""Schemas for manufacturing. Input schemas are strict (bounded, trimmed, blank -> None);
response schemas stay lenient."""
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, List, Literal, Optional

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints, model_validator
from app.common.site import MAIN_SITE

INT4_MAX = 2_147_483_647


def _blank_to_none(v):
    if isinstance(v, str):
        v = v.strip()
        return v or None
    return v


def ReqStr(n: int):
    return Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=n)]


def OptStr(n: int):
    return Annotated[Optional[Annotated[str, StringConstraints(max_length=n)]], BeforeValidator(_blank_to_none)]


Id = Annotated[int, Field(ge=1, le=INT4_MAX)]
OptId = Annotated[Optional[int], Field(default=None, ge=1, le=INT4_MAX)]
Qty = Annotated[int, Field(ge=1, le=1_000_000)]
Money = Annotated[Decimal, Field(ge=0, le=Decimal("999999999999"), decimal_places=2)]
Minutes = Annotated[Decimal, Field(ge=0, le=Decimal("1000000"), decimal_places=4)]

Priority = Literal["low", "normal", "high", "urgent"]
IssueMethod = Literal["manual", "backflush"]
ScrapReason = Literal["burnt", "damaged", "quality_fail", "expired", "machine_fault", "other"]
Pct = Annotated[Decimal, Field(ge=0, le=100, decimal_places=2)]

PLAN_DAYS_BACK = 365
PLAN_DAYS_AHEAD = 730


def _check_plan_window(start: Optional[date], end: Optional[date]) -> None:
    from datetime import timedelta
    from app.core import timezone as tz

    today = tz.today()
    if start is not None and start < today - timedelta(days=PLAN_DAYS_BACK):
        raise ValueError("The planned start date can be at most a year in the past")
    if end is not None and end > today + timedelta(days=PLAN_DAYS_AHEAD):
        raise ValueError("The planned end date can be at most two years ahead")
    if start is not None and end is not None and end < start:
        raise ValueError("Planned end date cannot be before the planned start date")


class _Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# Components, by-products and reorder rules are Item Catalog items; a BOM / order can make a
# product as well as an item (see _MadeIn).
PRODUCT_ID_REFUSED = "Manufacturing uses Item Catalog items: send material_id"


class _ItemIn(BaseModel):
    """An input that names an item (``material_id``); a ``product_id`` is refused (422)."""

    @model_validator(mode="before")
    @classmethod
    def _no_product_id(cls, data):
        if isinstance(data, dict) and data.get("product_id") is not None:
            raise ValueError(PRODUCT_ID_REFUSED)
        return data


class _MadeIn(BaseModel):
    """What a BOM / order makes: an item (``material_id``) or a product (``product_id``)."""
    material_id: OptId = None
    product_id: OptId = None

    @model_validator(mode="after")
    def _one_part(self):
        if bool(self.material_id) == bool(self.product_id):
            raise ValueError("Choose what to make: send either product_id or material_id")
        return self


# ═══════════════════════════ work centers ═══════════════════════════
_DefaultMinutes = Annotated[Decimal, Field(ge=0, le=Decimal("99999999"), decimal_places=2)]


class WorkCenterIn(BaseModel):
    code: ReqStr(30)
    name: ReqStr(150)
    description: OptStr(2000) = None
    branch_code: OptStr(200) = None
    capacity: int = Field(1, ge=1, le=1000)
    efficiency_pct: Decimal = Field(Decimal("100"), ge=1, le=300, decimal_places=2)
    working_hours_per_day: Decimal = Field(Decimal("8"), gt=0, le=24, decimal_places=2)
    labor_rate_per_hour: Money = Decimal("0")
    overhead_rate_per_hour: Money = Decimal("0")
    active: bool = True
    # Outside work: another company does this step (charged per unit, not by time)
    is_outside: bool = False
    supplier_id: OptId = None
    # Starting values for the operations of a BOM on this center (run time is per product, so not here)
    default_setup_minutes: Optional[_DefaultMinutes] = None
    default_move_minutes: Optional[_DefaultMinutes] = None
    default_workers: Optional[int] = Field(None, ge=1, le=1000)
    default_outside_unit_cost: Optional[Money] = None


class WorkCenterUpdate(BaseModel):
    code: Optional[ReqStr(30)] = None
    name: Optional[ReqStr(150)] = None
    description: OptStr(2000) = None
    branch_code: OptStr(200) = None
    capacity: Optional[int] = Field(None, ge=1, le=1000)
    efficiency_pct: Optional[Decimal] = Field(None, ge=1, le=300, decimal_places=2)
    working_hours_per_day: Optional[Decimal] = Field(None, gt=0, le=24, decimal_places=2)
    labor_rate_per_hour: Optional[Money] = None
    overhead_rate_per_hour: Optional[Money] = None
    active: Optional[bool] = None
    is_outside: Optional[bool] = None
    supplier_id: OptId = None
    default_setup_minutes: Optional[_DefaultMinutes] = None
    default_move_minutes: Optional[_DefaultMinutes] = None
    default_workers: Optional[int] = Field(None, ge=1, le=1000)
    default_outside_unit_cost: Optional[Money] = None


class WorkCenterOut(_Out):
    id: int
    code: str
    name: str
    description: Optional[str] = None
    branch_code: Optional[str] = None
    capacity: int
    efficiency_pct: Decimal
    working_hours_per_day: Decimal
    labor_rate_per_hour: Decimal
    overhead_rate_per_hour: Decimal
    active: bool
    is_outside: bool = False
    supplier_id: Optional[int] = None
    supplier_name: Optional[str] = None
    default_setup_minutes: Optional[Decimal] = None
    default_move_minutes: Optional[Decimal] = None
    default_workers: Optional[int] = None
    default_outside_unit_cost: Optional[Decimal] = None
    # Open load: planned minutes not yet booked on released / in-progress orders
    open_load_minutes: Decimal = Decimal("0")
    open_operations: int = 0
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


# ═══════════════════════════ BOMs ═══════════════════════════
class BOMItemIn(_ItemIn):
    sequence: int = Field(10, ge=0, le=100000)
    material_id: Id  # the component item
    quantity: Decimal = Field(..., gt=0, le=Decimal("1000000"), decimal_places=4)
    scrap_pct: Decimal = Field(Decimal("0"), ge=0, lt=100, decimal_places=2)
    issue_method: IssueMethod = "manual"
    remark: OptStr(255) = None


class BOMOperationIn(BaseModel):
    sequence: int = Field(10, ge=0, le=100000)
    name: ReqStr(150)
    work_center_id: Id
    setup_minutes: Minutes = Decimal("0")
    run_minutes: Minutes = Decimal("0")
    description: OptStr(2000) = None
    # Outside work centers: the subcontractor's price per unit
    outside_unit_cost: Money = Decimal("0")


class BOMByProductIn(_ItemIn):
    material_id: Id  # the by-product item
    # Per output_quantity of the BOM, like the components
    quantity: Decimal = Field(..., gt=0, le=Decimal("1000000"), decimal_places=4)


class BOMIn(_MadeIn):
    version: ReqStr(20) = "1"
    output_quantity: Decimal = Field(Decimal("1"), gt=0, le=Decimal("1000000"), decimal_places=4)
    description: OptStr(2000) = None
    overproduction_pct: Pct = Decimal("0")
    items: List[BOMItemIn] = Field(..., min_length=1, max_length=500)
    operations: List[BOMOperationIn] = Field(default_factory=list, max_length=200)
    by_products: List[BOMByProductIn] = Field(default_factory=list, max_length=20)


class BOMUpdate(BaseModel):
    version: Optional[ReqStr(20)] = None
    output_quantity: Optional[Decimal] = Field(None, gt=0, le=Decimal("1000000"), decimal_places=4)
    description: OptStr(2000) = None
    overproduction_pct: Optional[Pct] = None
    # When given, these replace the BOM's lines
    items: Optional[List[BOMItemIn]] = Field(None, min_length=1, max_length=500)
    operations: Optional[List[BOMOperationIn]] = Field(None, max_length=200)
    by_products: Optional[List[BOMByProductIn]] = Field(None, max_length=20)


class BOMItemOut(_Out):
    id: int
    sequence: int
    material_id: Optional[int] = None
    material_item_code: Optional[str] = None
    material_name: Optional[str] = None
    product_id: Optional[int] = None  # rows made before items only
    product_name: Optional[str] = None
    product_code: Optional[str] = None
    unit_of_measure: Optional[str] = None
    quantity: Decimal
    scrap_pct: Decimal
    issue_method: str
    remark: Optional[str] = None
    unit_cost: Decimal = Decimal("0")
    line_cost: Decimal = Decimal("0")
    is_manufactured: bool = False  # the component has an active BOM of its own


class BOMOperationOut(_Out):
    id: int
    sequence: int
    name: str
    work_center_id: int
    work_center_code: Optional[str] = None
    work_center_name: Optional[str] = None
    setup_minutes: Decimal
    run_minutes: Decimal
    description: Optional[str] = None
    labor_cost: Decimal = Decimal("0")
    overhead_cost: Decimal = Decimal("0")
    is_outside: bool = False
    outside_unit_cost: Decimal = Decimal("0")
    outside_cost: Decimal = Decimal("0")


class BOMByProductOut(_Out):
    id: int
    material_id: Optional[int] = None
    material_item_code: Optional[str] = None
    material_name: Optional[str] = None
    product_id: Optional[int] = None  # rows made before items only
    product_name: Optional[str] = None
    product_code: Optional[str] = None
    unit_of_measure: Optional[str] = None
    quantity: Decimal
    unit_cost: Decimal = Decimal("0")
    line_value: Decimal = Decimal("0")


class BOMOut(_Out):
    id: int
    bom_no: str
    material_id: Optional[int] = None
    material_item_code: Optional[str] = None
    material_name: Optional[str] = None
    # The product it makes, else the finished item's only linked product
    product_id: Optional[int] = None
    product_name: Optional[str] = None
    product_code: Optional[str] = None
    unit_of_measure: Optional[str] = None
    product_cost_price: Decimal = Decimal("0")
    version: str
    # The approved product BOM Structure it was made from
    structure_id: Optional[int] = None
    output_quantity: Decimal
    status: str
    is_default: bool
    description: Optional[str] = None
    overproduction_pct: Decimal = Decimal("0")
    item_count: int = 0
    operation_count: int = 0
    # Cost roll-up for output_quantity units (total = material + labour + overhead + outside - by-products)
    material_cost: Decimal = Decimal("0")
    labor_cost: Decimal = Decimal("0")
    overhead_cost: Decimal = Decimal("0")
    outside_cost: Decimal = Decimal("0")
    byproduct_value: Decimal = Decimal("0")
    total_cost: Decimal = Decimal("0")
    unit_cost: Decimal = Decimal("0")
    items: List[BOMItemOut] = []
    operations: List[BOMOperationOut] = []
    by_products: List[BOMByProductOut] = []
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class BOMCopyIn(BaseModel):
    version: ReqStr(20)


# ═══════════════════════════ production orders ═══════════════════════════
class ProductionOrderIn(_MadeIn):
    bom_id: OptId = None  # the default active BOM of what is made when omitted
    branch_code: ReqStr(200) = MAIN_SITE
    location_id: OptId = None
    planned_quantity: Qty
    planned_start_date: date
    planned_end_date: date
    priority: Priority = "normal"
    source_reference: OptStr(100) = None
    remark: OptStr(2000) = None

    @model_validator(mode="after")
    def _dates(self):
        _check_plan_window(self.planned_start_date, self.planned_end_date)
        return self


class ProductionOrderUpdate(BaseModel):
    bom_id: OptId = None
    location_id: OptId = None
    planned_quantity: Optional[Qty] = None
    planned_start_date: Optional[date] = None
    planned_end_date: Optional[date] = None
    priority: Optional[Priority] = None
    source_reference: OptStr(100) = None
    remark: OptStr(2000) = None

    @model_validator(mode="after")
    def _dates(self):
        _check_plan_window(self.planned_start_date, self.planned_end_date)
        return self


class OrderMaterialOut(_Out):
    id: int
    sequence: int
    material_id: Optional[int] = None
    material_item_code: Optional[str] = None
    material_name: Optional[str] = None
    product_id: Optional[int] = None  # rows made before items only
    product_name: Optional[str] = None
    product_code: Optional[str] = None
    unit_of_measure: Optional[str] = None
    tracking_type: Optional[str] = None
    quantity_per_unit: Decimal
    scrap_pct: Decimal
    required_quantity: int
    issued_quantity: int
    remaining_quantity: int = 0
    issue_method: str
    unit_cost: Decimal
    available_quantity: int = 0  # free stock in the order's branch
    shortage_quantity: int = 0


class OrderOperationOut(_Out):
    id: int
    sequence: int
    name: str
    work_center_id: int
    work_center_code: Optional[str] = None
    work_center_name: Optional[str] = None
    planned_minutes: Decimal
    actual_minutes: Decimal
    completed_quantity: int
    status: str
    labor_rate_per_hour: Decimal
    overhead_rate_per_hour: Decimal
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    is_outside: bool = False
    supplier_id: Optional[int] = None
    supplier_name: Optional[str] = None
    outside_unit_cost: Decimal = Decimal("0")
    outside_quantity: int = 0


class OrderByProductOut(_Out):
    id: int
    material_id: Optional[int] = None
    material_item_code: Optional[str] = None
    material_name: Optional[str] = None
    product_id: Optional[int] = None  # rows made before items only
    product_name: Optional[str] = None
    product_code: Optional[str] = None
    unit_of_measure: Optional[str] = None
    quantity_per_unit: Decimal
    expected_quantity: int = 0
    received_quantity: int
    unit_cost: Decimal


class ProductionOrderOut(_Out):
    id: int
    order_no: str
    material_id: Optional[int] = None
    material_item_code: Optional[str] = None
    material_name: Optional[str] = None
    # The product it makes, else the finished item's only linked product
    product_id: Optional[int] = None
    product_name: Optional[str] = None
    product_code: Optional[str] = None
    unit_of_measure: Optional[str] = None
    tracking_type: Optional[str] = None
    bom_id: int
    bom_no: Optional[str] = None
    bom_version: Optional[str] = None
    branch_code: str = MAIN_SITE
    location_id: Optional[int] = None
    location_name: Optional[str] = None
    planned_quantity: int
    produced_quantity: int
    scrapped_quantity: int
    progress_pct: Decimal = Decimal("0")
    overproduction_pct: Decimal = Decimal("0")
    # Most good + scrap units the order can still take (planned + tolerance)
    max_quantity: int = 0
    # good / (good + scrap), None until something is recorded
    yield_pct: Optional[Decimal] = None
    # Scrap at the order's standard unit cost (already inside the variance)
    scrap_value: Decimal = Decimal("0")
    # Good units still waiting for a quality decision
    qc_on_hold_quantity: int = 0
    planned_start_date: date
    planned_end_date: date
    actual_start_at: Optional[datetime] = None
    actual_end_at: Optional[datetime] = None
    priority: str
    status: str
    is_late: bool = False
    source_reference: Optional[str] = None
    quote_item_id: Optional[int] = None
    quote_id: Optional[int] = None
    quote_no: Optional[str] = None
    customer_name: Optional[str] = None
    remark: Optional[str] = None
    cancel_reason: Optional[str] = None
    standard_unit_cost: Decimal
    planned_material_cost: Decimal
    planned_labor_cost: Decimal
    planned_overhead_cost: Decimal
    planned_total_cost: Decimal = Decimal("0")
    actual_material_cost: Decimal
    actual_labor_cost: Decimal
    actual_overhead_cost: Decimal
    actual_outside_cost: Decimal = Decimal("0")
    actual_total_cost: Decimal = Decimal("0")
    output_value: Decimal
    wip_balance: Decimal = Decimal("0")
    variance_amount: Optional[Decimal] = None
    # ready | partial | shortage | issued (detail view only)
    material_status: Optional[str] = None
    released_at: Optional[datetime] = None
    released_by_name: Optional[str] = None
    closed_at: Optional[datetime] = None
    created_by_name: Optional[str] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    materials: List[OrderMaterialOut] = []
    operations: List[OrderOperationOut] = []
    by_products: List[OrderByProductOut] = []


class ProductionOrderPage(BaseModel):
    items: List[ProductionOrderOut]
    total: int
    page: int
    size: int
    pages: int


class CancelIn(BaseModel):
    reason: ReqStr(500)


class MaterialLineIn(BaseModel):
    material_id: Id
    quantity: Qty


class MaterialMoveIn(BaseModel):
    lines: List[MaterialLineIn] = Field(..., min_length=1, max_length=500)
    remark: OptStr(255) = None


class OutputIn(BaseModel):
    quantity: int = Field(0, ge=0, le=1_000_000)
    scrap_quantity: int = Field(0, ge=0, le=1_000_000)
    batch_no: OptStr(100) = None
    expiry_date: Optional[date] = None
    # Serial-tracked products: one per good unit; generated from the order number when omitted
    serial_numbers: Optional[List[ReqStr(100)]] = Field(None, max_length=10_000)
    location_id: OptId = None
    remark: OptStr(255) = None
    # Required when scrap_quantity > 0
    scrap_reason: Optional[ScrapReason] = None
    # By-products actually received with this output (expected amounts are on the order)
    by_products: List["ByProductReceiptIn"] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def _something(self):
        if self.quantity == 0 and self.scrap_quantity == 0 and not any(b.quantity for b in self.by_products):
            raise ValueError("Enter a good or a scrap quantity")
        if self.scrap_quantity and not self.scrap_reason:
            raise ValueError("Choose why the units were scrapped")
        return self


class ByProductReceiptIn(BaseModel):
    byproduct_id: Id
    quantity: int = Field(..., ge=0, le=1_000_000)


class CompleteIn(BaseModel):
    # Operations with no time logged get their planned time (pro rata to the units done).
    # Turn off when nobody did those steps or their cost should not be absorbed.
    book_planned_time: bool = True


class QcDecisionIn(BaseModel):
    output_id: Id
    passed_quantity: int = Field(0, ge=0, le=1_000_000)
    failed_quantity: int = Field(0, ge=0, le=1_000_000)
    remark: OptStr(500) = None

    @model_validator(mode="after")
    def _some(self):
        if self.passed_quantity == 0 and self.failed_quantity == 0:
            raise ValueError("Enter how many units passed or failed")
        if self.failed_quantity and not self.remark:
            raise ValueError("Say why the units failed")
        return self


class OutsideReceiptIn(BaseModel):
    operation_id: Id
    quantity: Qty
    # Defaults to quantity x the operation's per-unit price
    amount: Optional[Money] = None
    bill_reference: OptStr(200) = None
    remark: OptStr(255) = None
    # Also raise a pending expense for the subcontractor's bill
    create_expense: bool = True


class TimeLogIn(BaseModel):
    operation_id: Id
    employee_id: OptId = None
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None
    # Required unless both start and end time are given
    minutes: Optional[Decimal] = Field(None, gt=0, le=Decimal("100000"), decimal_places=2)
    completed_quantity: int = Field(0, ge=0, le=1_000_000)
    complete_operation: bool = False
    remark: OptStr(255) = None

    @model_validator(mode="after")
    def _time(self):
        if self.start_time and self.end_time and self.end_time <= self.start_time:
            raise ValueError("End time must be after the start time")
        if self.minutes is None and not (self.start_time and self.end_time):
            raise ValueError("Enter the minutes worked, or a start and end time")
        return self


class MaterialTransactionOut(_Out):
    id: int
    order_id: int
    material_id: int  # the order's material line (not an item)
    item_material_id: Optional[int] = None  # the component item
    material_item_code: Optional[str] = None
    material_name: Optional[str] = None
    unit_of_measure: Optional[str] = None
    product_id: Optional[int] = None  # rows made before items only
    product_name: Optional[str] = None
    product_code: Optional[str] = None
    transaction_type: str
    quantity: int
    unit_cost: Decimal
    total_cost: Decimal
    transaction_date: datetime
    remark: Optional[str] = None
    created_by_name: Optional[str] = None


class OutputOut(_Out):
    id: int
    order_id: int
    quantity: int
    scrap_quantity: int
    batch_no: Optional[str] = None
    expiry_date: Optional[date] = None
    unit_cost: Decimal
    total_value: Decimal
    location_id: Optional[int] = None
    location_name: Optional[str] = None
    receipt_date: datetime
    remark: Optional[str] = None
    serial_numbers: List[str] = []
    created_by_name: Optional[str] = None
    scrap_reason: Optional[str] = None
    qc_status: str = "none"
    qc_passed_quantity: int = 0
    qc_failed_quantity: int = 0
    by_products: Optional[list] = None
    byproduct_value: Decimal = Decimal("0")


class TimeLogOut(_Out):
    id: int
    order_id: int
    operation_id: int
    operation_name: Optional[str] = None
    work_center_name: Optional[str] = None
    employee_id: Optional[int] = None
    employee_name: Optional[str] = None
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None
    minutes: Decimal
    completed_quantity: int
    labor_cost: Decimal
    overhead_cost: Decimal
    is_auto: bool
    remark: Optional[str] = None
    created_at: Optional[datetime] = None
    created_by_name: Optional[str] = None


class OutsideReceiptOut(_Out):
    id: int
    operation_id: int
    operation_name: Optional[str] = None
    supplier_id: Optional[int] = None
    supplier_name: Optional[str] = None
    quantity: int
    amount: Decimal
    bill_reference: Optional[str] = None
    expense_id: Optional[int] = None
    expense_no: Optional[str] = None
    receipt_date: datetime
    remark: Optional[str] = None
    created_by_name: Optional[str] = None


class QcResultOut(_Out):
    id: int
    output_id: int
    batch_no: Optional[str] = None
    passed_quantity: int
    failed_quantity: int
    failed_value: Decimal
    remark: Optional[str] = None
    decided_at: datetime
    created_by_name: Optional[str] = None


class OrderActivityOut(BaseModel):
    materials: List[MaterialTransactionOut]
    outputs: List[OutputOut]
    time_logs: List[TimeLogOut]
    outside_receipts: List[OutsideReceiptOut] = []
    qc_results: List[QcResultOut] = []


class TraceLot(BaseModel):
    material_id: Optional[int] = None
    material_item_code: Optional[str] = None
    material_name: Optional[str] = None
    product_id: Optional[int] = None
    product_name: Optional[str] = None
    product_code: Optional[str] = None
    batch_no: Optional[str] = None
    expiry_date: Optional[date] = None
    quantity: int


class TraceOrder(BaseModel):
    order_id: int
    order_no: str
    branch_code: str = MAIN_SITE
    material_id: Optional[int] = None
    material_item_code: Optional[str] = None
    material_name: Optional[str] = None
    product_name: Optional[str] = None
    status: str
    finished_batches: List[TraceLot]
    components: List[TraceLot]


class TraceOut(BaseModel):
    batch_no: str
    # "finished": the batch was produced here; "component": it was used as a raw material
    found_as: List[str]
    orders: List[TraceOrder]


# ═══════════════════════════ job cards / MRP / dashboard ═══════════════════════════
class JobCardOut(BaseModel):
    operation_id: int
    order_id: int
    order_no: str
    order_status: str
    priority: str
    branch_code: str = MAIN_SITE
    material_id: Optional[int] = None
    material_item_code: Optional[str] = None
    material_name: Optional[str] = None
    unit_of_measure: Optional[str] = None
    product_name: Optional[str] = None
    product_code: Optional[str] = None
    planned_quantity: int
    produced_quantity: int
    planned_start_date: date
    planned_end_date: date
    is_late: bool = False
    sequence: int
    name: str
    work_center_id: int
    work_center_code: Optional[str] = None
    work_center_name: Optional[str] = None
    planned_minutes: Decimal
    actual_minutes: Decimal
    completed_quantity: int
    status: str
    started_at: Optional[datetime] = None
    # Done by a subcontractor: no time logging, record outside work on the order
    is_outside: bool = False


class MrpDemandSource(BaseModel):
    # quotation | production_order | planned (dependent demand of a planned parent) | reorder
    source_type: str
    reference: str
    document_id: Optional[int] = None
    quantity: int
    need_date: Optional[date] = None


class MrpLineOut(BaseModel):
    # Requirements are netted per item and branch; a made product without an item has a line of its own
    material_id: Optional[int] = None
    material_item_code: Optional[str] = None
    material_name: Optional[str] = None
    branch_code: str = MAIN_SITE
    # The item's only linked product (None for raw items / several products);
    # product_name / product_code repeat the item's name and code for older screens
    product_id: Optional[int] = None
    product_name: str
    product_code: str
    unit_of_measure: Optional[str] = None
    is_manufactured: bool = False
    bom_id: Optional[int] = None  # the default active BOM a planned production order would use
    low_level_code: int = 0
    # gross requirements
    quote_demand: int = 0  # open quotation lines not yet ordered
    production_demand: int = 0  # components still to be issued to open production orders
    planned_demand: int = 0  # components of planned production of parent items
    total_demand: int = 0
    # supply
    on_hand_quantity: int = 0  # free stock
    on_order_quantity: int = 0  # open purchase orders not yet received
    in_production_quantity: int = 0  # open production orders not yet produced
    # reordering rule
    min_quantity: Optional[int] = None
    max_quantity: Optional[int] = None
    projected_quantity: int = 0  # supply - demand, before the suggestion
    suggested_quantity: int = 0  # planned order quantity (0 = covered)
    suggested_action: Optional[str] = None  # purchase | produce
    preferred_supplier_id: Optional[int] = None
    preferred_supplier_name: Optional[str] = None
    lead_time_days: int = 0
    unit_cost: Decimal = Decimal("0")
    suggested_value: Decimal = Decimal("0")
    need_by_date: Optional[date] = None
    order_by_date: Optional[date] = None  # need-by date less the lead time
    demand_sources: List[MrpDemandSource] = []


class _MrpLineIn(BaseModel):
    """A firmed MRP line names the item (``material_id``), or the product (``product_id``) when
    it has no item: production makes the product itself, a purchase needs its linked item."""
    material_id: OptId = None
    product_id: OptId = None

    @model_validator(mode="after")
    def _part(self):
        if not self.material_id and not self.product_id:
            raise ValueError("Send material_id (the item)")
        return self


class MrpPurchaseLineIn(_MrpLineIn):
    quantity: Qty
    supplier_id: Id
    unit_price: Optional[Decimal] = Field(None, gt=0, le=Decimal("999999999999"), decimal_places=2)


class MrpPurchaseIn(BaseModel):
    branch_code: ReqStr(200) = MAIN_SITE
    expected_date: Optional[date] = None
    lines: List[MrpPurchaseLineIn] = Field(..., min_length=1, max_length=200)


class MrpProduceLineIn(_MrpLineIn):
    quantity: Qty
    bom_id: OptId = None
    planned_start_date: date
    planned_end_date: date

    @model_validator(mode="after")
    def _dates(self):
        _check_plan_window(self.planned_start_date, self.planned_end_date)
        return self


class MrpProduceIn(BaseModel):
    branch_code: ReqStr(200) = MAIN_SITE
    priority: Priority = "normal"
    lines: List[MrpProduceLineIn] = Field(..., min_length=1, max_length=200)


class MrpFirmResult(BaseModel):
    documents: List[dict]  # [{id, number, supplier_id / material_id, lines / quantity}]


class FromQuoteIn(BaseModel):
    quote_item_id: Id
    quantity: Optional[Qty] = None  # what is left to produce for the line when omitted
    bom_id: OptId = None
    location_id: OptId = None
    planned_start_date: Optional[date] = None
    planned_end_date: Optional[date] = None
    priority: Priority = "normal"
    remark: OptStr(2000) = None

    @model_validator(mode="after")
    def _dates(self):
        _check_plan_window(self.planned_start_date, self.planned_end_date)
        return self


class QuoteDemandOut(BaseModel):
    quote_item_id: int
    quote_id: int
    quote_no: str
    quote_status: str
    customer_name: Optional[str] = None
    branch_code: str = MAIN_SITE
    product_id: int  # the quoted product
    product_name: Optional[str] = None
    product_code: Optional[str] = None
    material_id: Optional[int] = None
    material_item_code: Optional[str] = None
    material_name: Optional[str] = None
    unit_of_measure: Optional[str] = None
    quantity: int
    ordered_quantity: int  # already on purchase orders / sales orders (converted)
    in_production_quantity: int  # on open production orders for the line
    remaining_quantity: int
    item_status: str
    expected_delivery_date: Optional[date] = None
    valid_until: Optional[date] = None
    has_bom: bool = False


class ReorderRuleIn(_ItemIn):
    material_id: Id
    branch_code: ReqStr(200) = MAIN_SITE
    min_quantity: int = Field(..., ge=0, le=10_000_000)
    max_quantity: Optional[int] = Field(None, ge=0, le=10_000_000)
    multiple_quantity: int = Field(1, ge=1, le=1_000_000)
    preferred_supplier_id: OptId = None
    active: bool = True

    @model_validator(mode="after")
    def _range(self):
        if self.max_quantity is not None and self.max_quantity < self.min_quantity:
            raise ValueError("Maximum quantity cannot be below the minimum")
        return self


class ReorderRuleUpdate(BaseModel):
    min_quantity: Optional[int] = Field(None, ge=0, le=10_000_000)
    max_quantity: Optional[int] = Field(None, ge=0, le=10_000_000)
    multiple_quantity: Optional[int] = Field(None, ge=1, le=1_000_000)
    preferred_supplier_id: OptId = None
    active: Optional[bool] = None


class ReorderRuleOut(BaseModel):
    id: int
    material_id: Optional[int] = None
    material_item_code: Optional[str] = None
    material_name: Optional[str] = None
    product_id: Optional[int] = None  # the old row's product, else the item's only linked product
    product_name: Optional[str] = None
    product_code: Optional[str] = None
    unit_of_measure: Optional[str] = None
    is_manufactured: bool = False
    branch_code: str = MAIN_SITE
    min_quantity: int
    max_quantity: Optional[int] = None
    multiple_quantity: int
    preferred_supplier_id: Optional[int] = None
    preferred_supplier_name: Optional[str] = None
    active: bool
    on_hand_quantity: int = 0
    below_minimum: bool = False
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class StatusCount(BaseModel):
    status: str
    count: int


class WorkCenterLoad(BaseModel):
    work_center_id: int
    code: str
    name: str
    open_load_minutes: Decimal
    capacity_minutes_per_day: Decimal
    load_days: Decimal
    open_operations: int


class MonthlyOutput(BaseModel):
    month: str  # YYYY-MM
    quantity: int
    value: Decimal
    scrap_quantity: int


class ManufacturingDashboardOut(BaseModel):
    status_counts: List[StatusCount]
    open_orders: int
    late_orders: int
    wip_value: Decimal
    output_this_month: int
    output_value_this_month: Decimal
    scrap_rate_pct: Decimal
    material_shortages: int
    active_boms: int
    active_work_centers: int
    variance_this_month: Decimal
    work_center_load: List[WorkCenterLoad]
    monthly_output: List[MonthlyOutput]
    upcoming_orders: List[ProductionOrderOut]
    late_order_list: List[ProductionOrderOut]


OutputIn.model_rebuild()
