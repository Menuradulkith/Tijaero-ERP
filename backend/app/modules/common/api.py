import time
from typing import Annotated, Any, Dict, List, Optional

from app.auth.dependencies import get_current_active_user
from app.auth.models import User
from app.auth.rbac import Permissions, require_permission, user_has_permission
from app.db.session import get_db
from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from pydantic import BaseModel, BeforeValidator, Field, StringConstraints
from sqlalchemy.orm import Session

from . import schemas, service
from .approval_service import ApprovalStatus, ApprovalType
from .approval_service import approval_service as centralized_approval_service

# Ids are int4 in Postgres; bound them so an out-of-range id is a 422, not a DB 500.
RowId = Annotated[int, Path(ge=1, le=2_147_483_647)]

router = APIRouter(
    prefix="/common", tags=["common"], dependencies=[Depends(get_current_active_user)]
)

P = Permissions

# reference-data include -> permissions that unlock it (any one). Like peek: the entity's own view
# permission plus the documents whose forms pick that entity. Names-only lists (branches,
# categories, brands, locations, countries, currencies) stay open to any signed-in user.
REFERENCE_DATA_ACCESS: Dict[str, tuple] = {
    "products": (
        P.PRODUCT_VIEW, P.PURCHASE_ORDER_VIEW, P.PURCHASE_ORDER_CREATE, P.PURCHASE_ORDER_UPDATE,
        P.PO_APPROVAL_VIEW, P.GRN_VIEW, P.GRN_CREATE, P.PURCHASE_RETURN_VIEW, P.PURCHASE_RETURN_APPROVAL_VIEW,
        P.QUOTATION_VIEW, P.QUOTATION_CREATE, P.QUOTATION_APPROVAL_VIEW, P.SALES_ORDER_VIEW,
        P.SALES_ORDER_CREATE, P.SO_APPROVAL_VIEW, P.SALES_RETURN_VIEW, P.SALES_RETURN_APPROVAL_VIEW,
        P.ITN_VIEW, P.ITN_CREATE, P.ITN_APPROVAL_VIEW, P.SALES_STOCK_VIEW, P.COMPANY_ASSET_VIEW,
        P.BOM_VIEW, P.PRODUCTION_ORDER_VIEW, P.MRP_VIEW, P.BANK_TRANSFER_VERIFY_VIEW,
    ),
    "customers": (
        P.CUSTOMER_VIEW, P.QUOTATION_VIEW, P.QUOTATION_CREATE, P.QUOTATION_UPDATE, P.QUOTATION_APPROVAL_VIEW,
        P.SALES_ORDER_VIEW, P.SALES_ORDER_CREATE, P.SO_APPROVAL_VIEW, P.SALES_RETURN_VIEW,
        P.CUSTOMER_PAYMENT_VIEW, P.BANK_TRANSFER_VERIFY_VIEW,
    ),
    "suppliers": (
        P.SUPPLIER_VIEW, P.PURCHASE_ORDER_VIEW, P.PURCHASE_ORDER_CREATE, P.PURCHASE_ORDER_UPDATE,
        P.PO_APPROVAL_VIEW, P.GRN_VIEW, P.GRN_CREATE, P.SUPPLIER_PAYMENT_VIEW, P.PURCHASE_RETURN_VIEW,
    ),
    "employees": (
        P.EMPLOYEE_VIEW, P.REIMBURSEMENT_VIEW, P.REIMBURSEMENT_CREATE, P.REIMBURSEMENT_APPROVAL_VIEW,
        P.LEAVE_VIEW, P.LEAVE_CREATE, P.PAYROLL_VIEW, P.HR_SALES_COMMISSION_VIEW,
        P.QUOTATION_CREATE, P.SALES_ORDER_CREATE,
    ),
    "sales_stock": (
        P.SALES_STOCK_VIEW, P.SALES_ORDER_VIEW, P.SALES_ORDER_CREATE, P.SALES_RETURN_VIEW, P.ITN_CREATE,
    ),
}


def _may_include(user: User, name: str) -> bool:
    perms = REFERENCE_DATA_ACCESS.get(name)
    return perms is None or any(user_has_permission(user, r, a) for r, a in perms)


@router.get("/reference-data", response_model=schemas.ReferenceDataResponse)
def get_reference_data(
    include: str = Query(
        "branches",
        description="Comma-separated list of data to include: branches,categories,brands,locations,products,countries,currencies,suppliers,customers,employees,sales_stock",
    ),
    products_limit: int = Query(
        500, ge=1, le=2000, description="Max products to return"
    ),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """An include the caller may not see comes back as an empty list (not a 403), so a page that
    asks for several lists still loads the ones the user may use."""
    from app.auth.dependencies import get_user_branch_codes

    requested = [i.strip().lower() for i in include.split(",")]
    includes = [i for i in requested if _may_include(current_user, i)]
    result = {i: [] for i in requested if i in REFERENCE_DATA_ACCESS and i not in includes}

    if "branches" in includes:
        from app.modules.branches.service import branch_service

        branches = branch_service.get_all_branches(db, skip=0, limit=100)
        result["branches"] = [
            {"id": b.id, "branch_code": b.branch_code, "branch_name": b.branch_name}
            for b in branches
        ]

    if "categories" in includes:
        from app.modules.products.service import category_service

        categories = category_service.get_all_categories(
            db, skip=0, limit=1000, active_only=False
        )
        result["categories"] = [
            {"id": c.id, "name": c.name, "active": c.active} for c in categories
        ]

    if "brands" in includes:
        from app.modules.products.service import brand_service

        brands = brand_service.get_all_brands(db, skip=0, limit=1000)
        result["brands"] = [{"id": b.id, "brand_name": b.brand_name} for b in brands]

    if "locations" in includes:
        location_service = service.LocationService(db)
        locations = location_service.get_all()
        result["locations"] = [
            {"id": l.id, "name": l.name, "branch_code": l.branch_code}
            for l in locations
        ]

    if "products" in includes:
        from app.modules.products.models import Product
        from sqlalchemy.orm import joinedload

        products = (
            db.query(Product)
            .options(joinedload(Product.minimum_prices))
            .options(joinedload(Product.price_tiers))
            .filter(Product.active == True)
            .limit(products_limit)
            .all()
        )
        result["products"] = []
        # Cost / minimum prices and price tiers only for users who may open the Products page
        # (same rule as peek); catalogue selling prices stay, quotations default to them.
        show_pricing = user_has_permission(current_user, *P.PRODUCT_VIEW)
        for p in products:
            minimum_price = None
            if show_pricing and p.minimum_prices:
                latest_min_price = max(p.minimum_prices, key=lambda x: x.created_date)
                minimum_price = float(latest_min_price.minimum_price) if latest_min_price else None
            
            result["products"].append({
                "id": p.id,
                "name": p.name,
                "item_code": p.item_code,
                "category_id": p.category_id,
                "items_brand_id": p.items_brand_id,
                "cost_price": float(p.cost_price) if p.cost_price is not None else None,
                "tax_rate": float(p.tax_rate or 0),
                "selling_price": float(p.selling_price) if p.selling_price is not None else None,
                "minimum_price": minimum_price,
                "item_type": p.item_type,
                "unit_of_measure": p.unit_of_measure,
                "website_active": p.website_active,
                "active": p.active,
                "description": p.description,
                "model": p.model,
                "website_price": float(p.website_price) if p.website_price is not None else None,
                "price_tiers": [
                    {
                        "id": t.id,
                        "cost_price": float(t.cost_price),
                        "minimum_selling_price": float(t.minimum_selling_price),
                        "selling_price": float(t.selling_price),
                        "website_price": float(t.website_price) if t.website_price else None,
                        "remark": t.remark,
                        "is_active": t.is_active
                    } for t in getattr(p, "price_tiers", []) if t.is_active
                ],
                "image_url": p.image_url,
            })
            if not show_pricing:
                result["products"][-1].update(cost_price=None, price_tiers=[])

    if "countries" in includes:
        country_service = service.CountryService(db)
        countries = country_service.get_all()
        result["countries"] = [
            {"id": c.id, "name": c.name, "iso": c.iso} for c in countries
        ]

    if "currencies" in includes:
        # Read-only list for dropdowns (e.g. Supplier.default_currency) —
        # deliberately not gated behind settings.view like
        # GET /settings/currencies, since any authenticated user filling in
        # a form with a currency picker needs this, not just Settings admins.
        # Currency management (create/update/delete/set active) stays under
        # /settings/currencies, unaffected.
        from app.modules.settings.service import CurrencyService

        currencies = CurrencyService(db).list_currencies(active_only=True)
        result["currencies"] = [
            {"id": c.id, "code": c.code, "name": c.name, "symbol": c.symbol}
            for c in currencies
        ]

    if "suppliers" in includes:
        from app.modules.purchasing.schemas import SupplierListFilter
        from app.modules.purchasing.service import SupplierService

        supplier_service = SupplierService(db)
        suppliers = supplier_service.list_suppliers(
            SupplierListFilter(active=True, limit=500)
        )
        result["suppliers"] = [
            {"id": s.id, "company_name": s.company_name}
            for s in suppliers
        ]

    if "customers" in includes:
        from app.modules.customers.service import customer_service

        customers = customer_service.get_all_customers(db, skip=0, limit=500)
        result["customers"] = [
            {
                "id": c.id,
                "customer_name": c.customer_name,
                "customer_type": c.customer_type,
                "company_name": c.company_name,
            }
            for c in customers
        ]

    if "employees" in includes:
        from sqlalchemy import or_
        from sqlalchemy.orm import joinedload

        from app.modules.employees.models import Employee

        query = db.query(Employee).options(joinedload(Employee.user))
        if not current_user.is_superuser:   # same scope as the employee list
            query = query.filter(or_(Employee.branch_code.in_(get_user_branch_codes(current_user)), Employee.branch_code.is_(None)))
        employees = query.order_by(Employee.id).limit(5000).all()
        result["employees"] = [
            {
                "id": e.id,
                "employee_id": e.employee_id,
                "user_id": e.user_id,
                "first_name": e.user.first_name if e.user else "",
                "last_name": e.user.last_name if e.user else "",
                "full_name": (
                    f"{e.user.first_name} {e.user.last_name}"
                    if e.user
                    else f"Employee {e.employee_id}"
                ),
            }
            for e in employees
        ]

    if "sales_stock" in includes:
        from app.modules.sales.service import sales_service

        # Use the sales service to get available products from stock
        # This returns products grouped with their available quantities
        # Only the caller's branches' stock (superusers: all branches).
        branch_codes = None if current_user.is_superuser else get_user_branch_codes(current_user)
        result["sales_stock"] = (
            [] if branch_codes == [] else
            sales_service.get_available_products_from_stock(db, branch_codes=branch_codes)
        )

    return result


# entity_type values that may be queried through the generic activity-log
# endpoint below — anything log_audit() has actually been called with across
# the app. Extend this list as more entities grow an "Activity History"
# panel; it exists to stop the endpoint being used as an open-ended probe of
# the audit_logs table for unrelated entity types.
ACTIVITY_LOG_ENTITY_TYPES: Dict[str, tuple] = {
    # entity_type: (view permission needed to read its history, model class for the branch check or None)
    "supplier": (P.SUPPLIER_VIEW, None),
    "customer": (P.CUSTOMER_VIEW, None),
    "purchase_order": (P.PURCHASE_ORDER_VIEW, "PurchasingOrder"),
    "purchase_return": (P.PURCHASE_RETURN_VIEW, "PurchasingReturn"),
    "good_received_note": (P.GRN_VIEW, "GoodReceivedNote"),
    "sales_order": (P.SALES_ORDER_VIEW, "Invoice"),
    "sale_return": (P.SALES_RETURN_VIEW, "SaleReturn"),
    "sales_quote": (P.QUOTATION_VIEW, "SalesQuote"),
    "product": (P.PRODUCT_VIEW, None),
    "category": (P.CATEGORY_VIEW, None),
    "brand": (P.BRAND_VIEW, None),
    "material": (P.MATERIAL_VIEW, None),
    "material_category": (P.MATERIAL_VIEW, None),
    # Product documents (entity_id = the product's id)
    "product_design_brief": (P.PRODUCT_VIEW, None),
    "product_design_detail": (P.PRODUCT_VIEW, None),
    "product_bom_structure": (P.PRODUCT_VIEW, None),
    "chart_of_account": (P.CHART_OF_ACCOUNTS_VIEW, None),
    "journal_entry": (P.JOURNAL_ENTRY_VIEW, "JournalEntry"),
    "cash_flow_statement": (P.CASH_FLOW_VIEW, "CashFlowStatement"),
    "credit_settlement": (P.SUPPLIER_PAYMENT_VIEW, None),
    "credit_payment": (P.CREDIT_PAYMENT_VIEW, "CreditPayments"),
    "commission_payment": (P.COMMISSION_PAYMENT_VIEW, None),
    "supplier_payment": (P.SUPPLIER_PAYMENT_VIEW, "SupplierPayment"),
    "supplier_advance": (P.SUPPLIER_ADVANCE_VIEW, None),
    "supplier_advance_application": (P.SUPPLIER_ADVANCE_VIEW, None),
    "sales_stock": (P.SALES_STOCK_VIEW, "SalesStock"),
    "company_asset": (P.COMPANY_ASSET_VIEW, "CompanyAssets"),
    "accounting_period": (P.ACCOUNTING_PERIOD_VIEW, None),
    "bank_deposit": (P.BANK_DEPOSIT_VIEW, "BankDeposits"),
    "card_payment": (P.CARD_PAYMENT_VIEW, "CardPayments"),
    "cheque_payment": (P.CHEQUE_PAYMENT_VIEW, "ChequePayments"),
    "expense": (P.EXPENSE_VIEW, "Expenses"),
    "customer_advance_payment": (P.CUSTOMER_ADVANCE_VIEW, "CustomerAdvancePayments"),
    "customer_credit_note": (P.CREDIT_NOTE_VIEW, "CustomerCreditNotes"),
    "user": (P.USER_VIEW, None),
    "branch": (P.BRANCH_VIEW, None),
    "group": (P.GROUP_VIEW, None),
}


def _entity_branch_code(db: Session, class_name: Optional[str], entity_id: int) -> Optional[str]:
    """Branch of the audited record, when its model is branch-bound (None: not branch-bound / gone)."""
    if not class_name:
        return None
    from app.db.base import Base

    model = next((m.class_ for m in Base.registry.mappers if m.class_.__name__ == class_name), None)
    if model is None or not hasattr(model, "branch_code"):
        return None
    row = db.query(model.branch_code).filter(model.id == entity_id).first()
    return row[0] if row else None


@router.get("/activity-log", response_model=List[schemas.ActivityLogEntry])
def get_activity_log(
    entity_type: str = Query(..., description="e.g. supplier, purchase_order, purchase_return"),
    entity_id: int = Query(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Generic modification-history lookup for any entity that log_audit()
    has been recording against — powers the "Activity History" detail panel
    shown across modules."""
    from app.common.audit import AuditLog

    if entity_type not in ACTIVITY_LOG_ENTITY_TYPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unknown entity_type '{entity_type}'",
        )
    # The history of a record is as sensitive as the record: same view permission, same branch scope.
    perm, class_name = ACTIVITY_LOG_ENTITY_TYPES[entity_type]
    if not user_has_permission(current_user, *perm):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Permission denied. Required: {perm[0]}:{perm[1]}",
        )
    from app.auth.dependencies import validate_branch_access

    code = _entity_branch_code(db, class_name, entity_id)
    if code is not None and not validate_branch_access(current_user, code):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Record not found")

    entries = (
        db.query(AuditLog)
        .filter(AuditLog.entity_type == entity_type, AuditLog.entity_id == entity_id)
        .order_by(AuditLog.timestamp.desc())
        .limit(200)
        .all()
    )
    user_ids = {e.user_id for e in entries if e.user_id}
    name_map: Dict[int, str] = {}
    if user_ids:
        users = db.query(User).filter(User.id.in_(user_ids)).all()
        name_map = {
            u.id: (f"{u.first_name or ''} {u.last_name or ''}".strip() or u.username)
            for u in users
        }

    from app.common.activity_display import readable

    readable_changes = readable(db, entity_type, [e.changes for e in entries])
    return [
        schemas.ActivityLogEntry(
            id=e.id,
            action=e.action,
            changes=ch,
            timestamp=e.timestamp,
            user_id=e.user_id,
            user_name=name_map.get(e.user_id),
        )
        for e, ch in zip(entries, readable_changes)
    ]


@router.get("/countries", response_model=List[schemas.Country])
def list_countries(db: Session = Depends(get_db)):

    country_service = service.CountryService(db)
    return country_service.get_all()


@router.get("/countries/{country_id}", response_model=schemas.Country)
def get_country(country_id: int, db: Session = Depends(get_db)):

    country_service = service.CountryService(db)
    return country_service.get_by_id(country_id)


@router.get("/locations", response_model=List[schemas.Location])
def list_locations(branch_code: str = None, db: Session = Depends(get_db)):

    location_service = service.LocationService(db)
    if branch_code:
        return location_service.get_by_branch(branch_code)
    return location_service.get_all()


@router.get("/locations/{location_id}", response_model=schemas.Location)
def get_location(location_id: int, db: Session = Depends(get_db)):

    location_service = service.LocationService(db)
    return location_service.get_by_id(location_id)


@router.post(
    "/locations",
    response_model=schemas.Location,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_permission(*Permissions.COMMON_CREATE))],
)
def create_location(
    location: schemas.LocationCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    _require_location_branch(current_user, location.branch_code)
    location_service = service.LocationService(db)
    return location_service.create(location)


def _require_location_branch(user: User, branch_code: str) -> None:
    from app.auth.dependencies import validate_branch_access

    if not validate_branch_access(user, branch_code):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=f"Access denied to branch: {branch_code}")


@router.put(
    "/locations/{location_id}",
    response_model=schemas.Location,
    dependencies=[Depends(require_permission(*Permissions.COMMON_UPDATE))],
)
def update_location(
    location_id: int,
    location: schemas.LocationCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    location_service = service.LocationService(db)
    _require_location_branch(current_user, location_service.get_by_id(location_id).branch_code)
    _require_location_branch(current_user, location.branch_code)
    return location_service.update(location_id, location)


@router.delete(
    "/locations/{location_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_permission(*Permissions.COMMON_DELETE))],
)
def delete_location(
    location_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    location_service = service.LocationService(db)
    _require_location_branch(current_user, location_service.get_by_id(location_id).branch_code)
    location_service.delete(location_id)


def _blank_to_none(v):
    if isinstance(v, str):
        v = v.strip()
        return v or None
    return v


class ApprovalActionRequest(BaseModel):
    # A blank reason counts as no reason ("   " must not satisfy "reason required").
    remarks: Annotated[Optional[Annotated[str, StringConstraints(max_length=500)]], BeforeValidator(_blank_to_none)] = None
    approver_username: Annotated[Optional[Annotated[str, StringConstraints(max_length=50)]], BeforeValidator(_blank_to_none)] = None
    approver_password: Optional[str] = Field(default=None, max_length=128)


# Step-up credentials ("approve with another approver's login") are a password
# oracle, so failed attempts per approver name are throttled: 5 in 5 minutes -> 429.
_STEPUP_FAILS: Dict[str, list] = {}
_STEPUP_MAX, _STEPUP_WINDOW = 5, 300


def _stepup_check(username: str) -> None:
    now = time.time()
    fails = [t for t in _STEPUP_FAILS.get(username.lower(), []) if now - t < _STEPUP_WINDOW]
    _STEPUP_FAILS[username.lower()] = fails
    if len(fails) >= _STEPUP_MAX:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="Too many failed approver sign-ins. Try again in a few minutes.")


def _stepup_failed(username: str) -> None:
    _STEPUP_FAILS.setdefault(username.lower(), []).append(time.time())


class ApprovalStatisticsResponse(BaseModel):
    total_pending: int
    pending_by_type: Dict[str, int]


@router.get(
    "/approvals/pending",
    response_model=List[schemas.Approval],
    summary="Get All Pending Approvals",
)
def get_pending_approvals(
    approval_type: Optional[str] = Query(
        None,
        description="Filter by type: sales_order, sale_return, purchase_return, etc.",
    ),
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=1000),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(*Permissions.COMMON_VIEW)),
):
    """
    Get list of all pending approvals across the ERP.
    Permitted users can view and approve these requests.
    """
    type_filter = None
    if approval_type:
        try:
            type_filter = ApprovalType(approval_type)
        except ValueError:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Unknown approval type")

    rows = centralized_approval_service.get_pending_approvals(db, type_filter, None, skip, limit)
    return centralized_approval_service.filter_visible_approvals(db, rows, current_user)


@router.get(
    "/approvals/statistics",
    response_model=ApprovalStatisticsResponse,
    summary="Get Approval Statistics",
)
def get_approval_statistics(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(*Permissions.COMMON_VIEW)),
):
    """Get statistics on pending approvals across all modules."""
    return centralized_approval_service.get_approval_statistics(db, current_user)


@router.get(
    "/approvals/types",
    response_model=List[str],
    summary="Get Approval Types",
)
def get_approval_types(
    current_user: User = Depends(require_permission(*Permissions.COMMON_VIEW)),
):
    """Get list of all available approval types."""
    return [t.value for t in ApprovalType]


@router.get(
    "/approvals/{approval_id}",
    response_model=schemas.Approval,
    dependencies=[Depends(require_permission(*Permissions.COMMON_VIEW))],
)
def get_approval(
    approval_id: RowId,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    approval = service.ApprovalService(db).get_by_id(approval_id)
    # Same branch rule as the list: an approval of another branch's document does not exist here.
    if not centralized_approval_service.user_can_see_approval(db, approval, current_user):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Approval with id {approval_id} not found")
    return approval


@router.post(
    "/approvals",
    response_model=schemas.Approval,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_permission(*Permissions.COMMON_CREATE))],
)
def create_approval(
    approval: schemas.ApprovalCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Open a PENDING approval for a known document type ("<type>:<id>:<no>"). Decisions are only
    recorded through approve/reject."""
    if approval.status not in (None, ApprovalStatus.PENDING.value):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A new approval is always pending; use the approve/reject endpoints to decide it.",
        )
    kind, ref, _ = centralized_approval_service._parse_approval_for(approval.approval_for)
    if kind not in {t.value for t in ApprovalType} or ref is None or ref < 1:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="approval_for must look like '<approval type>:<record id>:<reference no>' with a known approval type.",
        )
    approval = approval.model_copy(update={"status": ApprovalStatus.PENDING.value})
    from .models import Approvals

    if not centralized_approval_service.user_can_see_approval(db, Approvals(approval_for=approval.approval_for), current_user):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied to this document's branch")
    approval_service = service.ApprovalService(db)
    return approval_service.create(approval)


@router.patch(
    "/approvals/{approval_id}",
    response_model=schemas.Approval,
    dependencies=[Depends(require_permission(*Permissions.COMMON_UPDATE))],
)
def update_approval(
    approval_id: RowId,
    approval: schemas.ApprovalUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Edit the remark of a PENDING approval. Decisions (status, decider, routing) are only
    ever recorded through the approve/reject endpoints so the approval and its document
    cannot drift apart; the caller needs the same permission and branch scope as approve."""
    changes = approval.model_dump(exclude_unset=True)
    forbidden = sorted(set(changes) - {"remark"})
    if forbidden:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Field(s) {', '.join(forbidden)} cannot be edited here; use the approve/reject "
                "endpoints to change an approval's status."
            ),
        )
    from .models import Approvals

    row = (
        db.query(Approvals).filter(Approvals.id == approval_id).with_for_update().first()
    )
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Approval record not found")
    if not centralized_approval_service.can_user_resolve(current_user, row.approval_for):
        required_perm = centralized_approval_service.required_permission_for(row.approval_for)
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Permission denied. Required: {required_perm[0]}:{required_perm[1]} or common:update",
        )
    centralized_approval_service._check_scope(db, row, current_user, False)
    if row.status != ApprovalStatus.PENDING.value:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Only pending approvals can be edited. Current status: {row.status}",
        )
    return service.ApprovalService(db).update(approval_id, approval)


# ============================================================================
# Centralized Approval System Endpoints
# ============================================================================


@router.post(
    "/approvals/{approval_id}/approve",
    response_model=schemas.Approval,
    summary="Approve Request",
)
def approve_request(
    approval_id: RowId,
    request: ApprovalActionRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """
    Approve a pending approval request through the centralized system.
    This will automatically update the status of the related record.
    """
    from .models import Approvals

    # Custom step-up authentication for approver override
    if bool(request.approver_username) != bool(request.approver_password):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Approver username and password must be given together")
    if request.approver_username and request.approver_password:
        from app.auth.service import AuthService
        from app.core.exceptions import AuthenticationError
        from app.auth import passcode_service

        _stepup_check(request.approver_username)
        try:
            current_user = passcode_service.verify_passcode_login(
                db, request.approver_username, request.approver_password, expiry_days=30
            )
        except HTTPException:
            try:
                current_user = AuthService().authenticate_user(db, request.approver_username, request.approver_password)
            except AuthenticationError:
                _stepup_failed(request.approver_username)
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Invalid approver credentials"
                )

    # Lock the approval row to prevent concurrent approve/reject
    approval = (
        db.query(Approvals)
        .filter(Approvals.id == approval_id)
        .with_for_update()
        .first()
    )
    if not approval:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Approval record not found"
        )

    # Determine required permission based on approval_type
    required_perm = Permissions.COMMON_UPDATE  # Fallback
    if approval.approval_for:
        parts = approval.approval_for.split(":")
        if len(parts) >= 2:
            approval_type = parts[0]
            
            # Map approval_type to specific approve permission
            if approval_type == "sales_order":
                required_perm = Permissions.SO_APPROVAL_APPROVE
            elif approval_type == "sale_return":
                required_perm = Permissions.SALES_RETURN_APPROVAL_APPROVE
            elif approval_type == "purchase_order":
                required_perm = Permissions.PO_APPROVAL_APPROVE
            elif approval_type == "purchase_return":
                required_perm = Permissions.PURCHASE_RETURN_APPROVAL_APPROVE
            elif approval_type == "item_transfer":
                required_perm = Permissions.ITN_APPROVAL_APPROVE
            elif approval_type == "payment_voucher":
                required_perm = Permissions.PAYMENT_APPROVAL_APPROVE
            elif approval_type == "expense":
                required_perm = Permissions.EXPENSE_APPROVAL_APPROVE
            elif approval_type == "leave":
                required_perm = Permissions.LEAVE_APPROVAL_APPROVE
            elif approval_type == "reimbursement":
                required_perm = Permissions.REIMBURSEMENT_APPROVAL_APPROVE
            elif approval_type == "journal_entry":
                required_perm = Permissions.PAYMENT_APPROVAL_APPROVE
            elif approval_type == "bank_deposit":
                required_perm = Permissions.PAYMENT_APPROVAL_APPROVE
            elif approval_type == "payroll_batch":
                required_perm = Permissions.PAYROLL_APPROVAL_APPROVE
            elif approval_type == "commission_payment":
                required_perm = Permissions.COMMISSION_PAYMENT_APPROVAL_APPROVE
            elif approval_type == "commission_approval":
                required_perm = Permissions.COMMISSION_APPROVAL_APPROVE
            elif approval_type == "sales_quote":
                required_perm = Permissions.QUOTATION_APPROVAL_APPROVE
            elif approval_type == "bom_structure":
                required_perm = Permissions.BOM_APPROVAL_APPROVE

    # Check permission (allow if user has the specific permission OR the general common:update)
    if not (
        user_has_permission(current_user, required_perm[0], required_perm[1])
        or user_has_permission(current_user, Permissions.COMMON_UPDATE[0], Permissions.COMMON_UPDATE[1])
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Permission denied. Required: {required_perm[0]}:{required_perm[1]} or common:update",
        )

    # Delegate the status check and module dispatch to the centralized service
    # so the chat agent and the dashboard behave identically for every type.
    approval = centralized_approval_service.resolve_decision(
        db, approval_id, current_user, approve=True, remarks=request.remarks
    )
    return approval


@router.post(
    "/approvals/{approval_id}/reject",
    response_model=schemas.Approval,
    summary="Reject Request",
)
def reject_request(
    approval_id: RowId,
    request: ApprovalActionRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """
    Reject a pending approval request.
    Reason/remarks are required for rejection.
    """
    from .models import Approvals

    # Custom step-up authentication for approver override
    if bool(request.approver_username) != bool(request.approver_password):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Approver username and password must be given together")
    if request.approver_username and request.approver_password:
        from app.auth.service import AuthService
        from app.core.exceptions import AuthenticationError
        from app.auth import passcode_service

        _stepup_check(request.approver_username)
        try:
            current_user = passcode_service.verify_passcode_login(
                db, request.approver_username, request.approver_password, expiry_days=30
            )
        except HTTPException:
            try:
                current_user = AuthService().authenticate_user(db, request.approver_username, request.approver_password)
            except AuthenticationError:
                _stepup_failed(request.approver_username)
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Invalid approver credentials"
                )

    if not request.remarks:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Rejection reason is required",
        )

    # Lock the approval row to prevent concurrent approve/reject
    approval = (
        db.query(Approvals)
        .filter(Approvals.id == approval_id)
        .with_for_update()
        .first()
    )
    if not approval:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Approval record not found"
        )

    # Determine required permission based on approval_type
    required_perm = Permissions.COMMON_UPDATE  # Fallback
    if approval.approval_for:
        parts = approval.approval_for.split(":")
        if len(parts) >= 2:
            approval_type = parts[0]
            
            # Map approval_type to specific approve permission
            if approval_type == "sales_order":
                required_perm = Permissions.SO_APPROVAL_APPROVE
            elif approval_type == "sale_return":
                required_perm = Permissions.SALES_RETURN_APPROVAL_APPROVE
            elif approval_type == "purchase_order":
                required_perm = Permissions.PO_APPROVAL_APPROVE
            elif approval_type == "purchase_return":
                required_perm = Permissions.PURCHASE_RETURN_APPROVAL_APPROVE
            elif approval_type == "item_transfer":
                required_perm = Permissions.ITN_APPROVAL_APPROVE
            elif approval_type == "payment_voucher":
                required_perm = Permissions.PAYMENT_APPROVAL_APPROVE
            elif approval_type == "expense":
                required_perm = Permissions.EXPENSE_APPROVAL_APPROVE
            elif approval_type == "leave":
                required_perm = Permissions.LEAVE_APPROVAL_APPROVE
            elif approval_type == "reimbursement":
                required_perm = Permissions.REIMBURSEMENT_APPROVAL_APPROVE
            elif approval_type == "journal_entry":
                required_perm = Permissions.PAYMENT_APPROVAL_APPROVE
            elif approval_type == "bank_deposit":
                required_perm = Permissions.PAYMENT_APPROVAL_APPROVE
            elif approval_type == "payroll_batch":
                required_perm = Permissions.PAYROLL_APPROVAL_APPROVE
            elif approval_type == "commission_payment":
                required_perm = Permissions.COMMISSION_PAYMENT_APPROVAL_APPROVE
            elif approval_type == "commission_approval":
                required_perm = Permissions.COMMISSION_APPROVAL_APPROVE
            elif approval_type == "sales_quote":
                required_perm = Permissions.QUOTATION_APPROVAL_APPROVE
            elif approval_type == "bom_structure":
                required_perm = Permissions.BOM_APPROVAL_APPROVE

    # Check permission (allow if user has the specific permission OR the general common:update)
    if not (
        user_has_permission(current_user, required_perm[0], required_perm[1])
        or user_has_permission(current_user, Permissions.COMMON_UPDATE[0], Permissions.COMMON_UPDATE[1])
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Permission denied. Required: {required_perm[0]}:{required_perm[1]} or common:update",
        )

    # Delegate the status check and module dispatch to the centralized service
    # so the chat agent and the dashboard behave identically for every type.
    approval = centralized_approval_service.resolve_decision(
        db, approval_id, current_user, approve=False, remarks=request.remarks
    )
    return approval
