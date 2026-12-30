from __future__ import annotations

from decimal import Decimal
from typing import Annotated, List, Literal, Optional

from pydantic import BaseModel, Field, StringConstraints, model_validator

from app.common.base_schemas import FormattedDateTime, TijaeroBaseSchema, VersionedSchema
from app.modules.products.design_brief_schemas import _Id, _Notes, _Versioned

MAX_STEPS = 50
MAX_MATERIALS_PER_STEP = 100
_StepName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=150)]
_Short = Annotated[str, StringConstraints(strip_whitespace=True, max_length=150)]


# pending = waiting for approval; confirmed = approved (locked)
BomStructureStatus = Literal["draft", "pending", "confirmed", "rejected"]


class BomMaterialIn(BaseModel):
    material_id: _Id
    quantity: Decimal = Field(..., gt=0, le=Decimal("99999999"), decimal_places=4)
    scrap_pct: Decimal = Field(Decimal("0"), ge=0, lt=100, decimal_places=2)
    notes: Optional[_Notes] = None


class BomStepIn(BaseModel):
    name: _StepName
    # Position (in `steps`) of the BOM this one belongs to; None = the root BOM
    parent_index: Optional[int] = Field(None, ge=0)
    # How many of this BOM go into one of its parent
    quantity: Decimal = Field(Decimal("1"), gt=0, le=Decimal("99999999"), decimal_places=4)
    work_area: Optional[_Short] = None
    # Run time per unit of the finished product (minutes)
    minutes_per_unit: Optional[Decimal] = Field(None, ge=0, le=Decimal("99999999"), decimal_places=2)
    instructions: Optional[_Notes] = None
    # Routing. The work center is required: the service says which BOM has none
    work_center_id: Optional[_Id] = None
    setup_minutes: Optional[Decimal] = Field(None, ge=0, le=Decimal("99999999"), decimal_places=2)
    move_minutes: Optional[Decimal] = Field(None, ge=0, le=Decimal("99999999"), decimal_places=2)
    workers: Optional[int] = Field(None, ge=1, le=1000)
    outside_unit_cost: Optional[Decimal] = Field(None, ge=0, le=Decimal("999999999999"), decimal_places=2)
    materials: List[BomMaterialIn] = Field(default_factory=list, max_length=MAX_MATERIALS_PER_STEP)


class BomStructureSubmit(_Versioned):
    pass


class BomStructureSave(_Versioned):
    notes: Optional[_Notes] = None
    # The tree, parents before their children
    steps: List[BomStepIn] = Field(default_factory=list, max_length=MAX_STEPS)

    @model_validator(mode="after")
    def _one_tree(self):
        if not self.steps:
            raise ValueError("Add the root BOM first.")
        for i, step in enumerate(self.steps):
            if i == 0:
                if step.parent_index is not None:
                    raise ValueError("The first BOM must be the root BOM.")
                if step.quantity != 1:
                    raise ValueError("The root BOM is for one product: its quantity must be 1.")
            elif step.parent_index is None:
                raise ValueError("A product has only one root BOM. Add the others under it.")
            elif step.parent_index >= i:
                raise ValueError("A BOM must come after the BOM it belongs to.")
        return self


class BomSubStructure(BaseModel):
    """Read-only BOM Structure of another product whose stock item is used as a material (multi-level)."""
    product_id: int
    product_code: str
    product_name: str
    status: BomStructureStatus
    steps: List["BomStepOut"] = []


class BomMaterialOut(TijaeroBaseSchema):
    id: int
    material_id: int
    item_code: str
    item_name: str
    category_id: Optional[int] = None
    category_name: Optional[str] = None
    unit_of_measure: Optional[str] = None
    quantity: float
    scrap_pct: float
    notes: Optional[str] = None
    sort_order: int
    # The preferred supplier's current price; only filled for users who may see cost prices.
    unit_price: Optional[float] = None
    price_supplier_name: Optional[str] = None
    # Set when the item is another product's stock item and that product has its own structure.
    sub_structure: Optional[BomSubStructure] = None


class BomWorkCenter(BaseModel):
    """A Manufacturing work center as the routing needs it (current rates, for costing)."""
    id: int
    code: str
    name: str
    active: bool
    is_outside: bool
    capacity: int
    efficiency_pct: float
    working_hours_per_day: float
    labor_rate_per_hour: float
    overhead_rate_per_hour: float
    # Fill the BOM's fields when the center is picked
    default_setup_minutes: Optional[float] = None
    default_move_minutes: Optional[float] = None
    default_workers: Optional[int] = None
    default_outside_unit_cost: Optional[float] = None


class BomStepOut(TijaeroBaseSchema):
    id: int
    parent_id: Optional[int] = None
    quantity: float = 1
    sort_order: int
    name: str
    work_area: Optional[str] = None
    minutes_per_unit: Optional[float] = None
    instructions: Optional[str] = None
    work_center_id: Optional[int] = None
    work_center: Optional[BomWorkCenter] = None
    setup_minutes: Optional[float] = None
    move_minutes: Optional[float] = None
    workers: Optional[int] = None
    outside_unit_cost: Optional[float] = None
    materials: List[BomMaterialOut] = []


class BomStructureOut(TijaeroBaseSchema, VersionedSchema):
    id: int
    product_id: int
    status: BomStructureStatus
    notes: Optional[str] = None
    steps: List[BomStepOut] = []
    submitted_by_name: Optional[str] = None
    submitted_at: Optional[FormattedDateTime] = None
    # Set while pending: the approval to approve / reject
    approval_id: Optional[int] = None
    confirmed_by_name: Optional[str] = None
    confirmed_at: Optional[FormattedDateTime] = None
    rejected_by_name: Optional[str] = None
    rejected_at: Optional[FormattedDateTime] = None
    reject_reason: Optional[str] = None
    created_by_name: Optional[str] = None
    updated_by_name: Optional[str] = None
    created_at: Optional[FormattedDateTime] = None
    updated_at: Optional[FormattedDateTime] = None


BomSubStructure.model_rebuild()


class BomStructureListRow(TijaeroBaseSchema):
    """One row of the BOM Structures list (a product's structure with its counts)."""
    id: int
    product_id: int
    product_code: str
    product_name: str
    product_active: bool
    category_name: Optional[str] = None
    status: BomStructureStatus
    step_count: int
    material_count: int
    total_minutes: Optional[float] = None
    created_by_name: Optional[str] = None
    created_at: Optional[FormattedDateTime] = None
    updated_by_name: Optional[str] = None
    updated_at: Optional[FormattedDateTime] = None
    confirmed_by_name: Optional[str] = None
    confirmed_at: Optional[FormattedDateTime] = None


class BomStatusCounts(BaseModel):
    all: int = 0
    draft: int = 0
    pending: int = 0
    confirmed: int = 0
    rejected: int = 0


class BomStructurePage(BaseModel):
    items: List[BomStructureListRow]
    total: int
    page: int
    size: int
    pages: int
    # Per status for the current search (ignores the status filter), for the filter's counts.
    counts: BomStatusCounts
