import re

from pydantic import BaseModel, BeforeValidator, Field, StringConstraints, field_validator, model_validator
from typing import Annotated, Generic, Literal, Optional, List, TypeVar

T = TypeVar("T")
from datetime import date, datetime

from app.common.base_schemas import TijaeroBaseSchema, VersionedSchema
from app.modules.products.price_tier_schemas import MAX_PRICE, PriceTierOut

# ---- input rules (create / update only) ------------------------------------------------
# The *Base / response models below stay lenient so a legacy row that predates these
# rules still serializes; new input must carry real, trimmed content within the column
# limits. Without this, blank names/codes were accepted, and one bad row could make a
# whole list endpoint return 500.
_Id = Annotated[int, Field(ge=1, le=2_147_483_647)]
def _collapse_spaces(value):
    """Names compare as the words they contain: "A  B" is the same name as "A B", so runs of
    whitespace are stored as one space (keeps the case/space-insensitive duplicate check honest)."""
    return re.sub(r"\s+", " ", value) if isinstance(value, str) else value


# BeforeValidator last: it wraps (runs before) the constraints, which still apply afterwards.
_Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255), BeforeValidator(_collapse_spaces)]
_Memo = Annotated[str, StringConstraints(strip_whitespace=True, max_length=255)]
_Description = Annotated[str, StringConstraints(strip_whitespace=True, max_length=5000)]
_Model = Annotated[str, StringConstraints(strip_whitespace=True, max_length=255)]
# item_type / unit_of_measure are short identifiers ("inventory", "service", "pcs", "kg", "general"…).
_Short = lambda n: Annotated[  # noqa: E731
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=n, pattern=r"^[A-Za-z0-9][A-Za-z0-9 _./-]*$")
]
_ItemType = _Short(30)
_Uom = _Short(20)
# Mirrors app.common.enums.TrackingType.
_TrackingType = Literal["serial", "batch", "none"]
_Tolerance = Annotated[float, Field(ge=0, le=100)]
_Price = Annotated[float, Field(ge=0, le=MAX_PRICE)]
_TaxRate = Annotated[float, Field(ge=0, le=100)]


def _blank_to_none(value):
    """Forms send "" for an untouched optional field; treat that as "not set"."""
    if isinstance(value, str) and not value.strip():
        return None
    return value

class CategoryBase(BaseModel):
    name: str = Field(..., max_length=255)
    category_code: str = Field(..., max_length=255)
    memo: Optional[str] = Field(None, max_length=255)
    description: Optional[str] = None
    active: bool = True

class CategoryCreate(BaseModel):
    # category_code is generated server-side (see CategoryRepository.create) —
    # it isn't user input, mirroring item_code's immutability on Product.
    name: _Name
    memo: Optional[_Memo] = None
    description: Optional[_Description] = None
    active: bool = True

    _v_blank = field_validator("memo", "description", mode="before")(_blank_to_none)

class CategoryUpdate(BaseModel):
    name: Optional[_Name] = None
    memo: Optional[_Memo] = None
    description: Optional[_Description] = None
    active: Optional[bool] = None

    _v_blank = field_validator("memo", "description", mode="before")(_blank_to_none)

    @field_validator("name", "active")
    @classmethod
    def _required_not_null(cls, value):
        if value is None:
            raise ValueError("This field cannot be null")
        return value

    # Optimistic-concurrency check — see ProductUpdate.expected_version.
    expected_updated_at: Optional[datetime] = None
    expected_version: Optional[str] = None

class Category(CategoryBase, TijaeroBaseSchema, VersionedSchema):
    id: int
    created_date: datetime
    created_at: datetime
    updated_at: datetime
    created_by: Optional[int] = None
    updated_by: Optional[int] = None
    created_by_name: Optional[str] = None
    updated_by_name: Optional[str] = None

class BrandBase(BaseModel):
    brand_name: str = Field(..., max_length=255)
    brand_code: str = Field(..., max_length=4)
    description: Optional[str] = None
    active: bool = True

class BrandCreate(BaseModel):
    # brand_code is generated server-side (see BrandRepository.create) — it
    # isn't user input, mirroring item_code's immutability on Product.
    brand_name: _Name
    description: Optional[_Description] = None
    active: bool = True

    _v_blank = field_validator("description", mode="before")(_blank_to_none)

class BrandUpdate(BaseModel):
    brand_name: Optional[_Name] = None
    description: Optional[_Description] = None
    active: Optional[bool] = None

    _v_blank = field_validator("description", mode="before")(_blank_to_none)

    @field_validator("brand_name", "active")
    @classmethod
    def _required_not_null(cls, value):
        if value is None:
            raise ValueError("This field cannot be null")
        return value

    # Optimistic-concurrency check — see ProductUpdate.expected_version.
    expected_updated_at: Optional[datetime] = None
    expected_version: Optional[str] = None

class Brand(BrandBase, TijaeroBaseSchema, VersionedSchema):
    id: int
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    created_by: Optional[int] = None
    updated_by: Optional[int] = None
    created_by_name: Optional[str] = None
    updated_by_name: Optional[str] = None

class ProductBase(BaseModel):
    name: str = Field(..., max_length=255)
    item_code: str = Field(..., max_length=255)
    model: Optional[str] = Field(None, max_length=255)
    item_type: str = Field(..., max_length=30)
    unit_of_measure: str = Field(default="pcs", max_length=20)
    tracking_type: str = Field(default="serial", max_length=10)
    over_receipt_tolerance_pct: float = 0
    under_receipt_tolerance_pct: float = 0
    # Manufactured goods: days a finished batch keeps (sets its expiry) / hold output for a quality check
    shelf_life_days: Optional[int] = None
    requires_qc: bool = False
    description: Optional[str] = None
    website_active: bool = False
    website_price: Optional[float] = None
    selling_price: Optional[float] = None
    active: bool = True
    cost_price: float = Field(..., ge=0)
    tax_rate: float = 0
    category_id: int
    items_brand_id: int
    image_url: Optional[str] = None
    product_type_id: Optional[int] = None
    hs_code_id: Optional[int] = None
    product_family: Optional[str] = None
    target_market: Optional[str] = None
    required_certificate: Optional[str] = None

_Family = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
_Market = Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)]
_Certificate = Annotated[str, StringConstraints(strip_whitespace=True, max_length=255)]

class ProductCreate(BaseModel):
    # item_code is generated server-side (see ProductRepository.create) and
    # is immutable afterwards — never part of create or update input.
    name: _Name
    model: Optional[_Model] = None
    # Product Type replaced Item Type on the form; products are inventory items unless told otherwise.
    item_type: _ItemType = "inventory"
    unit_of_measure: _Uom = "pcs"
    tracking_type: _TrackingType  # required: no default is assumed
    over_receipt_tolerance_pct: _Tolerance = 0
    under_receipt_tolerance_pct: _Tolerance = 0
    shelf_life_days: Optional[int] = Field(None, ge=1, le=3650)
    requires_qc: bool = False
    description: Optional[_Description] = None
    website_active: bool = False
    website_price: Optional[_Price] = None
    selling_price: Optional[_Price] = None
    active: bool = True
    cost_price: _Price
    tax_rate: _TaxRate = 0
    category_id: _Id
    items_brand_id: _Id
    # General section (product master)
    product_type_id: _Id
    hs_code_id: _Id
    product_family: _Family
    target_market: Optional[_Market] = None
    required_certificate: Optional[_Certificate] = None
    # Item Catalog item this product sells. Products and items are separate:
    # saving a product never creates an item, so omitted means not linked.
    material_id: Optional[_Id] = None
    # NB: no image_url — the upload/remove image endpoints are its only writers.
    # Optional initial minimum selling price, recorded as a MinimumPrice
    # history row in the same transaction as the product itself.
    minimum_selling_price: Optional[_Price] = None

    _v_blank = field_validator("model", "description", mode="before")(_blank_to_none)

    @model_validator(mode="after")
    def _cross_field_rules(self):
        if self.website_active and not self.website_price:
            raise ValueError("Website price is required when the product is active on the website")
        if (
            self.minimum_selling_price is not None
            and self.selling_price is not None
            and self.minimum_selling_price > self.selling_price
        ):
            raise ValueError("Minimum selling price cannot be greater than the selling price")
        return self

class ProductUpdate(BaseModel):
    name: Optional[_Name] = None
    model: Optional[_Model] = None
    item_type: Optional[_ItemType] = None
    unit_of_measure: Optional[_Uom] = None
    tracking_type: Optional[_TrackingType] = None
    over_receipt_tolerance_pct: Optional[_Tolerance] = None
    under_receipt_tolerance_pct: Optional[_Tolerance] = None
    # Send null to clear the shelf life
    shelf_life_days: Optional[int] = Field(None, ge=1, le=3650)
    requires_qc: Optional[bool] = None
    description: Optional[_Description] = None
    website_active: Optional[bool] = None
    website_price: Optional[_Price] = None
    selling_price: Optional[_Price] = None
    active: Optional[bool] = None
    cost_price: Optional[_Price] = None
    tax_rate: Optional[_TaxRate] = None
    category_id: Optional[_Id] = None
    items_brand_id: Optional[_Id] = None
    product_type_id: Optional[_Id] = None
    hs_code_id: Optional[_Id] = None
    product_family: Optional[_Family] = None
    target_market: Optional[_Market] = None
    required_certificate: Optional[_Certificate] = None
    # Item link; null clears it. Refused while the product has active stock rows.
    material_id: Optional[_Id] = None
    # image_url is intentionally absent: the upload/remove image endpoints
    # are its only writers, so a form save can't revert a just-uploaded image.
    # When set, a new MinimumPrice history row is written in the same
    # transaction as the product update (only if the value changed).
    minimum_selling_price: Optional[_Price] = None
    # The `updated_at` the client last saw. If it no longer matches the row,
    # the update is rejected with a 409 instead of silently overwriting a
    # newer change. Omitted → no check (backward compatible).
    expected_updated_at: Optional[datetime] = None
    # Preferred over expected_updated_at: the exact `version` token from the
    # response (full precision, so same-second changes are caught too).
    expected_version: Optional[str] = None

    _v_blank = field_validator("model", "description", "target_market", "required_certificate", mode="before")(_blank_to_none)

    @field_validator(
        "name", "item_type", "unit_of_measure", "tracking_type", "over_receipt_tolerance_pct",
        "under_receipt_tolerance_pct", "website_active", "active", "cost_price", "category_id", "items_brand_id",
        "requires_qc", "product_type_id", "hs_code_id", "product_family",
    )
    @classmethod
    def _required_not_null(cls, value):
        # Only explicitly sent values are validated: omit a field to leave it unchanged,
        # but an explicit null on a required column used to be a vague 400.
        if value is None:
            raise ValueError("This field cannot be null")
        return value

# Fields on the update schemas that aren't real columns.
NON_COLUMN_UPDATE_FIELDS = {"expected_updated_at", "expected_version", "minimum_selling_price"}

class Product(ProductBase, TijaeroBaseSchema, VersionedSchema):
    id: int
    created_date: date
    added_date: datetime
    created_at: datetime
    updated_at: datetime
    created_by: Optional[int] = None
    updated_by: Optional[int] = None
    created_by_name: Optional[str] = None
    updated_by_name: Optional[str] = None
    price_tiers: List[PriceTierOut] = []
    # Bulk-attached by the service (see _attach_minimum_prices /
    # _attach_preferred_suppliers in service.py) — not real DB columns on
    # Product, so both default to None for any code path that doesn't call
    # those (e.g. create/update responses).
    minimum_selling_price: Optional[float] = None
    preferred_supplier_name: Optional[str] = None
    # Filled by the paged list so the grid needn't load every category/brand.
    category_name: Optional[str] = None
    brand_name: Optional[str] = None
    # Read from the product type / HS code relationships.
    product_type_name: Optional[str] = None
    hs_code: Optional[str] = None
    hs_code_description: Optional[str] = None
    # Linked Item Catalog item (central stock), read from the material relationship.
    material_id: Optional[int] = None
    material_item_code: Optional[str] = None
    material_name: Optional[str] = None


# ---- Product types / HS codes (lists users add to from the product form) ----
class ProductTypeCreate(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120), BeforeValidator(_collapse_spaces)]

class ProductTypeOut(BaseModel):
    model_config = {"from_attributes": True}
    id: int
    name: str
    active: bool

class HsCodeCreate(BaseModel):
    # 4-12 digits, optionally grouped with dots (e.g. 8471, 8471.30, 8471.30.10)
    code: Annotated[str, StringConstraints(strip_whitespace=True, min_length=4, max_length=20, pattern=r"^[0-9]{4}([.]?[0-9]{1,2}){0,4}$")]
    description: Optional[_Certificate] = None

    _v_blank = field_validator("description", mode="before")(_blank_to_none)

class HsCodeOut(BaseModel):
    model_config = {"from_attributes": True}
    id: int
    code: str
    description: Optional[str] = None
    active: bool

class ProductWithDetails(Product):
    category: Optional[Category] = None
    brand: Optional[Brand] = None

class MinimumPriceBase(BaseModel):
    minimum_price: float

class MinimumPriceCreate(BaseModel):
    minimum_price: _Price

class MinimumPrice(MinimumPriceBase, TijaeroBaseSchema):
    id: int
    product_id: int
    created_date: datetime
    created_at: datetime
    updated_at: datetime


class Page(BaseModel, Generic[T]):
    """One page of a server-side paged list; total is the filtered row count
    across all pages so the grid can show 1-25 of N."""
    items: List[T]
    total: int
    page: int
    size: int
    pages: int
