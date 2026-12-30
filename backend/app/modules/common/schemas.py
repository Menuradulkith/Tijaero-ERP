from pydantic import BaseModel, Field, StringConstraints, field_serializer, field_validator
from typing import Annotated, Optional, List, Any
from datetime import datetime
from decimal import Decimal

from app.common.base_schemas import TijaeroBaseSchema, format_datetime
from app.common.site import MAIN_SITE

class CountryBase(BaseModel):
    name: str
    iso: str
    iso3: str
    currency_code: Optional[str] = None
    currency_name: Optional[str] = None
    phone: Optional[str] = None

class Country(CountryBase, TijaeroBaseSchema):
    id: int
    iso_numeric: int

class LocationBase(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    branch_code: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)] = MAIN_SITE

    @field_validator("name", "branch_code")
    @classmethod
    def _no_nul(cls, v: str) -> str:
        if "\x00" in v:
            raise ValueError("must not contain NUL characters")
        return v

class LocationCreate(LocationBase):
    pass

class Location(LocationBase, TijaeroBaseSchema):
    id: int
    created_date: datetime

class ApprovalBase(BaseModel):
    approval_for: Optional[str] = None
    status: Optional[str] = None
    remark: Optional[str] = None

class ApprovalCreate(ApprovalBase):
    pass

class ApprovalUpdate(BaseModel):
    status: Optional[str] = None
    status_changed_by: Optional[int] = None
    next_approval_group: Optional[str] = None
    next_user_to_approve: Optional[int] = None
    remark: Optional[str] = Field(default=None, max_length=500)

class Approval(ApprovalBase, TijaeroBaseSchema):
    id: int
    status_changed_by: Optional[int] = None
    next_approval_group: Optional[str] = None
    next_user_to_approve: Optional[int] = None

class ActivityLogEntry(BaseModel):
    """One row of an entity's "Activity History" modification history,
    backed by the generic audit_logs table. Used across modules — any
    entity_type that log_audit() has been called with can be queried
    through GET /common/activity-log."""
    id: int
    action: str
    changes: Optional[dict] = None
    timestamp: datetime
    user_id: int
    user_name: Optional[str] = None

    @field_serializer('timestamp')
    def _serialize_timestamp(self, dt: datetime) -> str:
        return format_datetime(dt)


class ReferenceDataResponse(TijaeroBaseSchema):

    categories: Optional[List[Any]] = None
    brands: Optional[List[Any]] = None
    locations: Optional[List[Any]] = None
    products: Optional[List[Any]] = None
    countries: Optional[List[Any]] = None
    currencies: Optional[List[Any]] = None
    suppliers: Optional[List[Any]] = None
    customers: Optional[List[Any]] = None
    employees: Optional[List[Any]] = None
    sales_stock: Optional[List[Any]] = None
