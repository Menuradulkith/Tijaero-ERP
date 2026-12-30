from datetime import date
from typing import Any, Dict, List, Optional

from app.common.site import MAIN_SITE
from app.auth.dependencies import (
    get_current_user,
    get_user_branch_codes,
    get_user_branch_filter,
    validate_branch_access,
)
from app.auth.models import User
from app.auth.rbac import Permissions, require_any_permission, require_permission, user_has_permission
from app.common.audit import AuditLog
from app.common import related_history
from app.db.session import get_db
from typing import Annotated, Literal
from fastapi import APIRouter, Depends, File, HTTPException, Path, Query, UploadFile, status
from sqlalchemy import desc
from app.modules.common.models import Country
from sqlalchemy.orm import Session

from . import schemas, service
from .lookup_access import SUPPLIER_LOOKUP_PERMISSIONS, trim_suppliers
from .models import GoodReceivedItems, GoodReceivedRejection, PurchasingReturnItems
from .models import PurchasingOrder, PurchasingOrderItems, GoodReceivedNote, Supplier, SupplierAdvancePayment, SupplierCreditsSettle, SupplierPayment
from .models import SupplierContactPerson, SupplierPaymentMethod, SupplierProduct
from app.modules.materials.models import MaterialSupplier

# Ids are int4 in Postgres; bound them so an out-of-range id is a 422, not a DB 500.
RowId = Annotated[int, Path(ge=1, le=2_147_483_647)]

# Ids are int4 in Postgres; bound them so an out-of-range id is a 422, not a DB 500.
RowId = Annotated[int, Path(ge=1, le=2_147_483_647)]

# Ids are int4 in Postgres; bound them so an out-of-range id is a 422, not a DB 500.
RowId = Annotated[int, Path(ge=1, le=2_147_483_647)]


def _ensure_order_branch(db: Session, user: User, order_id: int) -> None:
    """404 if the PO does not exist, 403 if it belongs to a branch the user cannot access."""
    row = db.query(PurchasingOrder.branch_code).filter(PurchasingOrder.id == order_id).first()
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Purchase order with id {order_id} not found")
    if not validate_branch_access(user, row.branch_code):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=f"Access denied to branch: {row.branch_code}")


def _ensure_row_branch(db: Session, user: User, model, row_id: int) -> None:
    """403 if the row belongs to a branch the user cannot access. A missing row falls
    through so the service raises its usual 404."""
    row = db.query(model.branch_code).filter(model.id == row_id).first()
    if row and not validate_branch_access(user, row.branch_code):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=f"Access denied to branch: {row.branch_code}")


router = APIRouter(prefix="/purchasing", tags=["purchasing"])


def _logged(db: Session, user: User, action: str, supplier_id: int, model, run, summary, row_id=None, other=None):
    """Run a supplier side-change (contact, payment method, product / item link) and log it in the supplier's history."""
    return related_history.logged(db, user, action, "supplier", supplier_id, model, run, summary,
                                  row_id=row_id, other=other, skip=("supplier_id",))


_label = related_history.label


def _user_display_name(user: User) -> str:
    full_name = f"{user.first_name or ''} {user.last_name or ''}".strip()
    return full_name or user.username


def _serialize_order_with_user_fields(
    order,
    created_by: Optional[int],
    approved_by: Optional[int],
    user_name_map: Dict[int, str],
    updated_by: Optional[int] = None,
    supplier_name_map: Optional[Dict[int, str]] = None,
    sales_quote_no_map: Optional[Dict[int, str]] = None,
    rejection_reason: Optional[str] = None,
) -> Dict[str, Any]:
    payload = schemas.PurchasingOrder.model_validate(order).model_dump()
    payload["created_by"] = created_by
    payload["created_by_name"] = user_name_map.get(created_by) if created_by else None
    payload["approved_by"] = approved_by
    payload["approved_by_name"] = user_name_map.get(approved_by) if approved_by else None
    payload["updated_by"] = updated_by
    payload["rejection_reason"] = rejection_reason
    payload["updated_by_name"] = user_name_map.get(updated_by) if updated_by else None
    if supplier_name_map and order.first_suppliers_id:
        payload["supplier_name"] = supplier_name_map.get(order.first_suppliers_id)
    if sales_quote_no_map and order.sales_quote_id:
        payload["sales_quote_no"] = sales_quote_no_map.get(order.sales_quote_id)
    return payload


def _enrich_purchase_orders_with_user_fields(
    db: Session, orders: List[Any]
) -> List[Dict[str, Any]]:
    if not orders:
        return []

    from app.modules.common.models import Approvals

    order_ids = [order.id for order in orders]
    approval_ids = [order.approval_id for order in orders if order.approval_id]

    created_by_map: Dict[int, int] = {}
    create_logs = (
        db.query(AuditLog.entity_id, AuditLog.user_id)
        .filter(
            AuditLog.entity_type == "purchase_order",
            AuditLog.action == "create",
            AuditLog.entity_id.in_(order_ids),
        )
        .order_by(AuditLog.entity_id.asc(), desc(AuditLog.timestamp))
        .all()
    )
    for entity_id, user_id in create_logs:
        if entity_id not in created_by_map and user_id:
            created_by_map[entity_id] = user_id

    # Last Modified By — the most recent audit log entry of any action,
    # mirroring created_by_map above. The model's own `updated_by` column is
    # never actually set anywhere in this module, so it can't be used here.
    updated_by_map: Dict[int, int] = {}
    all_logs = (
        db.query(AuditLog.entity_id, AuditLog.user_id)
        .filter(
            AuditLog.entity_type == "purchase_order",
            AuditLog.entity_id.in_(order_ids),
        )
        .order_by(AuditLog.entity_id.asc(), desc(AuditLog.timestamp))
        .all()
    )
    for entity_id, user_id in all_logs:
        if entity_id not in updated_by_map and user_id:
            updated_by_map[entity_id] = user_id

    approval_user_map: Dict[int, int] = {}
    rejection_reason_map: Dict[int, str] = {}
    if approval_ids:
        approval_records = (
            db.query(Approvals.id, Approvals.status, Approvals.status_changed_by, Approvals.remark)
            .filter(Approvals.id.in_(approval_ids))
            .all()
        )
        for approval_id, status_value, status_changed_by, remark in approval_records:
            if remark and status_value and str(status_value).lower() == "rejected":
                rejection_reason_map[approval_id] = remark
            if (
                status_changed_by
                and status_value
                and str(status_value).lower() in {"approved", "rejected"}
            ):
                approval_user_map[approval_id] = status_changed_by

    user_ids = set(created_by_map.values()) | set(approval_user_map.values()) | set(updated_by_map.values())
    user_name_map: Dict[int, str] = {}
    if user_ids:
        users = db.query(User).filter(User.id.in_(list(user_ids))).all()
        user_name_map = {user.id: _user_display_name(user) for user in users}

    return [
        _serialize_order_with_user_fields(
            order,
            created_by=created_by_map.get(order.id),
            approved_by=approval_user_map.get(order.approval_id)
            if order.approval_id
            else None,
            user_name_map=user_name_map,
            updated_by=updated_by_map.get(order.id),
            supplier_name_map=_get_supplier_name_map(db, orders),
            sales_quote_no_map=_get_sales_quote_no_map(db, orders),
            rejection_reason=rejection_reason_map.get(order.approval_id) if order.approval_id else None,
        )
        for order in orders
    ]


def _get_supplier_name_map(db: Session, orders) -> Dict[int, str]:
    """Batch-lookup supplier names for a list of POs."""
    supplier_ids = list({o.first_suppliers_id for o in orders if o.first_suppliers_id})
    if not supplier_ids:
        return {}
    rows = db.query(Supplier.id, Supplier.company_name).filter(Supplier.id.in_(supplier_ids)).all()
    return {r.id: r.company_name for r in rows}


def _get_sales_quote_no_map(db: Session, orders) -> Dict[int, str]:
    """Batch-lookup quote numbers for POs sourced from a Sales Quotation."""
    from app.modules.sales.quotation_models import SalesQuote

    quote_ids = list({o.sales_quote_id for o in orders if o.sales_quote_id})
    if not quote_ids:
        return {}
    rows = db.query(SalesQuote.id, SalesQuote.quote_no).filter(SalesQuote.id.in_(quote_ids)).all()
    return {r.id: r.quote_no for r in rows}


def _enrich_grns(db: Session, grns: List[Any]) -> List[Dict[str, Any]]:
    """Add po_no, supplier_name, created_by_name and the PO's approver/date to GRN list responses."""
    if not grns:
        return []
    from app.modules.common.models import Approvals

    po_ids = list({g.purchasingorders_id for g in grns if g.purchasingorders_id})
    po_map: Dict[int, Any] = {}
    if po_ids:
        pos = db.query(
            PurchasingOrder.id,
            PurchasingOrder.purchasing_order_no,
            PurchasingOrder.first_suppliers_id,
            PurchasingOrder.approval_id,
        ).filter(PurchasingOrder.id.in_(po_ids)).all()
        po_map = {p.id: p for p in pos}
    supplier_ids = list({p.first_suppliers_id for p in po_map.values() if p.first_suppliers_id})
    supplier_map: Dict[int, str] = {}
    if supplier_ids:
        rows = db.query(Supplier.id, Supplier.company_name).filter(Supplier.id.in_(supplier_ids)).all()
        supplier_map = {r.id: r.company_name for r in rows}
    approval_ids = list({p.approval_id for p in po_map.values() if p.approval_id})
    approval_map: Dict[int, Any] = {}
    if approval_ids:
        rows = (
            db.query(Approvals.id, Approvals.status, Approvals.status_changed_by, Approvals.updated_at)
            .filter(Approvals.id.in_(approval_ids))
            .all()
        )
        approval_map = {r.id: r for r in rows if str(r.status or "").lower() == "approved"}
    user_ids = {g.created_by for g in grns if g.created_by} | {
        a.status_changed_by for a in approval_map.values() if a.status_changed_by
    }
    user_name_map: Dict[int, str] = {}
    if user_ids:
        users = db.query(User).filter(User.id.in_(list(user_ids))).all()
        user_name_map = {u.id: _user_display_name(u) for u in users}
    from sqlalchemy import func

    grn_nos = [g.good_received_no for g in grns if g.good_received_no]
    received: Dict[str, Any] = {}
    if grn_nos:
        rows = (
            db.query(
                GoodReceivedItems.good_received_note,
                func.coalesce(func.sum(GoodReceivedItems.quantity), 0),
                func.coalesce(func.sum(GoodReceivedItems.quantity * PurchasingOrderItems.unit_price), 0),
            )
            .join(PurchasingOrderItems, PurchasingOrderItems.id == GoodReceivedItems.purchasing_order_items_id)
            .filter(GoodReceivedItems.good_received_note.in_(grn_nos), GoodReceivedItems.active.is_(True))
            .group_by(GoodReceivedItems.good_received_note)
            .all()
        )
        received = {r[0]: (int(r[1]), r[2]) for r in rows}
    rejected: Dict[int, int] = {}
    rejected_rows = (
        db.query(GoodReceivedRejection.good_received_note_id, func.coalesce(func.sum(GoodReceivedRejection.quantity), 0))
        .filter(GoodReceivedRejection.good_received_note_id.in_([g.id for g in grns]))
        .group_by(GoodReceivedRejection.good_received_note_id)
        .all()
    )
    rejected = {r[0]: int(r[1]) for r in rejected_rows}
    results = []
    for g in grns:
        payload = schemas.GoodReceivedNote.model_validate(g).model_dump()
        units, value = received.get(g.good_received_no, (0, 0))
        payload["units_received"] = units
        payload["total_value"] = value
        payload["units_rejected"] = rejected.get(g.id, 0)
        payload["created_by_name"] = user_name_map.get(g.created_by) if g.created_by else None
        po = po_map.get(g.purchasingorders_id)
        if po:
            payload["po_no"] = po.purchasing_order_no
            payload["supplier_name"] = supplier_map.get(po.first_suppliers_id)
            approval = approval_map.get(po.approval_id) if po.approval_id else None
            if approval:
                payload["po_approved_by_name"] = (
                    user_name_map.get(approval.status_changed_by) if approval.status_changed_by else None
                )
                payload["po_approved_date"] = approval.updated_at
        results.append(payload)
    return results


def _enrich_purchase_returns(db: Session, returns: List[Any]) -> List[Dict[str, Any]]:
    """Add grn_no, po_no, supplier_name and created_by_name to PurchaseReturn list responses."""
    if not returns:
        return []
    grn_ids = list({r.goodreceivednote_id for r in returns if r.goodreceivednote_id})
    grn_map: Dict[int, Any] = {}
    if grn_ids:
        grns = db.query(
            GoodReceivedNote.id, GoodReceivedNote.good_received_no, GoodReceivedNote.purchasingorders_id
        ).filter(GoodReceivedNote.id.in_(grn_ids)).all()
        grn_map = {g.id: g for g in grns}
    po_ids = list({g.purchasingorders_id for g in grn_map.values() if g.purchasingorders_id})
    po_map: Dict[int, Any] = {}
    if po_ids:
        pos = db.query(
            PurchasingOrder.id, PurchasingOrder.purchasing_order_no, PurchasingOrder.first_suppliers_id
        ).filter(PurchasingOrder.id.in_(po_ids)).all()
        po_map = {p.id: p for p in pos}
    supplier_ids = list({p.first_suppliers_id for p in po_map.values() if p.first_suppliers_id})
    supplier_map: Dict[int, str] = {}
    if supplier_ids:
        rows = db.query(Supplier.id, Supplier.company_name).filter(Supplier.id.in_(supplier_ids)).all()
        supplier_map = {r.id: r.company_name for r in rows}
    user_ids = list({r.created_by for r in returns if r.created_by})
    user_name_map: Dict[int, str] = {}
    if user_ids:
        users = db.query(User).filter(User.id.in_(user_ids)).all()
        user_name_map = {u.id: _user_display_name(u) for u in users}
    from sqlalchemy import func

    totals = {
        row[0]: (int(row[1]), row[2])
        for row in db.query(
            PurchasingReturnItems.purchasingreturn_id,
            func.coalesce(func.sum(PurchasingReturnItems.quantity), 0),
            func.coalesce(func.sum(PurchasingReturnItems.quantity * PurchasingReturnItems.return_price), 0),
        )
        .filter(PurchasingReturnItems.purchasingreturn_id.in_([r.id for r in returns]))
        .group_by(PurchasingReturnItems.purchasingreturn_id)
        .all()
    }
    results = []
    for r in returns:
        payload = schemas.PurchasingReturn.model_validate(r).model_dump()
        payload["total_quantity"], payload["total_amount"] = totals.get(r.id, (0, 0))
        payload["created_by_name"] = user_name_map.get(r.created_by) if r.created_by else None
        grn = grn_map.get(r.goodreceivednote_id)
        if grn:
            payload["grn_no"] = grn.good_received_no
            po = po_map.get(grn.purchasingorders_id)
            if po:
                payload["po_no"] = po.purchasing_order_no
                payload["supplier_name"] = supplier_map.get(po.first_suppliers_id)
        results.append(payload)
    return results


def _enrich_single_purchase_order_with_user_fields(
    db: Session, order: Any
) -> Dict[str, Any]:
    enriched = _enrich_purchase_orders_with_user_fields(db, [order])
    if not enriched:
        return schemas.PurchasingOrder.model_validate(order).model_dump()

    order_payload = enriched[0]
    if hasattr(order, "items") and order.items is not None:
        order_payload["items"] = [
            schemas.PurchasingOrderItem.model_validate(item).model_dump()
            for item in order.items
        ]
    return order_payload


# ── Statistics endpoint ────────────────────────────────────────────────────
@router.get(
    "/statistics",
    response_model=Dict[str, Any],
    summary="Get Purchasing Statistics",
)
def get_purchasing_statistics(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(*Permissions.PURCHASING_DASHBOARD_VIEW)),
    user_branches: Optional[List[str]] = Depends(get_user_branch_filter),
    branch_code: Optional[str] = Query(
        None, description="Filter statistics by a specific branch"
    ),
):
    """Get purchasing statistics for dashboard."""
    if branch_code:
        if user_branches and branch_code not in user_branches:
            effective_branches = ["__none__"]
        else:
            effective_branches = [branch_code]
    else:
        effective_branches = user_branches
    return service.get_purchasing_statistics(db, effective_branches)


@router.post(
    "/suppliers",
    response_model=schemas.Supplier,
    status_code=status.HTTP_201_CREATED,
)
def create_supplier(
    supplier: schemas.SupplierCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(*Permissions.SUPPLIER_CREATE)),
):

    supplier_service = service.SupplierService(db)
    return supplier_service.create_supplier(supplier, created_by=current_user.id)


@router.get(
    "/suppliers/paged",
    response_model=schemas.Page[schemas.Supplier],
    summary="Paged supplier list (server-side search, filter, sort)",
)
def list_suppliers_paged(
    page: int = Query(0, ge=0, le=1_000_000),
    size: int = Query(25, ge=1, le=200),
    q: Optional[str] = Query(None, max_length=255),
    active: Optional[bool] = None,
    country_id: Optional[int] = Query(None, ge=1, le=2_147_483_647),
    sort_by: Optional[str] = Query(None, max_length=40),
    order: Literal["asc", "desc"] = Query("asc"),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(*Permissions.SUPPLIER_VIEW)),
):
    return service.SupplierService(db).list_suppliers_page(
        page, size, q=q, active=active, country_id=country_id, sort_by=sort_by, order=order
    )


@router.get(
    "/suppliers/{supplier_id}",
    response_model=schemas.Supplier,
)
def get_supplier(
    supplier_id: RowId,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(*Permissions.SUPPLIER_VIEW)),
):

    supplier_service = service.SupplierService(db)
    return supplier_service.get_supplier(supplier_id)


@router.get(
    "/suppliers/{supplier_id}/activity-log",
    response_model=List[schemas.SupplierActivityLogEntry],
)
def get_supplier_activity_log(
    supplier_id: RowId,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(*Permissions.SUPPLIER_VIEW)),
):
    supplier_service = service.SupplierService(db)
    return supplier_service.get_activity_log(supplier_id)


@router.get(
    "/suppliers",
    response_model=List[schemas.Supplier],
)
def list_suppliers(
    active: Optional[bool] = None,
    country_id: Optional[int] = Query(None, ge=1, le=2_147_483_647),
    search: Optional[str] = Query(None, max_length=255),
    min_credit_limit: Optional[int] = Query(None, ge=0, le=2_147_483_647),
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=100000),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_any_permission(*SUPPLIER_LOOKUP_PERMISSIONS)),
):
    supplier_service = service.SupplierService(db)
    filters = schemas.SupplierListFilter(
        active=active,
        country_id=country_id,
        search=search,
        min_credit_limit=min_credit_limit,
        skip=skip,
        limit=limit,
    )
    # PO / GRN users without suppliers:view get a trimmed record (see lookup_access.py)
    return trim_suppliers(current_user, supplier_service.list_suppliers(filters))



@router.patch(
    "/suppliers/{supplier_id}",
    response_model=schemas.Supplier,
)
def update_supplier(
    supplier_id: RowId,
    supplier_update: schemas.SupplierUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(
        require_any_permission(Permissions.SUPPLIER_CREATE, Permissions.SUPPLIER_UPDATE)
    ),
):
    supplier_service = service.SupplierService(db)
    return supplier_service.update_supplier(supplier_id, supplier_update, updated_by=current_user.id)


@router.post(
    "/suppliers/{supplier_id}/logo",
    response_model=schemas.Supplier,
)
def upload_supplier_logo(
    supplier_id: RowId,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(
        require_any_permission(Permissions.SUPPLIER_CREATE, Permissions.SUPPLIER_UPDATE)
    ),
):
    from app.common.file_storage import save_image

    relative_path = save_image(file, subdir="suppliers")
    supplier_service = service.SupplierService(db)
    return supplier_service.update_logo(supplier_id, relative_path, user_id=current_user.id)


@router.delete(
    "/suppliers/{supplier_id}/logo",
    response_model=schemas.Supplier,
)
def remove_supplier_logo(
    supplier_id: RowId,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(*Permissions.SUPPLIER_UPDATE)),
):
    supplier_service = service.SupplierService(db)
    return supplier_service.remove_logo(supplier_id, user_id=current_user.id)


@router.get(
    "/suppliers/{supplier_id}/payment-methods",
    response_model=List[schemas.SupplierPaymentMethod],
)
def list_supplier_payment_methods(
    supplier_id: RowId,
    active_only: bool = Query(False, description="Only active methods (for pickers on other pages)"),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(*Permissions.SUPPLIER_VIEW)),
):
    return service.SupplierPaymentMethodService(db).list_payment_methods(supplier_id, active_only=active_only)


@router.post(
    "/suppliers/{supplier_id}/payment-methods",
    response_model=schemas.SupplierPaymentMethod,
    status_code=status.HTTP_201_CREATED,
)
def create_supplier_payment_method(
    supplier_id: RowId,
    payload: schemas.SupplierPaymentMethodCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(
        require_any_permission(Permissions.SUPPLIER_CREATE, Permissions.SUPPLIER_UPDATE)
    ),
):
    return _logged(db, current_user, "payment_method_added", supplier_id, SupplierPaymentMethod,
                   lambda: service.SupplierPaymentMethodService(db).create_payment_method(supplier_id, payload),
                   lambda r: f"Payment method: {r.method_type}")


@router.patch(
    "/suppliers/{supplier_id}/payment-methods/{method_id}",
    response_model=schemas.SupplierPaymentMethod,
)
def update_supplier_payment_method(
    supplier_id: RowId,
    method_id: RowId,
    payload: schemas.SupplierPaymentMethodUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(
        require_any_permission(Permissions.SUPPLIER_CREATE, Permissions.SUPPLIER_UPDATE)
    ),
):
    return _logged(db, current_user, "payment_method_updated", supplier_id, SupplierPaymentMethod,
                   lambda: service.SupplierPaymentMethodService(db).update_payment_method(supplier_id, method_id, payload),
                   lambda r: f"Payment method: {r.method_type}", row_id=method_id)


@router.get(
    "/suppliers/{supplier_id}/contact-persons",
    response_model=List[schemas.SupplierContactPerson],
)
def list_supplier_contact_persons(
    supplier_id: RowId,
    active_only: bool = Query(False, description="Only active contact persons (for popups on other pages)"),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(*Permissions.SUPPLIER_VIEW)),
):
    return service.SupplierContactPersonService(db).list_contacts(supplier_id, active_only=active_only)


@router.post(
    "/suppliers/{supplier_id}/contact-persons",
    response_model=schemas.SupplierContactPerson,
    status_code=status.HTTP_201_CREATED,
)
def create_supplier_contact_person(
    supplier_id: RowId,
    payload: schemas.SupplierContactPersonCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(
        require_any_permission(Permissions.SUPPLIER_CREATE, Permissions.SUPPLIER_UPDATE)
    ),
):
    return _logged(db, current_user, "contact_added", supplier_id, SupplierContactPerson,
                   lambda: service.SupplierContactPersonService(db).create_contact(supplier_id, payload),
                   lambda r: f"Contact person: {r.full_name}")


@router.patch(
    "/suppliers/{supplier_id}/contact-persons/{contact_id}",
    response_model=schemas.SupplierContactPerson,
)
def update_supplier_contact_person(
    supplier_id: RowId,
    contact_id: RowId,
    payload: schemas.SupplierContactPersonUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(
        require_any_permission(Permissions.SUPPLIER_CREATE, Permissions.SUPPLIER_UPDATE)
    ),
):
    return _logged(db, current_user, "contact_updated", supplier_id, SupplierContactPerson,
                   lambda: service.SupplierContactPersonService(db).update_contact(supplier_id, contact_id, payload),
                   lambda r: f"Contact person: {r.full_name}", row_id=contact_id)


@router.get(
    "/suppliers/{supplier_id}/products",
    response_model=List[schemas.SupplierProduct],
)
def list_supplier_products(
    supplier_id: RowId,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_any_permission(*SUPPLIER_LOOKUP_PERMISSIONS)),
):
    return service.SupplierProductService(db).list_by_supplier(supplier_id)


@router.post(
    "/suppliers/{supplier_id}/products",
    response_model=schemas.SupplierProduct,
    status_code=status.HTTP_201_CREATED,
)
def create_supplier_product(
    supplier_id: RowId,
    payload: schemas.SupplierProductCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(
        require_any_permission(
            Permissions.SUPPLIER_CREATE,
            Permissions.SUPPLIER_UPDATE,
            Permissions.PRODUCT_CREATE,
            Permissions.PRODUCT_UPDATE,
        )
    ),
):
    return _logged(db, current_user, "product_link_added", supplier_id, SupplierProduct,
                   lambda: service.SupplierProductService(db).create_mapping(supplier_id, payload),
                   lambda r: f"Product: {_label(db, 'products', r.product_id)}",
                   other=lambda r: ("product", r.product_id, f"Supplier: {_label(db, 'supplier', supplier_id)}"))


@router.patch(
    "/suppliers/{supplier_id}/products/{mapping_id}",
    response_model=schemas.SupplierProduct,
)
def update_supplier_product(
    supplier_id: RowId,
    mapping_id: RowId,
    payload: schemas.SupplierProductUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(
        require_any_permission(
            Permissions.SUPPLIER_CREATE,
            Permissions.SUPPLIER_UPDATE,
            Permissions.PRODUCT_CREATE,
            Permissions.PRODUCT_UPDATE,
        )
    ),
):
    return _logged(db, current_user, "product_link_updated", supplier_id, SupplierProduct,
                   lambda: service.SupplierProductService(db).update_mapping(supplier_id, mapping_id, payload),
                   lambda r: f"Product: {_label(db, 'products', r.product_id)}", row_id=mapping_id,
                   other=lambda r: ("product", r.product_id, f"Supplier: {_label(db, 'supplier', supplier_id)}"))


# ==================== Supplier price list on Item Catalog items ====================
# The supplier side of material_suppliers (the item's Suppliers tab). Purchase
# orders buy items at these prices; /suppliers/{id}/products stays for history.

_SUPPLIER_ITEM_WRITE = (
    Permissions.SUPPLIER_CREATE,
    Permissions.SUPPLIER_UPDATE,
    Permissions.PRODUCT_CREATE,
    Permissions.PRODUCT_UPDATE,
)


@router.get(
    "/suppliers/{supplier_id}/items",
    response_model=List[schemas.SupplierItem],
)
def list_supplier_items(
    supplier_id: RowId,
    active_only: bool = False,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_any_permission(*SUPPLIER_LOOKUP_PERMISSIONS)),
):
    return service.SupplierItemService(db).list_items(supplier_id, active_only=active_only)


@router.post(
    "/suppliers/{supplier_id}/items",
    response_model=schemas.SupplierItem,
    status_code=status.HTTP_201_CREATED,
)
def create_supplier_item(
    supplier_id: RowId,
    payload: schemas.SupplierItemCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_any_permission(*_SUPPLIER_ITEM_WRITE)),
):
    return _logged(db, current_user, "item_link_added", supplier_id, MaterialSupplier,
                   lambda: service.SupplierItemService(db).create_item(supplier_id, payload),
                   lambda r: f"Item: {_label(db, 'materials', r.material_id)}",
                   other=lambda r: ("material", r.material_id, f"Supplier: {_label(db, 'supplier', supplier_id)}"))


@router.put(
    "/suppliers/{supplier_id}/items/{link_id}",
    response_model=schemas.SupplierItem,
)
def update_supplier_item(
    supplier_id: RowId,
    link_id: RowId,
    payload: schemas.SupplierItemUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_any_permission(*_SUPPLIER_ITEM_WRITE)),
):
    return _logged(db, current_user, "item_link_updated", supplier_id, MaterialSupplier,
                   lambda: service.SupplierItemService(db).update_item(supplier_id, link_id, payload),
                   lambda r: f"Item: {_label(db, 'materials', r.material_id)}", row_id=link_id,
                   other=lambda r: ("material", r.material_id, f"Supplier: {_label(db, 'supplier', supplier_id)}"))


@router.get(
    "/orders/daily-limit/{branch_code}",
    response_model=schemas.DailyPOLimitCheck,
    dependencies=[Depends(require_permission(*Permissions.PURCHASE_ORDER_VIEW))],
)
def check_daily_po_limit(
    branch_code: Annotated[str, Path(min_length=1, max_length=200)],
    check_date: Optional[date] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if not validate_branch_access(current_user, branch_code):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=f"Access denied to branch: {branch_code}")
    order_service = service.PurchasingOrderService(db)
    return order_service.check_daily_limit(branch_code, check_date)


def _id_list(values: Optional[List[str]], name: str) -> List[int]:
    """Ids from a query parameter given as a comma list and/or repeated."""
    try:
        ids = [int(p) for v in (values or []) for p in v.split(",") if p.strip()]
    except ValueError:
        raise HTTPException(status_code=422, detail=f"{name} must be a comma-separated list of integers")
    if len(ids) > 200 or any(i < 1 or i > 2_147_483_647 for i in ids):
        raise HTTPException(status_code=422, detail=f"{name} must hold at most 200 ids between 1 and 2147483647")
    return ids


def _ids_param(product_ids: Optional[List[str]], material_ids: Optional[List[str]]):
    if not product_ids and not material_ids:
        raise HTTPException(status_code=422, detail="Send material_ids (items) or product_ids")
    if product_ids and material_ids:
        raise HTTPException(status_code=422, detail="Send either material_ids or product_ids, not both")
    if material_ids:
        return "material", _id_list(material_ids, "material_ids")
    return "product", _id_list(product_ids, "product_ids")


@router.get(
    "/orders/available-stock",
    dependencies=[Depends(require_permission(*Permissions.PURCHASE_ORDER_VIEW))],
)
def get_available_stock_for_products(
    branch_code: Annotated[str, Query(min_length=1, max_length=200)] = MAIN_SITE,
    product_ids: Annotated[Optional[List[str]], Query()] = None,
    material_ids: Annotated[Optional[List[str]], Query()] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Available stock quantity at a branch — lets the PO creation wizard show
    what's already in stock before the user orders more. `material_ids` (items)
    returns {material_id: qty}; the older `product_ids` returns {product_id: qty}.
    Either is a comma-separated list and/or a repeated parameter."""
    if not validate_branch_access(current_user, branch_code):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=f"Access denied to branch: {branch_code}")
    kind, ids = _ids_param(product_ids, material_ids)
    order_service = service.PurchasingOrderService(db)
    if kind == "material":
        return order_service.get_available_stock_by_material(ids, branch_code)
    return order_service.get_available_stock_by_product(ids, branch_code)


@router.get(
    "/orders/in-transit",
    dependencies=[Depends(require_permission(*Permissions.PURCHASE_ORDER_VIEW))],
)
def get_in_transit_for_products(
    branch_code: Annotated[str, Query(min_length=1, max_length=200)] = MAIN_SITE,
    product_ids: Annotated[Optional[List[str]], Query()] = None,
    material_ids: Annotated[Optional[List[str]], Query()] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Units per product still on their way at a branch (ordered on approved
    POs, not yet received) — shown next to Available Qty in the PO creation
    wizard so the user doesn't re-order what is already coming."""
    if not validate_branch_access(current_user, branch_code):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=f"Access denied to branch: {branch_code}")
    kind, ids = _ids_param(product_ids, material_ids)
    if kind == "material":
        return service.PurchasingOrderService(db).get_in_transit_by_material(ids, branch_code)
    return service.PurchasingOrderService(db).get_in_transit_by_product(ids, branch_code)


@router.post(
    "/orders",
    response_model=schemas.PurchasingOrderWithItems,
    status_code=status.HTTP_201_CREATED,
)
def create_purchase_order(
    order: schemas.PurchasingOrderCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(*Permissions.PURCHASE_ORDER_CREATE)),
):
    # Validate user has access to the specified branch
    if not validate_branch_access(current_user, order.branch_code):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Access denied to branch: {order.branch_code}",
        )
    order_service = service.PurchasingOrderService(db)
    created = order_service.create_order(order, created_by=current_user.id)

    # Notify the branch (everyone but the creator) about the new purchase order.
    from app.modules.notifications import dispatcher as notify

    notify.branch(
        created.branch_code,
        title="Purchase Order Created",
        message=f"PO {created.purchasing_order_no} was created.",
        notification_type=notify.INFO,
        category=notify.PURCHASING,
        action_url="/purchasing/orders",
        exclude_user_id=current_user.id,
    )
    return _enrich_single_purchase_order_with_user_fields(db, created)


@router.post(
    "/orders/batch",
    response_model=schemas.PurchasingOrderBatchResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_purchase_order_batch(
    payload: schemas.PurchasingOrderBatchCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(*Permissions.PURCHASE_ORDER_CREATE)),
):
    """
    Product-first, multi-supplier PO checkout: the frontend has already
    grouped the cart's line items by the supplier chosen for each product,
    and sends one group per supplier here. Creates one PurchasingOrder per
    group in a single transaction, all tagged with the same purchase_batch_id.
    """
    for group in payload.groups:
        if not validate_branch_access(current_user, group.branch_code):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Access denied to branch: {group.branch_code}",
            )

    order_service = service.PurchasingOrderService(db)
    batch_id, created_orders = order_service.create_order_batch(
        payload.groups, created_by=current_user.id
    )

    from app.modules.notifications import dispatcher as notify

    po_numbers = ", ".join(o.purchasing_order_no for o in created_orders)
    notify.branch(
        created_orders[0].branch_code,
        title="Purchase Orders Created",
        message=f"{len(created_orders)} purchase order(s) created from one purchase: {po_numbers}.",
        notification_type=notify.INFO,
        category=notify.PURCHASING,
        action_url="/purchasing/orders",
        exclude_user_id=current_user.id,
    )

    return schemas.PurchasingOrderBatchResponse(purchase_batch_id=batch_id, orders=created_orders)


# ==================== Procurement Queue (TOP page) ====================


@router.post(
    "/procurement-queue",
    response_model=List[schemas.ProcurementQueueItem],
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_permission(*Permissions.PURCHASE_ORDER_CREATE))],
)
def add_to_procurement_queue(
    payload: schemas.ProcurementQueueItemBatchCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(*Permissions.PURCHASE_ORDER_CREATE)),
    user_branches: Optional[List[str]] = Depends(get_user_branch_filter),
):
    """Queue quotation items (with a supplier already chosen) for the TOP
    page, ahead of actually creating purchase orders for them. Only approved
    quotations of the caller's branches can be queued; the response lists the
    caller's own branches' queue only."""
    queue_service = service.ProcurementQueueService(db)
    queue_service.add_to_queue(payload.items, added_by=current_user.id, allowed_branches=user_branches)
    return queue_service.list_queue(branch_codes=user_branches)


@router.get(
    "/procurement-queue",
    response_model=List[schemas.ProcurementQueueItem],
    dependencies=[Depends(require_permission(*Permissions.PURCHASE_ORDER_VIEW))],
)
def list_procurement_queue(
    db: Session = Depends(get_db),
    user_branches: Optional[List[str]] = Depends(get_user_branch_filter),
):
    return service.ProcurementQueueService(db).list_queue(branch_codes=user_branches)


@router.delete(
    "/procurement-queue/{queue_item_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_permission(*Permissions.PURCHASE_ORDER_CREATE))],
)
def remove_from_procurement_queue(
    queue_item_id: RowId,
    db: Session = Depends(get_db),
    user_branches: Optional[List[str]] = Depends(get_user_branch_filter),
):
    service.ProcurementQueueService(db).remove_from_queue(queue_item_id, allowed_branches=user_branches)
    return None


@router.get(
    "/orders/paged",
    response_model=schemas.Page[schemas.PurchasingOrder],
    summary="Paged purchase order list (server-side search, filter, sort)",
    dependencies=[Depends(require_permission(*Permissions.PURCHASE_ORDER_VIEW))],
)
def list_purchase_orders_paged(
    page: int = Query(0, ge=0, le=1_000_000),
    size: int = Query(25, ge=1, le=200),
    q: Optional[str] = Query(None, max_length=255),
    status_filter: Optional[str] = Query(None, alias="status", max_length=30),
    supplier_id: Optional[int] = Query(None, ge=1, le=2_147_483_647),
    branch_code: Optional[str] = Query(None, max_length=200),
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    batch_id: Optional[str] = Query(None, max_length=36),
    requested_by: Optional[str] = Query(None, max_length=100),
    added_from: Optional[date] = None,
    added_to: Optional[date] = None,
    sort_by: Optional[str] = Query(None, max_length=40),
    order: Literal["asc", "desc"] = Query("desc"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    user_branches: Optional[List[str]] = Depends(get_user_branch_filter),
):
    if branch_code and user_branches is not None and branch_code not in user_branches:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=f"Access denied to branch: {branch_code}")
    filters = schemas.PurchaseOrderListFilter(
        status=status_filter, supplier_id=supplier_id, branch_code=branch_code, branch_codes=user_branches,
        date_from=date_from, date_to=date_to, search=q, batch_id=batch_id,
        requested_by=requested_by, added_from=added_from, added_to=added_to,
    )
    rows, total = service.PurchasingOrderService(db).list_orders_page(filters, page, size, sort_by, order)
    return {
        "items": _enrich_purchase_orders_with_user_fields(db, rows), "total": total,
        "page": page, "size": size, "pages": -(-total // size),
    }


@router.get(
    "/orders/{order_id}",
    response_model=schemas.PurchasingOrderWithItems,
    dependencies=[Depends(require_permission(*Permissions.PURCHASE_ORDER_VIEW))],
)
def get_purchase_order(
    order_id: RowId,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _ensure_order_branch(db, current_user, order_id)
    order_service = service.PurchasingOrderService(db)
    order = order_service.get_order(order_id)
    return _enrich_single_purchase_order_with_user_fields(db, order)


@router.get(
    "/orders",
    response_model=List[schemas.PurchasingOrder],
    dependencies=[Depends(require_permission(*Permissions.PURCHASE_ORDER_VIEW))],
)
def list_purchase_orders(
    status_filter: Optional[str] = Query(None, alias="status", max_length=30),
    supplier_id: Optional[int] = Query(None, ge=1, le=2_147_483_647),
    branch_code: Optional[str] = Query(None, max_length=200),
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    batch_id: Optional[str] = Query(None, max_length=36),
    for_grn: bool = False,
    skip: int = Query(0, ge=0, le=10_000_000),
    limit: int = Query(100, ge=1, le=100000),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    user_branches: Optional[List[str]] = Depends(get_user_branch_filter),
):
    # Apply branch-based access control
    # If user requested a specific branch, validate they have access
    if branch_code:
        if user_branches is not None and branch_code not in user_branches:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Access denied to branch: {branch_code}",
            )
        filter_branch = branch_code
    else:
        # If no branch specified, filter by user's allowed branches
        # For superusers (user_branches is None), don't filter
        filter_branch = None

    order_service = service.PurchasingOrderService(db)
    filters = schemas.PurchaseOrderListFilter(
        status=status_filter,
        supplier_id=supplier_id,
        branch_code=filter_branch,
        branch_codes=user_branches,  # Pass list of allowed branches for filtering
        date_from=date_from,
        date_to=date_to,
        batch_id=batch_id,
        for_grn=for_grn,
        skip=skip,
        limit=limit,
    )
    orders = order_service.list_orders(filters)
    return _enrich_purchase_orders_with_user_fields(db, orders)


@router.patch(
    "/orders/{order_id}",
    response_model=schemas.PurchasingOrder,
)
def update_purchase_order(
    order_id: RowId,
    order_update: schemas.PurchasingOrderUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(*Permissions.PURCHASE_ORDER_UPDATE)),
):
    _ensure_order_branch(db, current_user, order_id)
    if order_update.branch_code and not validate_branch_access(current_user, order_update.branch_code):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=f"Access denied to branch: {order_update.branch_code}")
    order_service = service.PurchasingOrderService(db)
    return order_service.update_order(order_id, order_update, updated_by=current_user.id)


@router.post(
    "/orders/{order_id}/submit",
    response_model=schemas.PurchasingOrder,
    summary="Submit a draft purchase order for approval",
)
def submit_purchase_order(
    order_id: RowId,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_any_permission(Permissions.PURCHASE_ORDER_CREATE, Permissions.PURCHASE_ORDER_UPDATE)),
):
    _ensure_order_branch(db, current_user, order_id)
    return service.PurchasingOrderService(db).submit_order(order_id, user_id=current_user.id)


@router.post(
    "/orders/{order_id}/cancel",
    response_model=schemas.PurchasingOrder,
)
def cancel_purchase_order(
    order_id: RowId,
    payload: schemas.PurchasingOrderCancelRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(*Permissions.PURCHASE_ORDER_UPDATE)),
):
    _ensure_order_branch(db, current_user, order_id)
    order_service = service.PurchasingOrderService(db)
    return order_service.cancel_order(order_id, payload.reason, user_id=current_user.id)


@router.post(
    "/orders/{order_id}/short-close",
    response_model=schemas.PurchasingOrder,
)
def short_close_purchase_order(
    order_id: RowId,
    payload: schemas.PurchasingOrderShortCloseRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(*Permissions.PURCHASE_ORDER_UPDATE)),
):
    _ensure_order_branch(db, current_user, order_id)
    order_service = service.PurchasingOrderService(db)
    return order_service.short_close_order(order_id, payload.reason, user_id=current_user.id)


@router.post(
    "/orders/check-credit",
    response_model=schemas.POCreditCheckResponse,
    dependencies=[Depends(require_permission(*Permissions.PURCHASE_ORDER_VIEW))],
)
def check_po_credit(
    supplier_id: int = Query(..., ge=1, le=2_147_483_647, description="Supplier ID"),
    po_value: float = Query(..., ge=0, le=1e12, allow_inf_nan=False, description="Total PO value"),
    payment_method: str = Query("Credit", max_length=30, description="Payment method (Credit/Cash)"),
    po_id: Optional[int] = Query(None, ge=1, le=2_147_483_647, description="PO ID to exclude from pending credits (used when re-checking an existing PO)"),
    db: Session = Depends(get_db)
):
    from decimal import Decimal

    return supplier_credit_service.check_po_credit(
        db, supplier_id, Decimal(str(po_value)), payment_method,
        exclude_po_id=po_id
    )


@router.post(
    "/grn/check-credit",
    response_model=schemas.GRNCreditCheckResponse,
    dependencies=[Depends(require_permission(*Permissions.GRN_VIEW))],
)
def check_grn_credit(
    supplier_id: int = Query(..., ge=1, le=2_147_483_647, description="Supplier ID"),
    grn_value: float = Query(..., ge=0, le=1e12, allow_inf_nan=False, description="Total GRN value"),
    po_id: Optional[int] = Query(None, ge=1, le=2_147_483_647, description="Purchase Order ID"),
    allow_override: bool = Query(False, description="Allow override if over limit"),
    db: Session = Depends(get_db),
):

    from decimal import Decimal

    return supplier_credit_service.check_grn_credit(
        db, supplier_id, Decimal(str(grn_value)), po_id, allow_override
    )


@router.get(
    "/suppliers/{supplier_id}/orders",
    response_model=List[schemas.PurchasingOrder],
    dependencies=[Depends(require_permission(*Permissions.PURCHASE_ORDER_VIEW))],
)
def get_supplier_orders(
    supplier_id: RowId,
    skip: int = Query(0, ge=0, le=10_000_000),
    limit: int = Query(100, ge=1, le=100000),
    db: Session = Depends(get_db),
    user_branches: Optional[List[str]] = Depends(get_user_branch_filter),
):
    order_service = service.PurchasingOrderService(db)
    filters = schemas.PurchaseOrderListFilter(
        supplier_id=supplier_id, branch_codes=user_branches, skip=skip, limit=limit
    )
    orders = order_service.list_orders(filters)
    return _enrich_purchase_orders_with_user_fields(db, orders)


@router.post(
    "/returns/validate-lot",
    response_model=schemas.LotReturnValidationResponse,
    dependencies=[Depends(require_permission(*Permissions.PURCHASE_RETURN_VIEW))],
)
def validate_lot_for_return(
    request: schemas.LotReturnValidationRequest, db: Session = Depends(get_db)
):
    """Check that `quantity` units of a batch/none stock lot can go back to the supplier."""
    response, _ = service.PurchasingReturnService(db).validate_lot_for_return(
        request.grn_id, request.sales_stock_id, request.quantity, branch_code=request.branch_code
    )
    return response


@router.post(
    "/returns/validate-barcode",
    response_model=schemas.BarcodeValidationResponse,
    dependencies=[Depends(require_permission(*Permissions.PURCHASE_RETURN_VIEW))],
)
def validate_barcode_for_return(
    request: schemas.BarcodeValidationRequest, db: Session = Depends(get_db)
):

    return_service = service.PurchasingReturnService(db)
    return return_service.validate_barcode_for_return(
        request.barcode, request.grn_id, request.branch_code
    )


@router.post(
    "/returns",
    response_model=schemas.PurchasingReturnWithItems,
    status_code=status.HTTP_201_CREATED,
)
def create_purchase_return(
    return_data: schemas.PurchasingReturnCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(
        require_permission(*Permissions.PURCHASE_RETURN_CREATE)
    ),
):
    if not validate_branch_access(current_user, return_data.branch_code):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Access denied to branch: {return_data.branch_code}",
        )
    # Skipping the approval step is only for users who could approve the return themselves.
    if not return_data.require_approval and not user_has_permission(
        current_user, *Permissions.PURCHASE_RETURN_APPROVAL_APPROVE
    ):
        return_data = return_data.model_copy(update={"require_approval": True})
    return_service = service.PurchasingReturnService(db)
    created = return_service.create_return(return_data, user_id=current_user.id)
    from app.modules.notifications import events
    events.tell_branch(
        created.branch_code,
        title="Purchase return created",
        message=f"Return {created.purchasing_return_no} was created.",
        category="purchasing",
        notification_type="warning",
        action_url="/purchasing/returns",
        exclude_user_id=current_user.id,
    )
    # Same header fields as the list (GRN / PO / supplier, totals) plus the lines.
    payload = _enrich_purchase_returns(db, [created])[0]
    payload["items"] = [schemas.PurchasingReturnItem.model_validate(i).model_dump() for i in created.items]
    return payload


@router.post(
    "/returns/{return_id}/submit",
    response_model=schemas.PurchasingReturn,
    summary="Submit a draft purchase return for approval",
)
def submit_purchase_return(
    return_id: RowId,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(*Permissions.PURCHASE_RETURN_CREATE)),
):
    from .models import PurchasingReturn

    _ensure_row_branch(db, current_user, PurchasingReturn, return_id)
    return service.PurchasingReturnService(db).submit_return(return_id, user_id=current_user.id)


# NOTE: Purchase return approvals are handled through the centralized Approval Dashboard
# Use POST /api/v1/common/approvals/{approval_id}/approve or /reject instead


@router.get(
    "/returns/{return_id}",
    response_model=schemas.PurchasingReturnWithItems,
    dependencies=[Depends(require_permission(*Permissions.PURCHASE_RETURN_VIEW))],
)
def get_purchase_return(return_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    from .models import PurchasingReturn

    _ensure_row_branch(db, current_user, PurchasingReturn, return_id)

    return_service = service.PurchasingReturnService(db)
    return_record = return_service.get_return(return_id)

    from app.modules.inventory.models import SalesStock
    items_with_names = []
    for item in return_record.items:
        # Resolve warranty_month: try FK relationship first, fall back to barcode lookup
        warranty_month = None
        if item.sales_stock:
            warranty_month = item.sales_stock.warranty_month
        elif item.barcode:
            stock = db.query(SalesStock).filter(SalesStock.barcode == item.barcode).first()
            if stock:
                warranty_month = stock.warranty_month
        item_dict = {
            "id": item.id,
            "product_id": item.product_id,
            "purchasing_price": item.purchasing_price,
            "return_price": item.return_price,
            "barcode": item.barcode,
            "quantity": item.quantity,
            "purchasingreturn_id": item.purchasingreturn_id,
            "branch_code": item.branch_code,
            "added_date": item.added_date,
            "sales_stock_id": item.sales_stock_id,
            "product_name": item.product.name if item.product else (item.material.name if item.material else None),
            "material_id": item.material_id,
            "material_item_code": item.material_item_code,
            "material_name": item.material_name,
            "unit_of_measure": item.unit_of_measure,
            "warranty_month": warranty_month,
        }
        items_with_names.append(item_dict)

    # Resolve supplier name via GRN → PO → Supplier
    supplier_name = None
    if return_record.good_received_note:
        grn = return_record.good_received_note
        po = getattr(grn, 'purchasing_order', None)
        if po and po.first_supplier:
            supplier_name = po.first_supplier.company_name

    return {
        "id": return_record.id,
        "purchasing_return_no": return_record.purchasing_return_no,
        "branch_code": return_record.branch_code,
        "remark": return_record.remark,
        "reason": return_record.reason,
        "goodreceivednote_id": return_record.goodreceivednote_id,
        "added_date": return_record.added_date,
        "status": return_record.status,
        "approved_date": return_record.approved_date,
        "approval_id": return_record.approval_id,
        "supplier_name": supplier_name,
        "items": items_with_names,
    }


@router.get(
    "/returns",
    response_model=List[schemas.PurchasingReturn],
    dependencies=[Depends(require_permission(*Permissions.PURCHASE_RETURN_VIEW))],
)
def list_purchase_returns(
    status_filter: Optional[str] = Query(
        None, description="Filter by status: draft, pending, approved, rejected"
    ),
    branch_code: Optional[str] = None,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=100000),
    db: Session = Depends(get_db),
    user_branches: Optional[List[str]] = Depends(get_user_branch_filter),
):
    # Same branch scoping as the GRN list: a branch-limited user only sees the returns of their branches.
    if branch_code and user_branches is not None and branch_code not in user_branches:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Access denied to branch: {branch_code}",
        )
    return_service = service.PurchasingReturnService(db)
    returns = return_service.list_returns(
        skip, limit, status_filter, branch_codes=user_branches, branch_code=branch_code
    )
    return _enrich_purchase_returns(db, returns)


# A bare "header only" GRN-create endpoint used to live here
# (service.GoodReceivedNoteService.create, untested and uncalled by any
# frontend code). Unlike POST /grn-items + POST /inventory/sales-stock below
# (the older two-step flow, which IS guarded and covered by
# tests/test_purchasing_receipt_approval_audit.py), this one let a GRN header
# post — PO status, credit balance, GL posting all ran — with no way to ever
# attach items or stock to it, and no test ever exercised it. Removed; use
# POST /grn/receive (one shot) or /grn-items + /inventory/sales-stock
# (line by line) instead.


@router.post(
    "/grn/receive",
    response_model=schemas.GoodReceivedNoteReceiveResult,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_permission(*Permissions.SALES_STOCK_CREATE))],
)
def receive_grn(
    payload: schemas.GoodReceivedNoteReceive,
    allow_credit_override: bool = Query(
        False, description="Allow the receipt although the credit limit is exceeded (needs the override permission)"
    ),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(*Permissions.GRN_CREATE)),
):
    """Post a whole receipt (header + accepted lines + rejected quantities) atomically."""
    if not validate_branch_access(current_user, payload.branch_code):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=f"Access denied to branch: {payload.branch_code}"
        )
    if allow_credit_override and not user_has_permission(current_user, "purchasing", "credit_override"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="You are not allowed to override the supplier credit limit."
        )
    result = service.GoodReceivedNoteService(db).receive(
        payload, created_by=current_user.id, allow_credit_override=allow_credit_override
    )
    grn = result["grn"]

    from app.modules.notifications import dispatcher as notify

    notify.branch(
        grn.branch_code,
        title="Goods Received",
        message=f"GRN {grn.good_received_no} was received into stock.",
        notification_type=notify.INFO,
        category=notify.PURCHASING,
        action_url="/purchasing/grn",
        exclude_user_id=current_user.id,
    )
    # Enriched like the GRN list (po_no, supplier_name, units, total_value).
    return {"grn": _enrich_grns(db, [grn])[0], "units_received": result["units_received"], "units_rejected": result["units_rejected"]}


@router.post(
    "/grn/{grn_id}/cancel",
    response_model=schemas.GoodReceivedNote,
    dependencies=[Depends(require_permission(*Permissions.GRN_DELETE))],
)
def request_grn_cancel(
    grn_id: int,
    request: schemas.GRNCancelRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Request the reversal of a posted GRN (reason required). The GRN stays in stock until an
    approver approves; refused up front when received stock has already moved on."""
    grn = db.query(GoodReceivedNote).filter(GoodReceivedNote.id == grn_id).first()
    if grn and not validate_branch_access(current_user, grn.branch_code):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=f"Access denied to branch: {grn.branch_code}")
    requested = service.GoodReceivedNoteService(db).request_cancel(grn_id, request.reason.strip(), current_user.id)
    from app.modules.notifications import events
    events.tell_approvers(
        requested.branch_code,
        *Permissions.GRN_APPROVE,
        title="GRN cancellation needs approval",
        message=f"Cancellation of GRN {requested.good_received_no} was requested. {request.reason.strip()}",
        category="purchasing",
        action_url="/purchasing/grn",
        exclude_user_id=current_user.id,
    )
    return requested


@router.post(
    "/grn/{grn_id}/cancel-decision",
    response_model=schemas.GoodReceivedNote,
    dependencies=[Depends(require_permission(*Permissions.GRN_APPROVE))],
)
def decide_grn_cancel(
    grn_id: int,
    decision: schemas.GRNCancelDecision,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Approve (the GRN is reversed) or reject a pending GRN cancellation request."""
    grn = db.query(GoodReceivedNote).filter(GoodReceivedNote.id == grn_id).first()
    if grn and not validate_branch_access(current_user, grn.branch_code):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=f"Access denied to branch: {grn.branch_code}")
    result = service.GoodReceivedNoteService(db).decide_cancel(
        grn_id, decision.approve, decision.remarks, current_user.id, bool(current_user.is_superuser)
    )
    from app.modules.notifications import events
    approved = result.status == "cancelled"
    if result.cancel_requested_by:
        events.tell_user(
            result.cancel_requested_by,
            title="GRN cancellation approved" if approved else "GRN cancellation rejected",
            message=(
                f"GRN {result.good_received_no} was cancelled."
                if approved
                else f"Cancellation of GRN {result.good_received_no} was rejected. {result.cancel_rejection_remark or ''}"
            ),
            category="purchasing",
            notification_type="info" if approved else "warning",
            action_url="/purchasing/grn",
        )
    if approved:
        events.tell_branch(
            result.branch_code,
            title="GRN cancelled",
            message=f"GRN {result.good_received_no} was cancelled. {result.cancel_reason or ''}",
            category="purchasing",
            notification_type="warning",
            action_url="/purchasing/grn",
            exclude_user_id=current_user.id,
        )
    return result


def _grn_for_branch_check(db: Session, current_user: User, grn_id: int) -> None:
    grn = db.query(GoodReceivedNote).filter(GoodReceivedNote.id == grn_id).first()
    if grn and not validate_branch_access(current_user, grn.branch_code):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=f"Access denied to branch: {grn.branch_code}")


@router.get(
    "/grn/{grn_id}/landed-costs",
    response_model=schemas.LandedCostSummary,
    dependencies=[Depends(require_permission(*Permissions.GRN_VIEW))],
)
def get_grn_landed_costs(grn_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """Landed cost vouchers of a GRN and each line's landed unit cost."""
    from .landed_cost_service import LandedCostService

    _grn_for_branch_check(db, current_user, grn_id)
    return LandedCostService(db).summary(grn_id)


@router.post(
    "/grn/{grn_id}/landed-costs",
    response_model=schemas.LandedCostVoucherOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_permission(*Permissions.GRN_UPDATE))],
)
def add_grn_landed_cost(
    grn_id: int,
    data: schemas.LandedCostCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Allocate freight / duty / insurance across the GRN's lines (and post it to the GL)."""
    from .landed_cost_service import LandedCostService

    _grn_for_branch_check(db, current_user, grn_id)
    service_ = LandedCostService(db)
    voucher = service_.create(grn_id, data, current_user.id)
    return next(v for v in service_.summary(grn_id)["vouchers"] if v["id"] == voucher.id)


@router.post(
    "/landed-costs/{voucher_id}/cancel",
    response_model=schemas.LandedCostVoucherOut,
    dependencies=[Depends(require_permission(*Permissions.GRN_UPDATE))],
)
def cancel_landed_cost(
    voucher_id: int,
    request: schemas.GRNCancelRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from .landed_cost_service import LandedCostService
    from .models import LandedCostVoucher

    row = db.query(LandedCostVoucher).filter(LandedCostVoucher.id == voucher_id).first()
    if row:
        _grn_for_branch_check(db, current_user, row.good_received_note_id)
    service_ = LandedCostService(db)
    voucher = service_.cancel(voucher_id, request.reason.strip(), current_user.id)
    return next(v for v in service_.summary(voucher.good_received_note_id)["vouchers"] if v["id"] == voucher.id)


@router.get(
    "/grn/{grn_id}/rejections",
    response_model=List[schemas.GoodReceivedRejectionOut],
    dependencies=[Depends(require_permission(*Permissions.GRN_VIEW))],
)
def list_grn_rejections(grn_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    _grn_for_branch_check(db, current_user, grn_id)
    return service.GoodReceivedNoteService(db).list_rejections(grn_id)


@router.get(
    "/grn/{grn_id}",
    response_model=schemas.GoodReceivedNote,
    dependencies=[Depends(require_permission(*Permissions.GRN_VIEW))],
)
def get_grn(grn_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    _grn_for_branch_check(db, current_user, grn_id)

    grn_service = service.GoodReceivedNoteService(db)
    return grn_service.get_by_id(grn_id)


@router.get(
    "/grn/{grn_id}/items",
    dependencies=[Depends(require_permission(*Permissions.GRN_VIEW))],
)
def get_grn_items(grn_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """Return all received items for a GRN (from sales_stock + company_assets)
    including warranty_month, product_name, and saved-to flags."""
    from app.modules.inventory.models import SalesStock, CompanyAssets
    from app.modules.purchasing.models import GoodReceivedNote

    grn = db.query(GoodReceivedNote).filter(GoodReceivedNote.id == grn_id).first()
    if not grn:
        raise HTTPException(status_code=404, detail="GRN not found")
    if not validate_branch_access(current_user, grn.branch_code):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=f"Access denied to branch: {grn.branch_code}")

    results = []
    seen_barcodes: set = set()

    # Sales stock items
    stock_items = db.query(SalesStock).filter(SalesStock.good_received_note_id == grn_id).all()
    for s in stock_items:
        m = s.material
        product_name = s.product.name if s.product else (m.name if m else None)
        results.append({
            "id": s.id,
            "barcode": s.barcode,
            "quantity": s.quantity,
            "batch_no": s.batch_no,
            "expiry_date": s.expiry_date,
            "branch_code": s.branch_code,
            "active": s.status == "available",
            "good_received_note": grn.good_received_no,
            "purchasing_order_items_id": s.purchasing_order_items_id,
            "product_id": s.product_id,
            "product_name": product_name,
            "material_id": s.material_id,
            "material_item_code": m.item_code if m else None,
            "material_name": m.name if m else None,
            "unit_of_measure": m.unit_of_measure if m else None,
            "warranty_month": s.warranty_month,
            "saved_to_sales_stock": True,
            "saved_to_company_assets": False,
            "added_date": s.added_date,
            "created_date": s.added_date,
        })
        if s.barcode:
            seen_barcodes.add(s.barcode)

    # Company asset items (skip barcodes already in sales stock)
    asset_items = db.query(CompanyAssets).filter(CompanyAssets.good_received_note_id == grn_id).all()
    for a in asset_items:
        product_name = a.product.name if a.product else a.item
        if a.barcode and a.barcode in seen_barcodes:
            # Already listed under sales stock; add company-asset flag to existing entry
            for r in results:
                if r["barcode"] == a.barcode:
                    r["saved_to_company_assets"] = True
            continue
        results.append({
            "id": a.id,
            "barcode": a.barcode or "",
            "quantity": 1,
            "batch_no": None,
            "expiry_date": None,
            "branch_code": a.branch_code,
            "active": a.status == "available",
            "good_received_note": grn.good_received_no,
            "purchasing_order_items_id": a.purchasing_order_items_id or 0,
            "product_id": a.product_id,
            "product_name": product_name,
            "warranty_month": a.warranty_month,
            "saved_to_sales_stock": False,
            "saved_to_company_assets": True,
            "added_date": a.added_date,
            "created_date": a.added_date,
        })

    return results


@router.get(
    "/grn",
    response_model=List[schemas.GoodReceivedNote],
    dependencies=[Depends(require_permission(*Permissions.GRN_VIEW))],
)
def list_grns(
    branch_code: Optional[str] = None,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=100000),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    user_branches: Optional[List[str]] = Depends(get_user_branch_filter),
):
    # Apply branch-based access control
    if branch_code:
        if user_branches is not None and branch_code not in user_branches:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Access denied to branch: {branch_code}",
            )
        filter_branch = branch_code
    else:
        filter_branch = None

    grn_service = service.GoodReceivedNoteService(db)
    filters = schemas.GoodReceivedNoteListFilter(
        branch_code=filter_branch,
        branch_codes=user_branches,  # Pass list of allowed branches for filtering
        date_from=date_from,
        date_to=date_to,
        skip=skip,
        limit=limit,
    )
    grns = grn_service.list_grns(filters)
    return _enrich_grns(db, grns)


# GRN Update endpoint disabled - GRNs are not editable after creation
# @router.patch("/grn/{grn_id}", response_model=schemas.GoodReceivedNote)
# def update_grn(
#     grn_id: int,
#     grn: schemas.GoodReceivedNoteCreate,
#     db: Session = Depends(get_db)
# ):
#     """Update a GRN"""
#     grn_service = service.GoodReceivedNoteService(db)
#     return grn_service.update(grn_id, grn)


@router.get(
    "/grn/{grn_id}/items",
    response_model=List[schemas.GoodReceivedItemWithDetails],
    dependencies=[Depends(require_permission(*Permissions.GRN_VIEW))],
)
def get_grn_items(grn_id: int, db: Session = Depends(get_db)):
    grn_service = service.GoodReceivedNoteService(db)
    return grn_service.get_items_with_details(grn_id)


@router.post(
    "/grn-items",
    response_model=schemas.GoodReceivedItem,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_permission(*Permissions.GRN_CREATE))],
)
def create_grn_item(
    item: schemas.GoodReceivedItemCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Receive one GRN line at a time (older two-step flow: post this, then
    POST /inventory/sales-stock for each unit). Not used by the current
    frontend — POST /grn/receive posts a whole receipt atomically — but kept
    live: it's guarded and covered by
    tests/test_purchasing_receipt_approval_audit.py::TestGrnItemGuards."""
    grn = db.query(GoodReceivedNote).filter(GoodReceivedNote.good_received_no == item.good_received_note).first()
    if grn and not validate_branch_access(current_user, grn.branch_code):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=f"Access denied to branch: {grn.branch_code}")
    grn_service = service.GoodReceivedNoteService(db)
    try:
        return grn_service.create_item(item)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post(
    "/grn-items/generate-barcodes",
    response_model=schemas.GenerateBarcodesResponse,
    dependencies=[Depends(require_permission(*Permissions.GRN_CREATE))],
)
def generate_grn_barcodes(
    request: schemas.GenerateBarcodesRequest, db: Session = Depends(get_db)
):
    """Generate unique barcodes for serial-tracked units that arrived without
    a manufacturer barcode/serial (print them as labels)."""
    grn_service = service.GoodReceivedNoteService(db)
    return {"barcodes": grn_service.generate_barcodes(request.count, request.prefix)}


@router.get(
    "/grn-items/check-barcode/{barcode}",
    dependencies=[Depends(require_permission(*Permissions.GRN_VIEW))],
)
def check_grn_item_barcode_exists(barcode: str, db: Session = Depends(get_db)):
    grn_service = service.GoodReceivedNoteService(db)
    exists = grn_service.barcode_exists(barcode)
    return {"exists": exists, "barcode": barcode}


@router.get(
    "/grn-items/by-po/{po_id}",
    response_model=List[schemas.GoodReceivedItem],
    dependencies=[Depends(require_permission(*Permissions.GRN_VIEW))],
)
def get_grn_items_by_po(
    po_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)
):
    """Get all GRN items for a specific Purchase Order"""
    po = db.query(PurchasingOrder).filter(PurchasingOrder.id == po_id).first()
    if po and not validate_branch_access(current_user, po.branch_code):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=f"Access denied to branch: {po.branch_code}")
    grn_service = service.GoodReceivedNoteService(db)
    return grn_service.get_items_by_po(po_id)


# Supplier Credits Settlement Endpoints
@router.post(
    "/credit-settlements",
    response_model=schemas.SupplierCreditsSettle,
    status_code=status.HTTP_201_CREATED,
)
def create_credit_settlement(
    settle: schemas.SupplierCreditsSettleCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(*Permissions.SUPPLIER_PAYMENT_CREATE)),
):
    if not validate_branch_access(current_user, settle.branch_code):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Access denied to branch: {settle.branch_code}",
        )
    settle_service = service.SupplierCreditsSettleService(db)
    return settle_service.create(settle, created_by=current_user.id)


@router.get(
    "/credit-settlements/{settle_id}",
    response_model=schemas.SupplierCreditsSettleWithTransactions,
    dependencies=[Depends(require_permission(*Permissions.SUPPLIER_PAYMENT_VIEW))],
)
def get_credit_settlement(settle_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    _ensure_row_branch(db, current_user, SupplierCreditsSettle, settle_id)
    settle_service = service.SupplierCreditsSettleService(db)
    return settle_service.get_with_transactions(settle_id)


@router.get(
    "/credit-settlements",
    response_model=List[schemas.SupplierCreditsSettleWithTransactions],
    dependencies=[Depends(require_permission(*Permissions.SUPPLIER_PAYMENT_VIEW))],
)
def list_credit_settlements(
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=100000),
    db: Session = Depends(get_db),
    user_branches: Optional[List[str]] = Depends(get_user_branch_filter),
):
    """List all credit settlements with transactions (eagerly loaded)"""
    settle_service = service.SupplierCreditsSettleService(db)
    return settle_service.list_settlements_with_transactions(skip, limit, branch_codes=user_branches)


@router.get(
    "/suppliers/{supplier_id}/credit-settlements",
    response_model=List[schemas.SupplierCreditsSettle],
    dependencies=[Depends(require_permission(*Permissions.SUPPLIER_PAYMENT_VIEW))],
)
def get_supplier_credit_settlements(
    supplier_id: RowId,
    db: Session = Depends(get_db),
    user_branches: Optional[List[str]] = Depends(get_user_branch_filter),
):
    settle_service = service.SupplierCreditsSettleService(db)
    rows = settle_service.get_by_supplier(supplier_id)
    return rows if user_branches is None else [r for r in rows if r.branch_code in user_branches]


@router.delete(
    "/credit-settlements/{settle_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_permission(*Permissions.SUPPLIER_PAYMENT_DELETE))],
)
def delete_credit_settlement(settle_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    _ensure_row_branch(db, current_user, SupplierCreditsSettle, settle_id)
    settle_service = service.SupplierCreditsSettleService(db)
    settle_service.delete(settle_id, deleted_by=current_user.id)


@router.post(
    "/credit-settlements/{settle_id}/verify",
    response_model=schemas.SupplierCreditsSettle,
)
def verify_credit_settlement(
    settle_id: int,
    db: Session = Depends(get_db),
    current_user=Depends(require_permission(*Permissions.SUPPLIER_PAYMENT_UPDATE)),
):
    """Verify a credit settlement"""
    _ensure_row_branch(db, current_user, SupplierCreditsSettle, settle_id)
    settle_service = service.SupplierCreditsSettleService(db)
    return settle_service.verify_settlement(settle_id, verified_by=current_user.id, maker_checker=not current_user.is_superuser)


@router.post(
    "/credit-settlements/{settle_id}/cancel",
    response_model=schemas.SupplierCreditsSettle,
)
def cancel_credit_settlement(
    settle_id: int,
    db: Session = Depends(get_db),
    current_user=Depends(require_permission(*Permissions.SUPPLIER_PAYMENT_UPDATE)),
):
    """Cancel a credit settlement"""
    _ensure_row_branch(db, current_user, SupplierCreditsSettle, settle_id)
    settle_service = service.SupplierCreditsSettleService(db)
    return settle_service.cancel_settlement(settle_id, verified_by=current_user.id)


# ==================== SUPPLIER CREDIT MANAGEMENT ENDPOINTS ====================

from datetime import date

from app.modules.purchasing.credit_service import supplier_credit_service


@router.get(
    "/suppliers/{supplier_id}/credit-status",
    dependencies=[Depends(require_permission(*Permissions.SUPPLIER_VIEW))],
)
def get_supplier_credit_status(supplier_id: RowId, db: Session = Depends(get_db)):
    return supplier_credit_service.get_supplier_credit_status(db, supplier_id)


@router.get(
    "/suppliers/{supplier_id}/non-credit-status",
    dependencies=[Depends(require_permission(*Permissions.SUPPLIER_VIEW))],
)
def get_supplier_non_credit_status(supplier_id: RowId, db: Session = Depends(get_db)):
    return supplier_credit_service.get_supplier_non_credit_status(db, supplier_id)


@router.get(
    "/suppliers/{supplier_id}/payment-status",
    dependencies=[Depends(require_permission(*Permissions.SUPPLIER_VIEW))],
)
def get_supplier_payment_status(supplier_id: RowId, db: Session = Depends(get_db)):
    """
    Get complete payment status for a supplier - ALL outstanding documents.

    This is the unified API for the Supplier Payments page that shows
    both credit and non-credit POs in a single view.

    Returns:
    - Supplier info and credit details
    - All outstanding purchase orders (both credit and non-credit)
    - Outstanding amounts by payment type
    """
    return supplier_credit_service.get_supplier_payment_status(db, supplier_id)


@router.post(
    "/suppliers/{supplier_id}/credit-check",
    dependencies=[Depends(require_permission(*Permissions.SUPPLIER_VIEW))],
)
def check_supplier_credit(
    supplier_id: int,
    purchase_amount: float = Query(
        ..., description="Amount of the proposed credit purchase"
    ),
    allow_over_limit: bool = Query(
        False, description="Allow purchase if over limit (warning only)"
    ),
    db: Session = Depends(get_db),
):
    from decimal import Decimal

    return supplier_credit_service.validate_credit_purchase(
        db, supplier_id, Decimal(str(purchase_amount)), allow_over_limit
    )


@router.get(
    "/payments/report",
    response_model=schemas.PaymentReportResponse,
    dependencies=[Depends(require_permission(*Permissions.SUPPLIER_PAYMENT_VIEW))],
)
def get_payment_report(
    date_from: Optional[date] = Query(None, description="Start date"),
    date_to: Optional[date] = Query(None, description="End date"),
    supplier_id: Optional[int] = Query(None, description="Filter by supplier"),
    branch_code: Optional[str] = Query(None, description="Filter by branch"),
    db: Session = Depends(get_db),
    user_branches: Optional[List[str]] = Depends(get_user_branch_filter),
):
    """Consolidated payment report across all suppliers and payment types."""
    from .credit_service import supplier_credit_service
    return supplier_credit_service.get_payment_report(
        db, date_from=date_from, date_to=date_to,
        supplier_id=supplier_id, branch_codes=_aging_branch_scope(branch_code, user_branches),
    )


@router.get(
    "/outstanding-documents",
    response_model=schemas.SupplierOutstandingDocsReport,
    dependencies=[Depends(require_permission(*Permissions.SUPPLIER_PAYMENT_VIEW))],
)
def get_outstanding_documents(
    supplier_id: Optional[int] = Query(None, description="Filter by supplier"),
    branch_code: Optional[str] = Query(None, description="Filter by branch"),
    db: Session = Depends(get_db),
    user_branches: Optional[List[str]] = Depends(get_user_branch_filter),
):
    """All unpaid/partial GRNs across all suppliers."""
    from .credit_service import supplier_credit_service
    return supplier_credit_service.get_outstanding_documents(
        db, supplier_id=supplier_id, branch_codes=_aging_branch_scope(branch_code, user_branches),
    )


@router.get(
    "/suppliers/{supplier_id}/aging-report",
    dependencies=[Depends(require_permission(*Permissions.SUPPLIER_PAYMENT_VIEW))],
)
def get_supplier_aging_report(
    supplier_id: RowId,
    db: Session = Depends(get_db),
    user_branches: Optional[List[str]] = Depends(get_user_branch_filter),
):
    return supplier_credit_service.get_aging_report(db, supplier_id, branch_codes=user_branches)


def _aging_branch_scope(branch_code: Optional[str], user_branches: Optional[List[str]]) -> Optional[List[str]]:
    """Effective branch list for payables reports (None = all branches)."""
    if branch_code:
        if user_branches is not None and branch_code not in user_branches:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=f"Access denied to branch: {branch_code}")
        return [branch_code]
    return user_branches


@router.get(
    "/reports/payables-aging",
    dependencies=[Depends(require_permission(*Permissions.SUPPLIER_PAYMENT_VIEW))],
)
def get_all_suppliers_aging_report(
    branch_code: Optional[str] = Query(None, max_length=200, description="Filter by branch"),
    db: Session = Depends(get_db),
    user_branches: Optional[List[str]] = Depends(get_user_branch_filter),
):
    return supplier_credit_service.get_aging_report(
        db, branch_codes=_aging_branch_scope(branch_code, user_branches)
    )


@router.get(
    "/suppliers/{supplier_id}/statement",
    dependencies=[Depends(require_permission(*Permissions.SUPPLIER_PAYMENT_VIEW))],
)
def get_supplier_statement(
    supplier_id: int,
    from_date: Optional[date] = Query(None, description="Start date for statement"),
    to_date: Optional[date] = Query(None, description="End date for statement"),
    db: Session = Depends(get_db),
):
    return supplier_credit_service.get_supplier_statement(
        db, supplier_id, from_date, to_date
    )


@router.get(
    "/grn/{grn_id}/payment-history",
    dependencies=[Depends(require_permission(*Permissions.SUPPLIER_PAYMENT_VIEW))],
)
def get_grn_payment_history(
    grn_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)
):
    _grn_for_branch_check(db, current_user, grn_id)
    return supplier_credit_service.get_grn_payment_history(db, grn_id)


@router.post(
    "/supplier-payments",
    response_model=schemas.SupplierPayment,
    status_code=status.HTTP_201_CREATED,
)
def create_supplier_payment(
    payment: schemas.SupplierPaymentCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(*Permissions.SUPPLIER_PAYMENT_CREATE)),
):
    if not validate_branch_access(current_user, payment.branch_code):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Access denied to branch: {payment.branch_code}",
        )
    payment_service = service.SupplierPaymentService(db)
    created = payment_service.create_payment(payment, created_by=current_user.id)
    from app.modules.notifications import events
    events.tell_branch(
        created.branch_code,
        title="Supplier payment recorded",
        message=f"{created.payment_no} for Rs. {created.payment_amount} was recorded.",
        category="purchasing",
        notification_type="info",
        action_url="/finance/supplier-payments",
        exclude_user_id=current_user.id,
    )
    return created


@router.get(
    "/supplier-payments/{payment_id}",
    response_model=schemas.SupplierPayment,
    dependencies=[Depends(require_permission(*Permissions.SUPPLIER_PAYMENT_VIEW))],
)
def get_supplier_payment(payment_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    _ensure_row_branch(db, current_user, SupplierPayment, payment_id)
    payment_service = service.SupplierPaymentService(db)
    return payment_service.get_payment(payment_id)


@router.get(
    "/supplier-payments",
    response_model=List[schemas.SupplierPayment],
    dependencies=[Depends(require_permission(*Permissions.SUPPLIER_PAYMENT_VIEW))],
)
def list_supplier_payments(
    supplier_id: Optional[int] = None,
    branch_code: Optional[str] = None,
    payment_method: Optional[str] = None,
    payment_for: Optional[str] = None,
    status: Optional[str] = None,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=100000),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if branch_code and not validate_branch_access(current_user, branch_code):
        raise HTTPException(status_code=403, detail=f"Access denied to branch: {branch_code}")
    allowed_branches = None if current_user.is_superuser else [b.branch_code for b in current_user.branches]

    payment_service = service.SupplierPaymentService(db)
    filters = schemas.SupplierPaymentListFilter(
        supplier_id=supplier_id,
        branch_code=branch_code,
        branch_codes=allowed_branches,
        payment_method=payment_method,
        payment_for=payment_for,
        status=status,
        date_from=date_from,
        date_to=date_to,
        skip=skip,
        limit=limit,
    )
    return payment_service.list_payments(filters)


@router.patch(
    "/supplier-payments/{payment_id}",
    response_model=schemas.SupplierPayment,
    dependencies=[Depends(require_permission(*Permissions.SUPPLIER_PAYMENT_UPDATE))],
)
def update_supplier_payment(
    payment_id: int,
    payment_update: schemas.SupplierPaymentUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _ensure_row_branch(db, current_user, SupplierPayment, payment_id)
    payment_service = service.SupplierPaymentService(db)
    return payment_service.update_payment(payment_id, payment_update)


@router.post(
    "/supplier-payments/{payment_id}/verify", response_model=schemas.SupplierPayment
)
def verify_supplier_payment(
    payment_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(
        require_permission(*Permissions.SUPPLIER_PAYMENT_UPDATE)
    ),
):
    _ensure_row_branch(db, current_user, SupplierPayment, payment_id)
    payment_service = service.SupplierPaymentService(db)
    return payment_service.verify_payment(
        payment_id, verified_by=current_user.id, maker_checker=not current_user.is_superuser,
    )


@router.post(
    "/supplier-payments/{payment_id}/cancel",
    response_model=schemas.SupplierPayment,
)
def cancel_supplier_payment(
    payment_id: int,
    payload: schemas.SupplierPaymentCancel = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(*Permissions.SUPPLIER_PAYMENT_UPDATE)),
):
    _ensure_row_branch(db, current_user, SupplierPayment, payment_id)
    payment_service = service.SupplierPaymentService(db)
    return payment_service.cancel_payment(
        payment_id,
        remarks=payload.remarks if payload else None,
        cancelled_by=current_user.id,
    )


@router.delete(
    "/supplier-payments/{payment_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_permission(*Permissions.SUPPLIER_PAYMENT_DELETE))],
)
def delete_supplier_payment(payment_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    _ensure_row_branch(db, current_user, SupplierPayment, payment_id)
    payment_service = service.SupplierPaymentService(db)
    payment_service.delete_payment(payment_id, deleted_by=current_user.id)
    return None


@router.get(
    "/suppliers/{supplier_id}/payments",
    response_model=List[schemas.SupplierPayment],
    dependencies=[Depends(require_permission(*Permissions.SUPPLIER_PAYMENT_VIEW))],
)
def get_supplier_payments(
    supplier_id: int,
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=100000),
    db: Session = Depends(get_db),
    user_branches: Optional[List[str]] = Depends(get_user_branch_filter),
):

    payment_service = service.SupplierPaymentService(db)
    return payment_service.get_supplier_payments(supplier_id, skip, limit, branch_codes=user_branches)


# ==================== ELIGIBLE ADVANCE POs (single-query) ====================

@router.get(
    "/eligible-advance-pos",
)
def get_eligible_advance_pos(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(*Permissions.SUPPLIER_ADVANCE_VIEW)),
):
    """
    Return approved, non-credit POs that have NO GRN and still have a remaining
    amount > 0.  This replaces the N+1 pattern on the frontend that previously
    called /payment-status for every single supplier.
    """
    from sqlalchemy import func, exists, and_
    from decimal import Decimal

    PO = PurchasingOrder
    POI = PurchasingOrderItems
    GRN = GoodReceivedNote

    # Subquery: POs that already have at least one GRN
    grn_exists = (
        db.query(GRN.purchasingorders_id)
        .filter(GRN.purchasingorders_id == PO.id)
        .correlate(PO)
        .exists()
    )

    # Approved, non-credit POs without a GRN
    pos = (
        db.query(
            PO.id,
            PO.purchasing_order_no,
            PO.first_suppliers_id,
            PO.branch_code,
            func.coalesce(
                func.sum(POI.quantity * POI.unit_price * (1 + func.coalesce(POI.tax_rate, 0) / 100)), 0
            ).label("total_amount"),
        )
        .outerjoin(POI, POI.purchasingorders_id == PO.id)
        .filter(
            PO.status == "approved",
            ~grn_exists,
        )
    )
    if not current_user.is_superuser:
        pos = pos.filter(PO.branch_code.in_(get_user_branch_codes(current_user)))
    pos = pos.group_by(PO.id, PO.purchasing_order_no, PO.first_suppliers_id, PO.branch_code).all()

    # Supplier name lookup
    supplier_ids = list({row.first_suppliers_id for row in pos})
    supplier_names: dict = {}
    if supplier_ids:
        rows = (
            db.query(Supplier.id, Supplier.company_name)
            .filter(Supplier.id.in_(supplier_ids))
            .all()
        )
        supplier_names = {r.id: r.company_name for r in rows}

    # Build result, only include POs with remaining > 0
    # Subtract any existing advance payments linked to this PO
    result = []
    for row in pos:
        total = float(row.total_amount)
        if total <= 0:
            continue
        remaining = float(service.po_advance_remaining(db, row.id))
        if remaining <= 0:
            continue
        result.append({
            "po_id": row.id,
            "po_no": row.purchasing_order_no,
            "supplier_id": row.first_suppliers_id,
            "supplier_name": supplier_names.get(row.first_suppliers_id, ""),
            "branch_code": row.branch_code,
            "remaining_amount": round(remaining, 2),
        })

    result.sort(key=lambda x: x["po_no"])
    return result


# ==================== SUPPLIER ADVANCE PAYMENT ENDPOINTS ====================


@router.post(
    "/supplier-advances",
    response_model=schemas.SupplierAdvancePayment,
    status_code=status.HTTP_201_CREATED,
)
def create_supplier_advance(
    data: schemas.SupplierAdvancePaymentCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(
        require_permission(*Permissions.SUPPLIER_ADVANCE_CREATE)
    ),
):
    """
    Create a new supplier advance payment.

    Use this when paying a supplier before receiving goods/services.
    The advance will be tracked and can later be applied against GRNs.
    """
    if not validate_branch_access(current_user, data.branch_code):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Access denied to branch: {data.branch_code}",
        )
    advance_service = service.SupplierAdvancePaymentService(db)
    created = advance_service.create_advance(data, created_by=current_user.id)
    from app.modules.notifications import events
    events.tell_branch(
        created.branch_code,
        title="Supplier advance paid",
        message=f"Advance {created.advance_no} for Rs. {created.original_amount} was recorded.",
        category="purchasing",
        notification_type="info",
        action_url="/finance/advance-payments/supplier",
        exclude_user_id=current_user.id,
    )
    return created


@router.get(
    "/supplier-advances",
    response_model=List[schemas.SupplierAdvancePayment],
    dependencies=[Depends(require_permission(*Permissions.SUPPLIER_ADVANCE_VIEW))],
)
def list_supplier_advances(
    supplier_id: Optional[int] = None,
    branch_code: Optional[str] = None,
    is_fully_applied: Optional[bool] = None,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=100000),
    db: Session = Depends(get_db),
    user_branches: Optional[List[str]] = Depends(get_user_branch_filter),
):
    """List all supplier advance payments with optional filters"""
    advance_service = service.SupplierAdvancePaymentService(db)
    filters = schemas.SupplierAdvancePaymentListFilter(
        supplier_id=supplier_id,
        branch_codes=_aging_branch_scope(branch_code, user_branches),
        is_fully_applied=is_fully_applied,
        date_from=date_from,
        date_to=date_to,
        skip=skip,
        limit=limit,
    )
    return advance_service.list_advances(filters)


@router.get(
    "/supplier-advances/{advance_id}",
    response_model=schemas.SupplierAdvancePaymentWithApplications,
    dependencies=[Depends(require_permission(*Permissions.SUPPLIER_ADVANCE_VIEW))],
)
def get_supplier_advance(advance_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """Get supplier advance payment by ID with applications"""
    _ensure_row_branch(db, current_user, SupplierAdvancePayment, advance_id)
    advance_service = service.SupplierAdvancePaymentService(db)
    return advance_service.get_advance(advance_id)


@router.patch(
    "/supplier-advances/{advance_id}",
    response_model=schemas.SupplierAdvancePayment,
    dependencies=[Depends(require_permission(*Permissions.SUPPLIER_ADVANCE_UPDATE))],
)
def update_supplier_advance(
    advance_id: int,
    data: schemas.SupplierAdvancePaymentUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Update a supplier advance payment (only active advances can be updated)"""
    _ensure_row_branch(db, current_user, SupplierAdvancePayment, advance_id)
    advance_service = service.SupplierAdvancePaymentService(db)
    return advance_service.update_advance(advance_id, data)


@router.post(
    "/supplier-advances/{advance_id}/return",
    response_model=schemas.SupplierAdvancePayment,
    summary="Return (refund) unused supplier advance",
)
def return_supplier_advance(
    advance_id: int,
    data: schemas.SupplierAdvanceReturnCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(
        require_permission(*Permissions.SUPPLIER_ADVANCE_CREATE)
    ),
):
    """
    Record a return of an unused supplier advance.
    The supplier sends back money that was advanced but not applied to any GRN.
    Posts a GL entry: Dr Bank/Cash, Cr Supplier Advances.
    """
    _ensure_row_branch(db, current_user, SupplierAdvancePayment, advance_id)
    advance_service = service.SupplierAdvancePaymentService(db)
    return advance_service.return_advance(advance_id, data, user_id=current_user.id)


@router.delete(
    "/supplier-advances/{advance_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_permission(*Permissions.SUPPLIER_ADVANCE_DELETE))],
)
def delete_supplier_advance(advance_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """Delete a supplier advance payment (only if no applications)"""
    _ensure_row_branch(db, current_user, SupplierAdvancePayment, advance_id)
    advance_service = service.SupplierAdvancePaymentService(db)
    advance_service.delete_advance(advance_id, deleted_by=current_user.id)
    return None


@router.get(
    "/suppliers/{supplier_id}/advance-balance",
    response_model=schemas.SupplierAdvanceBalanceSummary,
    dependencies=[Depends(require_permission(*Permissions.SUPPLIER_ADVANCE_VIEW))],
)
def get_supplier_advance_balance(
    supplier_id: int,
    db: Session = Depends(get_db),
    user_branches: Optional[List[str]] = Depends(get_user_branch_filter),
):
    """
    Get advance payment balance summary for a supplier.

    Returns total advances, total applied, and available balance.
    """
    advance_service = service.SupplierAdvancePaymentService(db)
    return advance_service.get_supplier_balance(supplier_id, branch_codes=user_branches)


@router.get(
    "/suppliers/{supplier_id}/advances",
    response_model=List[schemas.SupplierAdvancePayment],
    dependencies=[Depends(require_permission(*Permissions.SUPPLIER_ADVANCE_VIEW))],
)
def get_supplier_advances(
    supplier_id: int,
    is_fully_applied: Optional[bool] = None,
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=100000),
    db: Session = Depends(get_db),
    user_branches: Optional[List[str]] = Depends(get_user_branch_filter),
):
    """Get all advance payments for a specific supplier"""
    advance_service = service.SupplierAdvancePaymentService(db)
    filters = schemas.SupplierAdvancePaymentListFilter(
        supplier_id=supplier_id,
        branch_codes=user_branches,
        is_fully_applied=is_fully_applied,
        skip=skip,
        limit=limit,
    )
    return advance_service.list_advances(filters)


# ==================== SUPPLIER ADVANCE APPLICATION ENDPOINTS ====================


@router.post(
    "/supplier-advance-applications",
    response_model=schemas.SupplierAdvanceApplication,
    status_code=status.HTTP_201_CREATED,
)
def create_advance_application(
    data: schemas.SupplierAdvanceApplicationCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(
        require_permission(*Permissions.SUPPLIER_ADVANCE_UPDATE)
    ),
):
    """
    Create an application to apply advance against a GRN.

    This reduces the advance remaining balance and settles the corresponding GRN.
    Validates that application amount doesn't exceed available balance.
    """
    _ensure_row_branch(db, current_user, SupplierAdvancePayment, data.advance_id)
    if data.grn_id:
        _ensure_row_branch(db, current_user, GoodReceivedNote, data.grn_id)
    advance_service = service.SupplierAdvancePaymentService(db)
    return advance_service.create_application(data, created_by=current_user.id)


@router.get(
    "/supplier-advances/{advance_id}/applications",
    response_model=List[schemas.SupplierAdvanceApplication],
    dependencies=[Depends(require_permission(*Permissions.SUPPLIER_ADVANCE_VIEW))],
)
def get_advance_applications(advance_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """Get all applications for a specific advance payment"""
    _ensure_row_branch(db, current_user, SupplierAdvancePayment, advance_id)
    advance_service = service.SupplierAdvancePaymentService(db)
    return advance_service.get_applications_by_advance(advance_id)


@router.get(
    "/grn/{grn_id}/advance-applications",
    response_model=List[schemas.SupplierAdvanceApplication],
    dependencies=[Depends(require_permission(*Permissions.SUPPLIER_ADVANCE_VIEW))],
)
def get_grn_advance_applications(grn_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """Get all advance applications applied to a specific GRN"""
    _ensure_row_branch(db, current_user, GoodReceivedNote, grn_id)
    advance_service = service.SupplierAdvancePaymentService(db)
    return advance_service.get_applications_by_grn(grn_id)


import csv
import io

from fastapi.responses import StreamingResponse

from app.utils.csv_export import csv_safe


@router.get(
    "/export-csv",
    summary="Export Purchase Orders to CSV",
)
def export_po_csv(
    skip: int = Query(0, ge=0, le=2_147_483_647),
    limit: int = Query(100000, ge=1, le=100000),
    branch_codes: Optional[List[str]] = Query(None),
    status_filter: Optional[str] = Query(None, alias="status"),
    supplier_id: Optional[int] = Query(None, ge=1, le=2_147_483_647),
    search: Optional[str] = Query(None, max_length=200),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(*Permissions.PURCHASE_ORDER_VIEW)),
    user_branches: Optional[List[str]] = Depends(get_user_branch_filter),
):
    # Enforce branch-based access control on the export.
    # Regular users can only export their allowed branches; superusers
    # (user_branches is None) may export any/all branches.
    if branch_codes:
        if user_branches is not None:
            invalid = [b for b in branch_codes if b not in user_branches]
            if invalid:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"Access denied to branch(es): {', '.join(invalid)}",
                )
        effective_branches = branch_codes
    else:
        effective_branches = user_branches
    order_service = service.PurchasingOrderService(db)
    pos = order_service.list_orders(
        schemas.PurchaseOrderListFilter(
            branch_codes=effective_branches,
            status=status_filter,
            supplier_id=supplier_id,
            search=search,
            skip=skip,
            limit=limit,
        )
    )
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(
        [
            "PO Number",
            "Date",
            "Payment Method",
            "Status",
            "Remarks",
            "Total Amount",
            "Paid Amount",
            "Created At",
            "Updated At",
        ]
    )
    for order in pos:
        total_amount = order.total_amount
        paid_amount = sum(
            (payment.payment_amount or 0) for payment in (order.payments or [])
        )
        writer.writerow(
            [
                csv_safe(order.purchasing_order_no or ""),
                order.purchasing_order_date or "",
                csv_safe(order.payment_method or ""),
                csv_safe(order.status or ""),
                csv_safe(order.remarks or ""),
                total_amount,
                paid_amount,
                (
                    order.created_at.isoformat()
                    if getattr(order, "created_at", None)
                    else ""
                ),
                (
                    order.updated_at.isoformat()
                    if getattr(order, "updated_at", None)
                    else ""
                ),
            ]
        )
    output.seek(0)
    response = StreamingResponse(iter([output.getvalue()]), media_type="text/csv")
    response.headers["Content-Disposition"] = "attachment; filename=purchase_orders.csv"
    return response
